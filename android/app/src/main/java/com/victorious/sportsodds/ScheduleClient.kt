package com.victorious.sportsodds

import android.net.Uri
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.net.URI
import java.nio.ByteBuffer
import java.nio.charset.CharacterCodingException
import java.nio.charset.CodingErrorAction
import java.time.Duration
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

internal data class RegisteredReport(val id: String, val sport: String, val cutoff: OffsetDateTime)

internal data class StoredEvidenceRef(val id: Long, val checkedAt: OffsetDateTime)

internal data class StoredProvenance(
    val coverageVerifiedAt: OffsetDateTime,
    val coverageRevisionId: Long?, val coverageKnownAt: OffsetDateTime?,
    val newsReviewedAt: OffsetDateTime?, val newsCheckFetchId: Long?,
    val newsKnownAt: OffsetDateTime?,
    val lineFreshnessAt: OffsetDateTime?, val lineFetchId: Long?,
    val availability: StoredEvidenceRef?, val matchup: StoredEvidenceRef?,
)

internal data class GuidedAnswers(val decision: String, val coverage: String, val line: String, val timing: String?)

internal enum class EvidenceKind(val key: String, val label: String) {
    LINE("line", "Line"),
    INJURY("injury", "Injury"),
    AVAILABILITY("availability", "Availability"),
    MATCHUP("matchup", "Matchup"),
    NEWS("news", "News"),
}

internal enum class HistoricalEvidence { WITHIN_WINDOW, OUTSIDE_WINDOW, MISSING }

internal enum class CoverageState { COMPLETE, METRICS_MISSING, ELIGIBILITY_UNVERIFIED, INCOMPLETE_UNSPECIFIED }

internal data class StoredReport(
    val cutoff: OffsetDateTime, val player: String, val metric: String,
    val sport: String, val scope: String, val direction: String, val line: String?,
    val status: String, val hits: Int?, val coverageState: CoverageState,
    val evidenceFetchIds: List<Long>, val reasons: List<String>, val provenance: StoredProvenance,
    val guidedAnswers: GuidedAnswers?,
    val evidenceFreshness: Map<EvidenceKind, HistoricalEvidence>?,
    val revisionTag: String?,
)

internal data class ResearchChatAnswer(
    val text: String, val citation: String?, val grounded: Boolean, val refused: Boolean,
)

internal data class StoredLine(
    val playerName: String, val metric: String, val line: String,
    val observedAt: OffsetDateTime, val fresh: Boolean,
)

internal data class GameLines(
    val gameId: String, val asOf: OffsetDateTime, val lines: List<StoredLine>, val truncated: Boolean,
)

internal class ScheduleFailure(message: String) : Exception(message)
internal class MobileTokenRejected : Exception()

internal object ScheduleClient {
    private const val MAX_BODY = 256 * 1024
    private val storedLineWindow = Duration.ofMinutes(30)
    private val tokenPattern = Regex("[A-Za-z0-9_-]{43,128}")
    private val supportedSports = setOf("NBA", "NFL", "MLB")
    private val researchGameId = Regex("[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")

    fun demo() = Slate(null, null, listOf(
        ScheduleGame("demo-nba", "NBA", "Demo Owls", "Demo Bears", null),
        ScheduleGame("demo-nfl", "NFL", "Demo Summit", "Demo Waves", null),
        ScheduleGame("demo-mlb", "MLB", "Demo Comets", "Demo Pines", null),
    ), demo = true)

    fun fetch(origin: String, token: String, sport: String?, dayOffset: Int): Slate {
        require(sport == null || sport in supportedSports)
        require(dayOffset in -1..1)
        val localZone = ZoneId.systemDefault().id
        val zone = localZone.takeIf { it.matches(Regex("[A-Za-z0-9_+/-]{1,80}")) } ?: "UTC"
        // Pin the request to one local day even if the server processes it after midnight.
        val requestedDay = LocalDate.now(ZoneId.of(zone)).plusDays(dayOffset.toLong())
        val query = Uri.Builder().appendQueryParameter("zone", zone).apply {
            if (sport != null) appendQueryParameter("sport", sport)
            appendQueryParameter("day", requestedDay.toString())
        }.build().encodedQuery
        return decode(request(origin, token, "/v1/games", query), sport, zone, requestedDay)
    }

    private val lineMetric = Regex("[a-z][a-z0-9_]{0,63}")
    private val lineValue = Regex("-?[0-9]{1,6}(\\.[0-9]{1,4})?")

    /** Latest stored player-prop line per player and metric for one upcoming stored game. */
    fun lines(origin: String, token: String, game: ScheduleGame): GameLines {
        if (!game.id.matches(researchGameId)) {
            throw ScheduleFailure("This game ID is not supported by the lines service.")
        }
        val query = Uri.Builder().appendQueryParameter("game_id", game.id).build().encodedQuery
        val result = JSONObject(request(origin, token, "/v1/lines", query))
        if (result.opt("source") != "stored" || result.opt("game_id") != game.id) {
            throw ScheduleFailure("The server did not return stored lines for this game.")
        }
        if (result.opt("max_line_age_minutes") != 30) {
            throw ScheduleFailure("The server uses a different line-age rule.")
        }
        val startsAt = OffsetDateTime.parse(result.getString("starts_at"))
        if (game.startsAt != null && !startsAt.isEqual(game.startsAt)) {
            throw ScheduleFailure("The stored lines are for a different kickoff. Reload the schedule.")
        }
        val asOf = OffsetDateTime.parse(result.getString("as_of"))
        if (!asOf.isBefore(startsAt)) throw ScheduleFailure("Lines are pre-game only; this game has started.")
        val rows = result.getJSONArray("lines")
        require(rows.length() in 0..500)
        val lines = List(rows.length()) { i ->
            val row = rows.getJSONObject(i)
            val metric = row.getString("metric")
            val value = row.getString("line")
            val observed = OffsetDateTime.parse(row.getString("observed_at"))
            val known = OffsetDateTime.parse(row.getString("known_at"))
            val fresh = row.opt("fresh") as? Boolean
                ?: throw ScheduleFailure("The stored lines had an invalid freshness flag.")
            require(metric.matches(lineMetric) && value.matches(lineValue))
            require(!observed.isAfter(known) && !known.isAfter(asOf))
            // The server's flag must agree with the 30-minute window measured here.
            require(fresh == (Duration.between(observed, asOf) <= storedLineWindow))
            StoredLine(scheduleLabel(row, "player_name", 200), metric, value, observed, fresh)
        }
        val truncated = result.opt("truncated") as? Boolean
            ?: throw ScheduleFailure("The stored lines had an invalid truncation flag.")
        return GameLines(game.id, asOf, lines, truncated)
    }

    fun notebook(origin: String, token: String): List<RegisteredReport> {
        val result = JSONObject(request(origin, token, "/v1/research", null))
        require(result.getString("mode") == "registered_stored_snapshots")
        require(result.opt("live_verified") == false)
        val reports = result.getJSONArray("reports")
        require(reports.length() in 0..128)
        val rows = List(reports.length()) { i ->
            val row = reports.getJSONObject(i)
            val id = row.getString("game_id")
            val sport = row.getString("sport")
            require(id.matches(researchGameId) && sport in supportedSports)
            RegisteredReport(id, sport, OffsetDateTime.parse(row.getString("cutoff")))
        }
        require(rows.map(RegisteredReport::id).distinct().size == rows.size)
        return rows
    }

    fun research(
        origin: String, token: String, gameId: String, registration: RegisteredReport?,
        scheduledGame: ScheduleGame?,
    ): StoredReport {
        require((registration == null) != (scheduledGame == null))
        if (!gameId.matches(researchGameId)) {
            throw ScheduleFailure("This game ID is not supported by the evidence service.")
        }
        val result = JSONObject(request(origin, token, "/v1/research/$gameId", null))
        require(result.getString("mode") == "stored_pre_game_snapshot")
        require(result.opt("live_verified") == false && result.getString("game_id") == gameId)
        val cutoff = OffsetDateTime.parse(result.getString("as_of"))
        if (registration != null && (registration.id != gameId ||
                registration.sport != result.getString("sport") || !registration.cutoff.isEqual(cutoff))) {
            throw ScheduleFailure("This registration changed. Reload the notebook and try again.")
        }
        val sport = result.getString("sport")
        if (scheduledGame != null) {
            val starts = scheduledGame.startsAt
            if (scheduledGame.id != gameId || scheduledGame.sport != sport ||
                starts == null || !cutoff.isBefore(starts)
            ) {
                throw ScheduleFailure("This report doesn't match the stored schedule. Reload the schedule and try again.")
            }
        }
        val scope = result.getString("scope")
        val direction = result.getString("direction")
        require(sport in supportedSports && direction in setOf("over", "under"))
        require(scope == "all" || (sport == "MLB" && scope in setOf("starts", "relief")))
        val line = when (val wire = result.get("line")) {
            JSONObject.NULL -> null
            is String -> wire.also { require(it.length in 1..80 && it.toBigDecimalOrNull() != null) }
            else -> throw ScheduleFailure("The stored line was not in the expected format.")
        }
        val status = result.getString("status")
        require(status in setOf("qualified_at_cutoff", "not_qualified_at_cutoff", "withheld"))
        val q = when (val wire = result.get("qualification")) {
            JSONObject.NULL -> null
            is JSONObject -> wire
            else -> throw ScheduleFailure("The stored qualification details are invalid.")
        }
        require((status == "withheld") == (q == null))
        val hits = q?.let {
            require(it.get("window") == 15)
            when (val wire = it.get("hits")) {
                JSONObject.NULL -> null
                is Int -> wire.also { count -> require(count in 0..15) }
                else -> throw ScheduleFailure("The stored hit count is invalid.")
            }
        }
        val coverage = result.getJSONObject("coverage")
        val complete = coverage.get("complete") as? Boolean
            ?: throw ScheduleFailure("The stored coverage details are invalid.")
        val eligibilityComplete = if (coverage.has("eligibility_complete")) {
            coverage.get("eligibility_complete") as? Boolean
                ?: throw ScheduleFailure("The stored coverage details are invalid.")
        } else null
        require(!complete || eligibilityComplete != false)
        val coverageState = when {
            complete -> CoverageState.COMPLETE
            eligibilityComplete == true -> CoverageState.METRICS_MISSING
            eligibilityComplete == false -> CoverageState.ELIGIBILITY_UNVERIFIED
            else -> CoverageState.INCOMPLETE_UNSPECIFIED
        }
        require(q == null || complete)
        require(status != "qualified_at_cutoff" || (line != null && hits != null && hits >= 13))
        val provenance = result.getJSONObject("provenance")
        val sources = provenance.getJSONArray("line_and_stat_fetch_ids")
        val reasonRows = result.getJSONArray("reasons")
        require(sources.length() <= 16 && reasonRows.length() <= 25)
        val evidenceFetchIds = List(sources.length()) { evidenceId(sources.get(it)) }
        require(evidenceFetchIds.toSet().size == evidenceFetchIds.size)
        val verified = verifiedProvenance(provenance, cutoff)
        val lineReference = verified.lineFetchId
        val lineAge = verified.lineFreshnessAt?.let { Duration.between(it, cutoff) }
        if (line != null && lineAge != null && lineAge > storedLineWindow) {
            throw ScheduleFailure("This stored report includes a stale line value. Reload the report after the server is corrected.")
        }
        // A rejected old line can retain its evidence without publishing a value or a score.
        if (line == null && lineReference != null) {
            require(lineAge != null && lineAge > storedLineWindow)
        }
        if (line == null && q != null) {
            require(status == "not_qualified_at_cutoff" && lineReference != null && hits == null)
            require(q.get("tier") == JSONObject.NULL)
        }
        if (lineReference != null && lineReference !in evidenceFetchIds) {
            throw ScheduleFailure("The stored line reference doesn't match this report.")
        }
        val timing = readEvidenceFreshness(
            result.optJSONObject("evidence_freshness"),
            provenance.getJSONObject("context_checked_at"), verified.lineFreshnessAt, cutoff,
        )
        return StoredReport(
            cutoff, result.getString("player_id").take(128),
            result.getString("metric").take(128), sport, scope, direction, line,
            status, hits, coverageState, evidenceFetchIds,
            List(reasonRows.length()) { reasonRows.getString(it).take(200) },
            verified,
            readGuidedAnswers(result.optJSONObject("guided_answers"), timing != null),
            timing,
            (result.opt("report_revision") as? String)?.takeIf {
                it.length == 67 && it.matches(Regex("v1:[0-9a-f]{64}"))
            },
        )
    }

    private fun readEvidenceFreshness(
        row: JSONObject?, context: JSONObject, lineAt: OffsetDateTime?, cutoff: OffsetDateTime,
    ): Map<EvidenceKind, HistoricalEvidence>? {
        if (row == null) return null
        val checks = mutableMapOf<EvidenceKind, HistoricalEvidence>()
        for (kind in EvidenceKind.entries) {
            val declared = when (row.opt(kind.key)) {
                "within_window" -> HistoricalEvidence.WITHIN_WINDOW
                "outside_window" -> HistoricalEvidence.OUTSIDE_WINDOW
                "missing" -> HistoricalEvidence.MISSING
                else -> return null
            }
            val observed = if (kind == EvidenceKind.LINE) lineAt else if (!context.has(kind.key)) null else {
                val stamp = context.opt(kind.key) as? String ?: return null
                runCatching { OffsetDateTime.parse(stamp) }.getOrNull() ?: return null
            }
            // Mirror the documented API default windows for display consistency only.
            // A changed or contradictory contract hides this optional explanation.
            val age = observed?.let { Duration.between(it, cutoff) }
            val maxAge = if (kind == EvidenceKind.LINE) storedLineWindow else Duration.ofHours(2)
            val expected = when {
                age == null -> HistoricalEvidence.MISSING
                !age.isNegative && age <= maxAge -> HistoricalEvidence.WITHIN_WINDOW
                else -> HistoricalEvidence.OUTSIDE_WINDOW
            }
            if (declared != expected) return null
            checks[kind] = declared
        }
        return checks.toMap()
    }

    private fun readGuidedAnswers(row: JSONObject?, timingUsable: Boolean): GuidedAnswers? {
        if (row == null) return null

        fun answer(key: String): String? = (row.opt(key) as? String)?.takeIf { text ->
            text.length in 1..280 && text.isNotBlank() && text.none { Character.isISOControl(it) }
        }

        return GuidedAnswers(
            answer("decision") ?: return null,
            answer("coverage") ?: return null,
            answer("line") ?: return null,
            if (timingUsable) answer("timing") else null,
        )
    }

    private fun verifiedProvenance(row: JSONObject, cutoff: OffsetDateTime): StoredProvenance {
        val verified = OffsetDateTime.parse(row.getString("coverage_verified_at"))
        require(!verified.isAfter(cutoff))
        val coverageId = optionalEvidenceId(row, "coverage_revision_id")
        val coverageKnown = if (row.has("coverage_known_at")) {
            OffsetDateTime.parse(row.getString("coverage_known_at"))
        } else null
        require((coverageId == null) == (coverageKnown == null))
        require(coverageKnown == null || (!coverageKnown.isAfter(cutoff) && !coverageKnown.isBefore(verified)))
        val checks = row.getJSONObject("context_checked_at")
        val newsAt = if (checks.has("news")) OffsetDateTime.parse(checks.getString("news")) else null
        val newsId = optionalEvidenceId(row, "news_check_fetch_id")
        require(newsId == null || newsAt != null)
        require(newsAt == null || !newsAt.isAfter(cutoff))
        val newsKnownAt = if (row.has("news_check_known_at")) {
            val reviewedAt = requireNotNull(newsAt)
            require(newsId != null)
            OffsetDateTime.parse(row.getString("news_check_known_at")).also {
                require(!it.isBefore(reviewedAt) && !it.isAfter(cutoff))
            }
        } else null
        val lineId = optionalEvidenceId(row, "line_fetch_id")
        val lineAt = if (row.has("line_freshness_at")) {
            OffsetDateTime.parse(row.getString("line_freshness_at"))
        } else null
        require((lineId == null) == (lineAt == null))
        require(lineAt == null || !lineAt.isAfter(cutoff))
        fun contextReference(idKey: String, checkKey: String): StoredEvidenceRef? {
            val id = optionalEvidenceId(row, idKey) ?: return null
            val checkedAt = OffsetDateTime.parse(checks.getString(checkKey))
            require(!checkedAt.isAfter(cutoff))
            return StoredEvidenceRef(id, checkedAt)
        }

        val availability = contextReference("availability_check_fetch_id", "availability")
        if (availability != null) {
            val injuryAt = OffsetDateTime.parse(checks.getString("injury"))
            require(injuryAt.isEqual(availability.checkedAt))
        }
        val matchup = contextReference("matchup_check_fetch_id", "matchup")
        return StoredProvenance(
            verified, coverageId, coverageKnown, newsAt, newsId, newsKnownAt, lineAt, lineId, availability, matchup,
        )
    }

    private fun optionalEvidenceId(row: JSONObject, key: String): Long? {
        if (!row.has(key)) return null
        return evidenceId(row.get(key))
    }

    private fun evidenceId(wire: Any): Long {
        val value = when (wire) {
            is Int -> wire.toLong()
            is Long -> wire
            else -> throw ScheduleFailure("The stored evidence reference is invalid.")
        }
        require(value > 0)
        return value
    }

    fun askStoredResearch(origin: String, token: String, question: String): ResearchChatAnswer {
        require(question.isNotBlank() && question.length <= 500)
        require(Charsets.UTF_8.newEncoder().canEncode(question))
        val payload = JSONObject().put("question", question).toString().toByteArray(Charsets.UTF_8)
        require(payload.size <= 4_096)
        val result = JSONObject(request(origin, token, "/v1/research-chat", null, payload))
        require(result.opt("mode") == "stored_evidence" && result.opt("live_verified") == false)
        require(result.opt("responder") == "deterministic")
        val text = requireNotNull(result.opt("text") as? String)
        require(text.isNotBlank() && Character.codePointCount(text, 0, text.length) <= 4_000)
        require(text.none { it.isISOControl() && it != '\n' && it != '\t' })
        val grounded = requireNotNull(result.opt("grounded") as? Boolean)
        val toolCalls = requireNotNull(result.opt("tool_calls") as? Int)
        require(toolCalls in 0..1)
        val citations = result.getJSONArray("citations")
        val refused = when (val value = result.get("refused")) {
            JSONObject.NULL -> false
            is String -> { require(value.isNotBlank() && value.length <= 40); true }
            else -> throw IllegalArgumentException("Invalid stored chat refusal")
        }
        require(citations.length() == (if (grounded) 1 else 0))
        require(!grounded || (!refused && toolCalls == 1))
        val citation = if (!grounded) null else chatCitation(citations.getJSONObject(0))
        return ResearchChatAnswer(text, citation, grounded, refused)
    }

    private fun chatCitation(row: JSONObject): String = when (row.opt("source")) {
        "stored_schedule" -> {
            val wire = requireNotNull(row.opt("day") as? String)
            val day = LocalDate.parse(wire)
            require(day.toString() == wire && row.length() == 2)
            "Source: stored schedule for $day (UTC)"
        }
        "stored_report_index" -> {
            require(row.length() == 1)
            "Source: saved report index"
        }
        "stored_report" -> {
            val game = requireNotNull(row.opt("game_id") as? String)
            require(game.matches(researchGameId))
            val cutoff = OffsetDateTime.parse(requireNotNull(row.opt("as_of") as? String))
            val ids = if (!row.has("fetch_ids")) emptyList() else {
                val values = row.getJSONArray("fetch_ids")
                require(values.length() in 1..128)
                List(values.length()) { evidenceId(values.get(it)) }
            }
            require(row.length() == (if (ids.isEmpty()) 3 else 4))
            val suffix = if (ids.isEmpty()) "" else " · evidence ${ids.joinToString(", ")}"
            "Source: saved report $game · cutoff $cutoff$suffix"
        }
        else -> throw IllegalArgumentException("Unknown stored chat citation")
    }

    private fun request(
        origin: String, token: String, path: String, query: String?, jsonBody: ByteArray? = null,
    ): String {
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
        val url = URI("https", null, uri.host, uri.port, path, null, null).toURL().toString() +
            (query?.let { "?$it" } ?: "")
        val connection = URI(url).toURL().openConnection() as HttpsURLConnection
        try {
            connection.connectTimeout = 8_000
            connection.readTimeout = 8_000
            connection.instanceFollowRedirects = false
            connection.useCaches = false
            connection.setRequestProperty("Authorization", "Bearer $token")
            connection.setRequestProperty("Accept", "application/json")
            if (jsonBody != null) {
                connection.requestMethod = "POST"
                connection.doOutput = true
                connection.setFixedLengthStreamingMode(jsonBody.size)
                connection.setRequestProperty("Content-Type", "application/json; charset=utf-8")
                connection.outputStream.use { it.write(jsonBody) }
            }
            when (connection.responseCode) {
                200 -> Unit
                401 -> throw MobileTokenRejected()
                404 -> throw ScheduleFailure(if (jsonBody == null) "No stored record is registered."
                    else "Stored research chat is not enabled on this server.")
                409 -> throw ScheduleFailure("This game has started. Stored lines are pre-game only.")
                503 -> throw ScheduleFailure("Stored data is unavailable on this server.")
                else -> throw ScheduleFailure("The server did not return usable stored data.")
            }
            val body = connection.inputStream.use { input ->
                val output = ByteArrayOutputStream()
                val buffer = ByteArray(8192)
                while (true) {
                    val n = input.read(buffer)
                    if (n < 0) break
                    if (n > MAX_BODY - output.size()) throw ScheduleFailure("The stored response is too large.")
                    output.write(buffer, 0, n)
                }
                try {
                    Charsets.UTF_8.newDecoder()
                        .onMalformedInput(CodingErrorAction.REPORT)
                        .onUnmappableCharacter(CodingErrorAction.REPORT)
                        .decode(ByteBuffer.wrap(output.toByteArray()))
                        .toString()
                } catch (_: CharacterCodingException) {
                    throw ScheduleFailure("The stored response was not valid UTF-8.")
                }
            }
            return body
        } finally {
            connection.disconnect()
        }
    }

    // Match printable stored labels, counting Unicode code points rather than UTF-16 units.
    private val nonPrintableScheduleLabel = Regex("[\\p{C}\\p{Z}]")

    private fun scheduleText(row: JSONObject, key: String): String =
        row.opt(key) as? String ?: throw ScheduleFailure("The stored schedule had an invalid field.")

    private fun scheduleLabel(row: JSONObject, key: String, maxLength: Int): String {
        val label = scheduleText(row, key)
        if (label.length !in 1..(maxLength * 2) ||
            Character.codePointCount(label, 0, label.length) > maxLength ||
            label.isBlank() || nonPrintableScheduleLabel.containsMatchIn(label.replace(" ", ""))
        ) {
            throw ScheduleFailure("The stored schedule had an invalid game or team label.")
        }
        return label
    }

    private fun decode(body: String, sport: String?, requestedZone: String, requestedDay: LocalDate): Slate {
        val result = JSONObject(body)
        if (result.opt("source") != "stored" || result.opt("freshness_verified") != false) {
            throw ScheduleFailure("The server did not return a stored, non-live schedule.")
        }
        val day = LocalDate.parse(scheduleText(result, "date"))
        if (day != requestedDay) {
            throw ScheduleFailure("The stored schedule did not match the requested date.")
        }
        if (result.opt("timezone") != requestedZone) {
            throw ScheduleFailure("The stored schedule did not match the requested time zone.")
        }
        val zone = ZoneId.of(requestedZone)
        val games = result.getJSONArray("games")
        require(games.length() in 0..200)
        val rows = List(games.length()) { i ->
            val row = games.getJSONObject(i)
            val league = scheduleText(row, "sport")
            val starts = OffsetDateTime.parse(scheduleText(row, "starts_at"))
            require(league in supportedSports && (sport == null || sport == league))
            require(starts.atZoneSameInstant(zone).toLocalDate() == day)
            ScheduleGame(scheduleLabel(row, "game_id", 128), league, scheduleLabel(row, "home_team", 200),
                scheduleLabel(row, "away_team", 200), starts)
        }
        require(rows.map(ScheduleGame::id).distinct().size == rows.size)
        val truncated = result.opt("truncated") as? Boolean
            ?: throw ScheduleFailure("The stored schedule had an invalid truncation flag.")
        return Slate(day, zone.id, rows, truncated = truncated)
    }
}
