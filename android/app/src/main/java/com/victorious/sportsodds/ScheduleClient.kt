package com.victorious.sportsodds

import android.net.Uri
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.net.URI
import java.time.LocalDate
import java.time.OffsetDateTime
import java.time.ZoneId
import javax.net.ssl.HttpsURLConnection

internal data class ScheduleGame(
    val id: String, val sport: String, val home: String, val away: String,
    val startsAt: OffsetDateTime?,
)
internal data class Slate(
    val day: LocalDate?, val zone: String?, val games: List<ScheduleGame>,
    val truncated: Boolean = false, val demo: Boolean = false,
)

internal class ScheduleFailure(message: String) : Exception(message)

internal object ScheduleClient {
    private const val MAX_BODY = 256 * 1024
    private val tokenPattern = Regex("[A-Za-z0-9_-]{43,128}")
    private val supportedSports = setOf("NBA", "NFL", "MLB")

    fun demo() = Slate(null, null, listOf(
        ScheduleGame("demo-nba", "NBA", "Demo Owls", "Demo Bears", null),
        ScheduleGame("demo-nfl", "NFL", "Demo Summit", "Demo Waves", null),
        ScheduleGame("demo-mlb", "MLB", "Demo Comets", "Demo Pines", null),
    ), demo = true)

    fun fetch(origin: String, token: String, sport: String?): Slate {
        val uri = try { URI(origin.trim()) } catch (_: IllegalArgumentException) {
            throw ScheduleFailure("Enter a valid HTTPS server origin.")
        } catch (_: java.net.URISyntaxException) {
            throw ScheduleFailure("Enter a valid HTTPS server origin.")
        }
        if (!uri.scheme.equals("https", ignoreCase = true) || uri.host.isNullOrBlank()
            || uri.rawUserInfo != null || uri.rawQuery != null || uri.rawFragment != null
            || uri.rawPath !in listOf("", "/") || uri.port == 0 || uri.port > 65535
        ) throw ScheduleFailure("Use only the HTTPS server origin, without a path or login.")
        if (!tokenPattern.matches(token)) throw ScheduleFailure("Enter the server's mobile access token.")
        require(sport == null || sport in supportedSports)
        val localZone = ZoneId.systemDefault().id
        val zone = localZone.takeIf { it.matches(Regex("[A-Za-z0-9_+/-]{1,80}")) } ?: "UTC"
        val query = Uri.Builder().appendQueryParameter("zone", zone).apply {
            if (sport != null) appendQueryParameter("sport", sport)
        }.build().encodedQuery
        val url = URI("https", null, uri.host, uri.port, "/v1/games", null, null)
            .toURL().toString() + "?" + query
        val connection = URI(url).toURL().openConnection() as HttpsURLConnection
        try {
            connection.connectTimeout = 8_000
            connection.readTimeout = 8_000
            connection.instanceFollowRedirects = false
            connection.useCaches = false
            connection.setRequestProperty("Authorization", "Bearer $token")
            connection.setRequestProperty("Accept", "application/json")
            when (connection.responseCode) {
                200 -> Unit
                401 -> throw ScheduleFailure("The server rejected the mobile access token.")
                503 -> throw ScheduleFailure("The server's stored schedule is unavailable.")
                else -> throw ScheduleFailure("The server did not return a usable schedule.")
            }
            val body = connection.inputStream.use { input ->
                val output = ByteArrayOutputStream()
                val buffer = ByteArray(8192)
                while (true) {
                    val n = input.read(buffer)
                    if (n < 0) break
                    if (n > MAX_BODY - output.size()) throw ScheduleFailure("The schedule is too large.")
                    output.write(buffer, 0, n)
                }
                output.toString(Charsets.UTF_8.name())
            }
            return decode(body, sport)
        } finally {
            connection.disconnect()
        }
    }

    private fun decode(body: String, sport: String?): Slate {
        val result = JSONObject(body)
        require(result.getString("source") == "stored")
        val day = LocalDate.parse(result.getString("date"))
        val zone = ZoneId.of(result.getString("timezone"))
        val games = result.getJSONArray("games")
        require(games.length() in 0..200)
        val rows = List(games.length()) { i ->
            val row = games.getJSONObject(i)
            val league = row.getString("sport")
            val starts = OffsetDateTime.parse(row.getString("starts_at"))
            require(league in supportedSports && (sport == null || sport == league))
            require(starts.atZoneSameInstant(zone).toLocalDate() == day)
            ScheduleGame(row.getString("game_id"), league, row.getString("home_team"),
                row.getString("away_team"), starts)
        }
        require(rows.map(ScheduleGame::id).distinct().size == rows.size)
        return Slate(day, zone.id, rows, truncated = result.getBoolean("truncated"))
    }
}
