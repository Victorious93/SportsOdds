package com.victorious.sportsodds

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.enableEdgeToEdge
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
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

@Composable
private fun ScheduleScreen() {
    var origin by remember { mutableStateOf("") }
    var token by remember { mutableStateOf("") } // Session only; never saved or logged.
    var league by remember { mutableStateOf<String?>(null) }
    var slate by remember { mutableStateOf<Slate?>(null) }
    var selected by remember { mutableStateOf<ScheduleGame?>(null) }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()

    BackHandler(enabled = selected != null) { selected = null }

    Surface(modifier = Modifier.fillMaxSize()) {
        val game = selected
        if (game != null) {
            LazyColumn(
                modifier = Modifier.fillMaxSize().safeDrawingPadding(),
                contentPadding = PaddingValues(20.dp),
                verticalArrangement = Arrangement.spacedBy(14.dp),
            ) {
                item { TextButton(onClick = { selected = null }) { Text("Back to schedule") } }
                item { Text(game.sport, style = MaterialTheme.typography.labelLarge) }
                item { Text("${game.away} at ${game.home}", style = MaterialTheme.typography.headlineMedium) }
                item {
                    Text(if (slate?.demo == true) "Example game only. This is not a live matchup."
                        else "Stored game. Schedule freshness has not been verified.")
                }
                item {
                    Text("Evidence unavailable", style = MaterialTheme.typography.titleMedium)
                    Text("The schedule endpoint does not return player research, injuries, or historical reports yet.")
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
                item {
                    OutlinedTextField(
                        value = origin, onValueChange = { origin = it.take(512) },
                        modifier = Modifier.fillMaxWidth(), enabled = !busy,
                        label = { Text("HTTPS server origin") }, singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
                    )
                }
                item {
                    OutlinedTextField(
                        value = token, onValueChange = { token = it.take(128) },
                        modifier = Modifier.fillMaxWidth(), enabled = !busy,
                        label = { Text("Mobile access token") }, singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
                        visualTransformation = PasswordVisualTransformation(),
                    )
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
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(enabled = !busy, onClick = {
                            val server = origin
                            val secret = token
                            val sport = league
                            busy = true; error = null; slate = null
                            scope.launch {
                                try {
                                    slate = withContext(Dispatchers.IO) { ScheduleClient.fetch(server, secret, sport) }
                                } catch (cancel: CancellationException) {
                                    throw cancel
                                } catch (failure: ScheduleFailure) {
                                    error = failure.message
                                } catch (_: Exception) {
                                    error = "Could not read the schedule. Check the server address and certificate."
                                } finally {
                                    busy = false
                                }
                            }
                        }) { Text("Load today") }
                        TextButton(enabled = !busy, onClick = {
                            val demo = ScheduleClient.demo()
                            slate = demo.copy(games = demo.games.filter { league == null || it.sport == league })
                            error = null
                        }) { Text("Offline demo") }
                    }
                }
                if (busy) item { LinearProgressIndicator(modifier = Modifier.fillMaxWidth()); Text("Loading schedule…") }
                error?.let { message ->
                    item { Text(message, color = MaterialTheme.colorScheme.error) }
                }
                slate?.let { data ->
                    item {
                        Text(if (data.demo) "Synthetic demo • no real teams or statistics"
                            else "${data.day} · ${data.zone}\nStored schedule; freshness not verified.")
                        if (data.truncated) Text("More games exist. Select a league to narrow this list.")
                        if (data.games.isEmpty()) Text("No games in the available snapshot for this selection.")
                    }
                    items(data.games, key = { it.id }) { row ->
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
