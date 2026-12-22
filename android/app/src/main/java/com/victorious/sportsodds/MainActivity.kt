package com.victorious.sportsodds

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.enableEdgeToEdge
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            MaterialTheme(colorScheme = darkColorScheme(primary = Color(0xFF7CDDF8),
                tertiary = Color(0xFFFFB0CD), background = Color(0xFF10141A))) {
                ScheduleScreen()
            }
        }
    }
}

private data class RegistrationKey(val gameId: String, val sport: String, val cutoff: Instant)

private fun RegisteredReport.markKey() = RegistrationKey(id, sport, cutoff.toInstant())

private data class MarkedReport(
    val revision: String,
    val status: String,
    val coverage: CoverageState,
    val hits: Int?,
    val evidenceIds: Set<Long>,
    val provenance: StoredProvenance,
)

private fun StoredEvidenceRef?.identity() = this?.let { it.id to it.checkedAt.toInstant() }

private fun MarkedReport.changedFields(current: StoredReport): List<String> = buildList {
    if (status != current.status) add("decision")
    if (coverage != current.coverageState) add("coverage")
    if (hits != current.hits) add("historical hit count")
    val now = current.provenance
    if (evidenceIds != current.evidenceFetchIds.toSet() ||
        provenance.lineFetchId != now.lineFetchId ||
        provenance.lineFreshnessAt?.toInstant() != now.lineFreshnessAt?.toInstant()
    ) add("line or statistic evidence")
    if (provenance.coverageRevisionId != now.coverageRevisionId ||
        provenance.coverageVerifiedAt.toInstant() != now.coverageVerifiedAt.toInstant() ||
        provenance.coverageKnownAt?.toInstant() != now.coverageKnownAt?.toInstant()
    ) add("eligibility evidence")
    if (provenance.availability.identity() != now.availability.identity()) add("injury or availability evidence")
    if (provenance.matchup.identity() != now.matchup.identity()) add("matchup evidence")
    if (provenance.newsCheckFetchId != now.newsCheckFetchId ||
        provenance.newsReviewedAt?.toInstant() != now.newsReviewedAt?.toInstant() ||
        provenance.newsKnownAt?.toInstant() != now.newsKnownAt?.toInstant()
    ) add("news review evidence")
}

@Composable
private fun ScheduleScreen() {
    var origin by remember { mutableStateOf("") }
    var token by remember { mutableStateOf("") } // Session only; never saved or logged.
    var league by remember { mutableStateOf<String?>(null) }
    var dayOffset by remember { mutableIntStateOf(0) }
    var teamFilter by remember { mutableStateOf("") }
    var notebookQuery by remember { mutableStateOf("") }
    var slate by remember { mutableStateOf<Slate?>(null) }
    var selected by remember { mutableStateOf<ScheduleGame?>(null) }
    var notebook by remember { mutableStateOf<List<RegisteredReport>?>(null) }
    var reviewedVersions by remember { mutableStateOf<Map<RegistrationKey, MarkedReport>>(emptyMap()) }
    var showMarkedOnly by remember { mutableStateOf(false) }
    var registered by remember { mutableStateOf<RegisteredReport?>(null) }
    var loadingNotebook by remember { mutableStateOf(false) }
    var loadingChat by remember { mutableStateOf(false) }
    var chatQuestion by remember { mutableStateOf("") }
    var chatAnswer by remember { mutableStateOf<ResearchChatAnswer?>(null) }
    var chatError by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    var listRevision by remember { mutableIntStateOf(0) }
    var listJob by remember { mutableStateOf<Job?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var report by remember { mutableStateOf<StoredReport?>(null) }
    var evidenceError by remember { mutableStateOf<String?>(null) }
    var evidenceBusy by remember { mutableStateOf(false) }
    var reportRevision by remember { mutableIntStateOf(0) }
    var reportJob by remember { mutableStateOf<Job?>(null) }
    var gameLines by remember { mutableStateOf<GameLines?>(null) }
    var linesError by remember { mutableStateOf<String?>(null) }
    var linesBusy by remember { mutableStateOf(false) }
    var linesRevision by remember { mutableIntStateOf(0) }
    var linesJob by remember { mutableStateOf<Job?>(null) }
    val scope = rememberCoroutineScope()

    fun closeReport() {
        reportRevision += 1
        reportJob?.cancel()
        reportJob = null
        evidenceError = null
        evidenceBusy = false
        report = null
        linesRevision += 1
        linesJob?.cancel()
        linesJob = null
        gameLines = null
        linesError = null
        linesBusy = false
        selected = null
        registered = null
    }

    fun finishListLoad() {
        listJob = null
        busy = false
        loadingNotebook = false
        loadingChat = false
    }

    fun clearChat() {
        chatQuestion = ""
        chatAnswer = null
        chatError = null
    }

    fun clearStoredData() {
        // Invalidate pending responses before cancellation can run their cleanup.
        listRevision += 1
        listJob?.cancel()
        finishListLoad()
        closeReport()
        clearChat()
        teamFilter = ""
        notebookQuery = ""
        slate = null
        notebook = null
        reviewedVersions = emptyMap()
        showMarkedOnly = false
        error = null
    }

    fun clearSession() {
        clearStoredData()
        origin = ""
        token = ""
        league = null
        dayOffset = 0
    }

    fun changeOrigin(input: String) {
        val next = input.take(512)
        if (next == origin) return
        clearStoredData()
        // A token entered for one origin must not silently travel to another.
        token = ""
        origin = next
    }

    fun changeToken(input: String) {
        val next = input.take(128)
        if (next == token) return
        clearStoredData()
        token = next
    }

    fun discardRejectedSession() {
        val server = origin
        clearSession()
        origin = server
        error = "The server rejected the token. Enter a current token to load stored data again."
    }

    fun askSavedResearch() {
        val question = chatQuestion.trim()
        if (busy || origin.isBlank() || token.isBlank() || question.isBlank()) return
        val server = origin
        val secret = token
        busy = true
        loadingChat = true
        chatAnswer = null
        chatError = null
        val revision = ++listRevision
        listJob = scope.launch {
            try {
                val reply = withContext(Dispatchers.IO) {
                    ScheduleClient.askStoredResearch(server, secret, question)
                }
                if (listRevision == revision) chatAnswer = reply
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (_: MobileTokenRejected) {
                if (listRevision == revision) discardRejectedSession()
            } catch (failure: ScheduleFailure) {
                if (listRevision == revision) chatError = failure.message
            } catch (_: Exception) {
                if (listRevision == revision) chatError = "Could not read a valid saved research answer."
            } finally {
                if (listRevision == revision) finishListLoad()
            }
        }
    }

    BackHandler(enabled = selected != null || registered != null) { closeReport() }

    Surface(modifier = Modifier.fillMaxSize()) {
        val game = selected
        val registration = registered
        if (game != null || registration != null) {
            val gameId = game?.id ?: requireNotNull(registration).id
            LazyColumn(
                modifier = Modifier.fillMaxSize().safeDrawingPadding().imePadding(),
                contentPadding = PaddingValues(20.dp),
                verticalArrangement = Arrangement.spacedBy(14.dp),
            ) {
                item {
                    TextButton(onClick = { closeReport() }) {
                        Text(if (registration != null) "Back to notebook" else "Back to schedule")
                    }
                    TextButton(onClick = { clearSession() }) { Text("Clear this session") }
                }
                if (registration != null) {
                    item { Text(registration.sport, style = MaterialTheme.typography.labelLarge) }
                    item {
                        Text(
                            "Game ${registration.id}",
                            modifier = Modifier.semantics { heading() },
                            style = MaterialTheme.typography.headlineMedium,
                        )
                    }
                    item { Text("Registered cutoff: ${registration.cutoff.format(DateTimeFormatter.ISO_OFFSET_DATE_TIME)}") }
                    item { Text("The registration does not verify coverage or qualification.") }
                } else if (game != null) {
                    item { Text(game.sport, style = MaterialTheme.typography.labelLarge) }
                    item {
                        Text(
                            "${game.away} at ${game.home}",
                            modifier = Modifier.semantics { heading() },
                            style = MaterialTheme.typography.headlineMedium,
                        )
                    }
                    item {
                        Text(if (slate?.demo == true) "Example game only. This is not a live matchup."
                            else "Stored game. Schedule freshness has not been verified.")
                    }
                }
                if (slate?.demo == true) {
                    item {
                        Text("No research evidence", style = MaterialTheme.typography.titleMedium)
                        Text("Synthetic examples cannot produce research results.")
                    }
                } else {
                    item {
                        Button(enabled = !evidenceBusy, onClick = {
                            val server = origin
                            val secret = token
                            evidenceError = null; report = null; evidenceBusy = true
                            val revision = ++reportRevision
                            reportJob = scope.launch {
                                try {
                                    val received = withContext(Dispatchers.IO) {
                                        ScheduleClient.research(server, secret, gameId, registration, game)
                                    }
                                    if (reportRevision == revision) report = received
                                } catch (cancel: CancellationException) {
                                    throw cancel
                                } catch (_: MobileTokenRejected) {
                                    if (reportRevision == revision) discardRejectedSession()
                                } catch (failure: ScheduleFailure) {
                                    if (reportRevision == revision) evidenceError = failure.message
                                } catch (_: Exception) {
                                    if (reportRevision == revision) {
                                        evidenceError = "Could not read a valid stored research snapshot."
                                    }
                                } finally {
                                    if (reportRevision == revision) evidenceBusy = false
                                }
                            }
                        }) { Text("Load stored research") }
                    }
                    item {
                        Column(
                            modifier = Modifier.semantics(mergeDescendants = true) { liveRegion = LiveRegionMode.Polite },
                            verticalArrangement = Arrangement.spacedBy(4.dp),
                        ) {
                            val loadError = evidenceError
                            when {
                                evidenceBusy -> {
                                    LinearProgressIndicator(Modifier.fillMaxWidth())
                                    Text("Loading stored research…")
                                }
                                loadError != null -> Text(loadError, color = MaterialTheme.colorScheme.error)
                                report != null -> Text("Stored research loaded. Review the report below.")
                                else -> Unit
                            }
                        }
                    }
                    if (game != null && registration == null) {
                        item {
                            OutlinedButton(enabled = !linesBusy, onClick = {
                                val server = origin
                                val secret = token
                                linesError = null; gameLines = null; linesBusy = true
                                val revision = ++linesRevision
                                linesJob = scope.launch {
                                    try {
                                        val received = withContext(Dispatchers.IO) {
                                            ScheduleClient.lines(server, secret, game)
                                        }
                                        if (linesRevision == revision) gameLines = received
                                    } catch (cancel: CancellationException) {
                                        throw cancel
                                    } catch (_: MobileTokenRejected) {
                                        if (linesRevision == revision) discardRejectedSession()
                                    } catch (failure: ScheduleFailure) {
                                        if (linesRevision == revision) linesError = failure.message
                                    } catch (_: Exception) {
                                        if (linesRevision == revision) linesError = "Could not read valid stored lines."
                                    } finally {
                                        if (linesRevision == revision) linesBusy = false
                                    }
                                }
                            }) { Text("Load stored lines") }
                        }
                        item {
                            Column(
                                modifier = Modifier.semantics(mergeDescendants = true) { liveRegion = LiveRegionMode.Polite },
                                verticalArrangement = Arrangement.spacedBy(4.dp),
                            ) {
                                val loaded = gameLines
                                val failure = linesError
                                when {
                                    linesBusy -> {
                                        LinearProgressIndicator(Modifier.fillMaxWidth())
                                        Text("Loading stored lines…")
                                    }
                                    failure != null -> Text(failure, color = MaterialTheme.colorScheme.error)
                                    loaded != null && loaded.lines.isEmpty() ->
                                        Text("No stored lines for this game yet.")
                                    loaded != null -> StoredLines(loaded)
                                    else -> Unit
                                }
                            }
                        }
                    }
                    report?.let { snapshot ->
                        if (registration != null) {
                            val markKey = registration.markKey()
                            val saved = reviewedVersions[markKey]
                            val current = snapshot.revisionTag
                            item {
                                if (saved != null) {
                                    Text(when {
                                        current == null -> "Cannot compare this report with the marked version."
                                        current == saved.revision -> "Matches the version marked this session."
                                        else -> "This report differs from the version marked this session."
                                    })
                                    if (current != null && current != saved.revision) {
                                        val fields = saved.changedFields(snapshot)
                                        Text(if (fields.isEmpty()) {
                                            "No change identified in the tracked fields. Other stored details may differ."
                                        } else {
                                            "Changed since marked: ${fields.joinToString(", ")}."
                                        })
                                    }
                                }
                                if (current != null && current != saved?.revision) {
                                    TextButton(
                                        enabled = saved != null || reviewedVersions.size < 128,
                                        onClick = {
                                            val mark = MarkedReport(
                                                current, snapshot.status, snapshot.coverageState, snapshot.hits,
                                                snapshot.evidenceFetchIds.toSet(), snapshot.provenance,
                                            )
                                            reviewedVersions = reviewedVersions + (markKey to mark)
                                        },
                                    ) { Text(if (saved == null) "Mark version for this session" else "Replace marked version") }
                                }
                                if (saved != null) {
                                    TextButton(onClick = { reviewedVersions = reviewedVersions - markKey }) {
                                        Text("Remove marked version")
                                    }
                                }
                            }
                        }
                        item { ResearchDetails(snapshot, gameId) }
                    }
                }
            }
        } else {
            LazyColumn(
                modifier = Modifier.fillMaxSize().safeDrawingPadding().imePadding(),
                contentPadding = PaddingValues(20.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                item { Text("SportsOddsAIPlus", style = MaterialTheme.typography.headlineMedium) }
                item { Text("Schedule notebook · source preview") }
                if (busy || origin.isNotEmpty() || token.isNotEmpty() || slate != null || notebook != null || error != null) {
                    item {
                        TextButton(onClick = { clearSession() }) { Text("Clear this session") }
                        Text("Clears this screen’s token and data. It does not revoke the server token.")
                    }
                }
                item {
                    OutlinedTextField(
                        value = origin, onValueChange = { changeOrigin(it) },
                        modifier = Modifier.fillMaxWidth(), enabled = !busy,
                        label = { Text("HTTPS server origin") }, singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
                        supportingText = { Text("Changing servers clears the token and loaded data.") },
                    )
                }
                item {
                    OutlinedTextField(
                        value = token, onValueChange = { changeToken(it) },
                        modifier = Modifier.fillMaxWidth(), enabled = !busy,
                        label = { Text("Mobile access token") }, singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
                        visualTransformation = PasswordVisualTransformation(),
                    )
                }
                item {
                    Text("Ask saved research", modifier = Modifier.semantics { heading() },
                        style = MaterialTheme.typography.titleLarge)
                    Text("Saved reports and schedules only. Chat dates use UTC. No live feed or model.")
                    OutlinedTextField(
                        value = chatQuestion,
                        onValueChange = {
                            if (it.length <= 500) {
                                chatQuestion = it
                                chatAnswer = null
                                chatError = null
                            }
                        },
                        modifier = Modifier.fillMaxWidth(),
                        enabled = !busy,
                        label = { Text("Question about saved evidence") },
                        placeholder = { Text("NBA games today") },
                        singleLine = true,
                        keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                        keyboardActions = KeyboardActions(onSearch = { askSavedResearch() }),
                    )
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(enabled = !busy && origin.isNotBlank() && token.isNotBlank()
                            && chatQuestion.isNotBlank(), onClick = { askSavedResearch() }) {
                            Text("Ask")
                        }
                        if (chatQuestion.isNotEmpty() || chatAnswer != null || chatError != null) {
                            TextButton(enabled = !busy, onClick = { clearChat() }) { Text("Clear question") }
                        }
                    }
                    Column(modifier = Modifier.semantics(mergeDescendants = true) {
                        liveRegion = LiveRegionMode.Polite
                    }) {
                        if (loadingChat) {
                            LinearProgressIndicator(Modifier.fillMaxWidth())
                            Text("Looking up saved evidence…")
                        }
                        chatError?.let { Text(it, color = MaterialTheme.colorScheme.error) }
                        chatAnswer?.let { reply ->
                            Text(when {
                                reply.refused -> "Request not answered"
                                reply.grounded -> "From saved evidence"
                                else -> "No saved evidence cited"
                            }, style = MaterialTheme.typography.labelLarge)
                            Text(reply.text)
                            reply.citation?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
                        }
                    }
                }
                item {
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        listOf(null, "NBA", "NFL", "MLB").forEach { sport ->
                            FilterChip(
                                selected = league == sport, enabled = !busy,
                                onClick = { league = sport; error = null; slate = null },
                                label = { Text(sport ?: "All") },
                            )
                        }
                    }
                }
                item {
                    Text("Schedule day", modifier = Modifier.semantics { heading() })
                    Row(
                        modifier = Modifier.horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        listOf(-1 to "Yesterday", 0 to "Today", 1 to "Tomorrow").forEach { (offset, label) ->
                            FilterChip(
                                selected = dayOffset == offset, enabled = !busy,
                                onClick = { dayOffset = offset; slate = null; notebook = null; error = null },
                                label = { Text(label) },
                            )
                        }
                    }
                }
                item {
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(enabled = !busy, onClick = {
                            val server = origin
                            val secret = token
                            val sport = league
                            val offset = dayOffset
                            busy = true; error = null; slate = null; notebook = null
                            val revision = ++listRevision
                            listJob = scope.launch {
                                try {
                                    val loaded = withContext(Dispatchers.IO) { ScheduleClient.fetch(server, secret, sport, offset) }
                                    if (listRevision == revision) slate = loaded
                                } catch (cancel: CancellationException) {
                                    throw cancel
                                } catch (_: MobileTokenRejected) {
                                    if (listRevision == revision) discardRejectedSession()
                                } catch (failure: ScheduleFailure) {
                                    if (listRevision == revision) error = failure.message
                                } catch (_: Exception) {
                                    if (listRevision == revision) {
                                        error = "Could not read the schedule. Check the server address and certificate."
                                    }
                                } finally {
                                    if (listRevision == revision) finishListLoad()
                                }
                            }
                        }) { Text("Load schedule") }
                        TextButton(enabled = !busy, onClick = {
                            val demo = ScheduleClient.demo()
                            notebook = null
                            slate = demo.copy(games = demo.games.filter { league == null || it.sport == league })
                            error = null
                        }) { Text("Offline demo") }
                    }
                }
                item {
                    OutlinedButton(enabled = !busy, onClick = {
                        val server = origin
                        val secret = token
                        busy = true; loadingNotebook = true; error = null; slate = null; notebook = null
                        val revision = ++listRevision
                        listJob = scope.launch {
                            try {
                                val loaded = withContext(Dispatchers.IO) { ScheduleClient.notebook(server, secret) }
                                if (listRevision == revision) {
                                    val activeKeys = loaded.map { it.markKey() }.toSet()
                                    reviewedVersions = reviewedVersions.filterKeys { it in activeKeys }
                                    notebook = loaded
                                }
                            } catch (cancel: CancellationException) {
                                throw cancel
                            } catch (_: MobileTokenRejected) {
                                if (listRevision == revision) discardRejectedSession()
                            } catch (failure: ScheduleFailure) {
                                if (listRevision == revision) error = failure.message
                            } catch (_: Exception) {
                                if (listRevision == revision) error = "Could not read a valid notebook index."
                            } finally {
                                if (listRevision == revision) finishListLoad()
                            }
                        }
                    }) { Text("Browse stored reports") }
                    // Keep the same announcement region across loading and its outcome.
                    Column(modifier = Modifier.semantics(mergeDescendants = true) {
                        liveRegion = LiveRegionMode.Polite
                    }) {
                        val listError = error
                        val loadedNotebook = notebook
                        val loadedSlate = slate
                        when {
                            busy && !loadingChat -> {
                                LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
                                Text(if (loadingNotebook) "Loading notebook…" else "Loading schedule…")
                            }
                            listError != null -> Text(listError, color = MaterialTheme.colorScheme.error)
                            loadedNotebook != null -> Text(if (loadedNotebook.isEmpty()) {
                                "No stored reports are registered."
                            } else "Stored reports loaded.")
                            loadedSlate?.demo == false -> Text(if (loadedSlate.games.isEmpty()) {
                                "No games in the available snapshot for this selection."
                            } else "Stored schedule loaded.")
                            else -> Unit
                        }
                    }
                }
                notebook?.let { rows ->
                    val inLeague = rows.filter { league == null || it.sport == league }
                    val scoped = if (showMarkedOnly) inLeague.filter { it.markKey() in reviewedVersions } else inLeague
                    val query = notebookQuery.trim()
                    val visible = if (query.isEmpty()) scoped else scoped.filter {
                        it.id.contains(query, ignoreCase = true)
                    }
                    item {
                        Text(
                            "Registered snapshots",
                            modifier = Modifier.semantics { heading() },
                            style = MaterialTheme.typography.titleLarge,
                        )
                        Text("This list is not live and does not verify any report.")
                        FilterChip(
                            selected = showMarkedOnly,
                            onClick = { showMarkedOnly = !showMarkedOnly },
                            label = { Text("Marked this session") },
                        )
                        if (rows.isNotEmpty()) {
                            OutlinedTextField(
                                value = notebookQuery,
                                onValueChange = { notebookQuery = it.take(128) },
                                modifier = Modifier.fillMaxWidth(),
                                label = { Text("Find a game ID") },
                                singleLine = true,
                            )
                            if (notebookQuery.isNotEmpty()) {
                                TextButton(onClick = { notebookQuery = "" }) { Text("Clear game ID filter") }
                            }
                        }
                        when {
                            rows.isNotEmpty() && inLeague.isEmpty() -> Text("No stored reports are registered for this league.")
                            inLeague.isNotEmpty() && scoped.isEmpty() -> Text("No reports in this league are marked this session.")
                            scoped.isNotEmpty() && visible.isEmpty() -> Text("No loaded reports match that game ID in this selection.")
                        }
                    }
                    items(visible, key = { it.id }) { row ->
                        OutlinedCard(onClick = { registered = row }, modifier = Modifier.fillMaxWidth()) {
                            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                                Text("${row.sport} · Game ${row.id}")
                                if (row.markKey() in reviewedVersions) Text("Version marked this session")
                                Text(row.cutoff.format(DateTimeFormatter.ofPattern("uuuu-MM-dd HH:mm XXX")))
                            }
                        }
                    }
                }
                slate?.let { data ->
                    val query = teamFilter.trim()
                    val visibleGames = if (data.demo || query.isEmpty()) data.games else data.games.filter { game ->
                        game.home.contains(query, ignoreCase = true) || game.away.contains(query, ignoreCase = true)
                    }
                    item {
                        Text(if (data.demo) "Synthetic demo • no real teams or statistics"
                            else "${data.day} · ${data.zone}\nStored schedule; freshness not verified.")
                        if (data.truncated) Text("More games exist. Select a league to narrow this list.")
                        if (data.demo && data.games.isEmpty()) {
                            Text("No synthetic games for this selection.")
                        }
                    }
                    if (!data.demo && data.games.isNotEmpty()) item {
                        OutlinedTextField(
                            value = teamFilter, onValueChange = { teamFilter = it.take(80) },
                            modifier = Modifier.fillMaxWidth(),
                            label = { Text("Filter loaded games by team") }, singleLine = true,
                        )
                        if (teamFilter.isNotEmpty()) {
                            TextButton(onClick = { teamFilter = "" }) { Text("Clear team filter") }
                        }
                        if (query.isNotEmpty()) {
                            Text(if (visibleGames.isEmpty()) "No matching team in the loaded games."
                                else "${visibleGames.size} matching games in the loaded list.")
                        }
                    }
                    items(visibleGames, key = { it.id }) { row ->
                        OutlinedCard(onClick = { selected = row }, modifier = Modifier.fillMaxWidth()) {
                            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                                Text(row.sport, style = MaterialTheme.typography.labelLarge)
                                Text("${row.away} at ${row.home}", style = MaterialTheme.typography.titleMedium)
                                row.startsAt?.let { tip ->
                                    val zone = data.zone?.let { ZoneId.of(it) } ?: ZoneId.of("UTC")
                                    Text(tip.atZoneSameInstant(zone).format(DateTimeFormatter.ofPattern("HH:mm z")))
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun StoredLines(loaded: GameLines) {
    val zone = ZoneId.systemDefault()
    val time = DateTimeFormatter.ofPattern("EEE h:mm a")
    Text("Stored lines", modifier = Modifier.semantics { heading() },
        style = MaterialTheme.typography.titleMedium)
    Text("Consensus lines saved before kickoff. Not a live quote; fresh means posted within 30 minutes.")
    loaded.lines.forEach { row ->
        Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text("${row.playerName} · ${row.metric.replace('_', ' ')} · ${row.line}",
                style = MaterialTheme.typography.bodyLarge)
            Text((if (row.fresh) "Fresh" else "Older than 30 minutes") +
                ", posted ${row.observedAt.atZoneSameInstant(zone).format(time)}",
                style = MaterialTheme.typography.bodySmall)
        }
    }
    if (loaded.truncated) Text("Only the first 500 lines are shown.")
}

@Composable
private fun ResearchDetails(report: StoredReport, gameId: String) {
    val status = when (report.status) {
        "qualified_at_cutoff" -> "Met the rule at cutoff"
        "not_qualified_at_cutoff" -> "Did not meet the rule at cutoff"
        else -> "Qualification withheld"
    }
    val formatter = DateTimeFormatter.ofPattern("uuuu-MM-dd HH:mm XXX")
    val provenance = report.provenance
    Column(verticalArrangement = Arrangement.spacedBy(7.dp)) {
        Text(
            "Stored pre-game research",
            modifier = Modifier.semantics { heading() },
            style = MaterialTheme.typography.titleLarge,
        )
        Text("Snapshot as of ${report.cutoff.format(formatter)}. Not live.")
        Text("${report.sport} · Player ID: ${report.player}")
        Text("Statistic: ${report.metric}")
        val role = when (report.scope) {
            "starts" -> "Pitching starts only"
            "relief" -> "Relief appearances only"
            else -> "All eligible appearances"
        }
        Text(role)
        val comparison = if (report.direction == "over") "Over" else "Under"
        Text(report.line?.let { "Stored research line: $comparison $it" }
            ?: "No usable stored line at this cutoff.")
        Text(status, style = MaterialTheme.typography.titleMedium)
        report.hits?.let { Text("$it of 15 historical hits. This is not a future probability.") }
        Text(when (report.coverageState) {
            CoverageState.COMPLETE -> "Stored stats cover all 15 eligible games."
            CoverageState.METRICS_MISSING -> "15 eligible games identified; some stored stats are missing."
            CoverageState.ELIGIBILITY_UNVERIFIED -> "The newest 15 eligible games could not be verified."
            CoverageState.INCOMPLETE_UNSPECIFIED -> "Coverage is incomplete; the server did not specify which check is missing."
        })
        report.guidedAnswers?.let { answers ->
            key(gameId, report) { SavedResearchQuestions(answers) }
        }
        report.evidenceFreshness?.let { EvidenceTiming(it) }
        var showReferences by remember(gameId, report) { mutableStateOf(false) }
        if (report.evidenceFetchIds.isNotEmpty()) {
            TextButton(onClick = { showReferences = !showReferences }) {
                Text(if (showReferences) "Hide line and statistic references"
                    else "Show line and statistic references (${report.evidenceFetchIds.size})")
            }
            if (showReferences) {
                Text(report.evidenceFetchIds.joinToString(", ") { "#$it" })
                Text("These identify evidence used in this stored report, not live sources.")
            }
        } else {
            Text("No line or statistic evidence references recorded.")
        }
        if (provenance.lineFreshnessAt != null && provenance.lineFetchId != null) {
            Text("Line time used in this report: ${provenance.lineFreshnessAt.format(formatter)}")
            Text("Line evidence reference #${provenance.lineFetchId}")
        }
        Text("Coverage checked: ${provenance.coverageVerifiedAt.format(formatter)}")
        if (provenance.coverageRevisionId != null && provenance.coverageKnownAt != null) {
            Text("Coverage archive #${provenance.coverageRevisionId} · known ${provenance.coverageKnownAt.format(formatter)}")
        }
        provenance.availability?.let {
            Text("Stored injury and availability check: ${it.checkedAt.format(formatter)} · evidence #${it.id}")
        }
        provenance.matchup?.let {
            Text("Stored matchup check: ${it.checkedAt.format(formatter)} · evidence #${it.id}")
        }
        provenance.newsReviewedAt?.let { reviewedAt ->
            Text("Stored news review: ${reviewedAt.format(formatter)}")
            provenance.newsKnownAt?.takeUnless { it.isEqual(reviewedAt) }?.let {
                Text("News review available to SportsOdds: ${it.format(formatter)}")
            }
            provenance.newsCheckFetchId?.let { Text("News evidence reference #$it") }
        } else {
            Text("No verified news review recorded at this cutoff.")
        }
        report.reasons.forEach { Text(it) }
    }
}

private enum class SavedResearchQuestion(val label: String, val keyword: String) {
    DECISION("What was the decision?", "decision"),
    COVERAGE("Was there enough history?", "coverage"),
    LINE("Which stored line was used?", "line"),
    TIMING("Which checks were missing or too old?", "timing");

    fun matches(input: String): Boolean = input.equals(keyword, ignoreCase = true) ||
        input.equals(label.removeSuffix("?"), ignoreCase = true)
}

@Composable
private fun SavedResearchQuestions(answers: GuidedAnswers) {
    var selected by remember { mutableStateOf<SavedResearchQuestion?>(null) }
    var typed by remember { mutableStateOf("") }
    var unsupported by remember { mutableStateOf(false) }
    val available = SavedResearchQuestion.entries.filter {
        it != SavedResearchQuestion.TIMING || answers.timing != null
    }
    val keywords = available.joinToString(", ") { it.keyword }

    fun ask() {
        val prompt = typed.trim().removeSuffix("?").trim()
        if (prompt.isEmpty()) return
        val question = available.firstOrNull { it.matches(prompt) }
        selected = question
        unsupported = question == null
        typed = ""
    }

    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(
            "Ask about this snapshot",
            modifier = Modifier.semantics { heading() },
            style = MaterialTheme.typography.titleMedium,
        )
        Text("Answers use only this saved report. No live lookup.")
        for (question in available) {
            FilterChip(
                selected = selected == question,
                onClick = {
                    selected = if (selected == question) null else question
                    unsupported = false
                },
                label = { Text(question.label) },
            )
        }
        OutlinedTextField(
            value = typed,
            onValueChange = { typed = it.take(120) },
            modifier = Modifier.fillMaxWidth(),
            singleLine = true,
            label = { Text("Type a saved question") },
            supportingText = { Text("Use a question above or type: $keywords.") },
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
            keyboardActions = KeyboardActions(onDone = { ask() }),
        )
        TextButton(onClick = { ask() }, enabled = typed.isNotBlank()) {
            Text("Ask saved report")
        }

        val answer = if (unsupported) {
            "This saved report answers only the questions above."
        } else when (selected) {
            SavedResearchQuestion.DECISION -> answers.decision
            SavedResearchQuestion.COVERAGE -> answers.coverage
            SavedResearchQuestion.LINE -> answers.line
            SavedResearchQuestion.TIMING -> answers.timing
            null -> null
        }
        Box(modifier = Modifier.semantics(mergeDescendants = true) {
            liveRegion = LiveRegionMode.Polite
        }) {
            answer?.let { Text(it) }
        }
    }
}

@Composable
private fun EvidenceTiming(checks: Map<EvidenceKind, HistoricalEvidence>) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(
            "Evidence timing at cutoff",
            modifier = Modifier.semantics { heading() },
            style = MaterialTheme.typography.titleMedium,
        )
        Text("Timing alone does not establish qualification or current availability.")
        for (kind in EvidenceKind.entries) {
            val label = when (checks[kind]) {
                HistoricalEvidence.WITHIN_WINDOW -> "Within the allowed window"
                HistoricalEvidence.OUTSIDE_WINDOW -> "Outside the allowed window"
                HistoricalEvidence.MISSING -> "No verified timestamp recorded"
                null -> "Timing unavailable"
            }
            Text("${kind.label}: $label")
        }
    }
}
