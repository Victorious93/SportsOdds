# SportsOddsAIPlus

AI sports intelligence and player-statistics research, by Victorious. Independent Android-first application with a future web client. NBA, NFL and MLB. No wager placement, deposits, withdrawals or sportsbook account automation.

## Branding

Working project name: SportsOddsAIPlus. Proposed display name: SportsOdds AI Plus. Developer: Victorious. Trademark clearance remains pending; do not treat this working name as cleared for public release. Existing SportsOdds commercial usage requires review.

## Product requirements

- Chatbot-first daily briefing: schedules, broadcast networks, individual player and team statistics, injuries, lineup changes, rest, workload, weather and attributed news.
- Provider-neutral ingestion of authorized statistics and projection feeds, including PrizePicks and Dabble where access permits.
- Historical research: NBA, NFL and MLB up to 15 recent current-season games (owner decision 2026-12-05; MLB previously 35). Full-season aggregates separate. Distinguish team matchups from individual opponents and pitcher starts from relief appearances.
- Precision Engine: 2- or 3-item research comparisons, prioritize 2; minimum 13/15 historical hits, prefer 14/15, identical for NBA, NFL and MLB. No cherry-picked windows, incomplete samples, stale lines or forced combinations. Require injury, availability, matchup, news and correlation checks. Historical frequency is not a calibrated probability.
- Watchlists, material-change alerts, deterministic calculations, chronological backtesting and immutable evaluation records.
- Free-first provider budget; no automatic upgrades or paid overages; no credentials in git or client binaries.

## Architecture

Kotlin/Jetpack Compose Android client; Python/FastAPI backend; PostgreSQL; optional Valkey and background workers; provider adapters; deterministic sport-specific analytics; tool-enabled chatbot with attributed evidence.

## External data provider targets

BALLDONTLIE, The Odds API, OpticOdds, SportsDataIO, Sportradar, PreciseAPI, RotoWire, BALLDONTLIE Lab, Brave Search, OpenWeather, Open-Meteo, Firebase, official league sources and candidate open datasets. Free access, historical coverage and redistribution rights are not guaranteed.

## AI Control Center and optional fleet connectivity

Support named AI provider profiles for OpenAI, Anthropic, Google Gemini, configurable OpenAI-compatible gateways, Ollama, llama.cpp and VictorLinux-hosted inference. Additional providers such as xAI, Mistral and OpenRouter may be implemented through documented adapters. Discover models where supported; manual model ID otherwise. Capability detection, streaming, cancellation, bounded tool calls, explicit usage limits, diagnostics and opt-in fallback. Cloud off by default; free-first fail closed when quota/cost cannot be verified. Never pass provider keys between apps. Keep server-side secrets encrypted and Android pairing credentials in Keystore.

- [droidcommand-AI](https://github.com/Victorious93/droidcommand-AI): optional research/status and briefing connector. SportsOddsAIPlus remains an independent EXTERNAL_NODE; no mandatory companion dependency, root, shell or unrestricted device execution. Follow the existing [companion protocol](https://github.com/Victorious93/droidcommand-AI/blob/main/COMPANION_PROTOCOL.md) external-node rules; implement versioned paired Messenger transport only after agreement on actual contract and both-side tests.
- [VictorBots](https://github.com/Victorious93/VictorBots): optional specialized sports research bots and read-only evidence retrieval through an allow-listed PC runner/MCP bridge. VictorBots owns its bot profiles and conversations; SportsOddsAIPlus owns statistical evidence and calculation. No implicit sharing of memories or API secrets. No claim that SportsOddsAIPlus-specific integration already exists.
- [VictorLinux](https://github.com/Victorious93/VictorLinux): optional local inference and backend hosting; not a prerequisite.

All fleet integrations default off, require explicit pairing, scoped permissions and revocation. Verify caller package and signing certificate for local IPC, authenticated TLS for remote transport; use timeouts, request IDs, bounded payloads, redacted audit logs and capability negotiation. Treat external data and bot text as untrusted. No wagering operations exposed.

## Original design and contribution workflow

See [product blueprint](docs/PRODUCT_BLUEPRINT.md) for the original evidence-first research notebook, expanded features, scope and roadmap. Every change must use a feature branch and PR; merge only when all required CI checks succeed on the latest head.

## Implementation status and sequence

Implemented (library only, Python 3.12, stdlib): descriptive history windows (`sportsodds/history.py`), pure free-first budget policy (`policy.py`), Precision Engine qualification and 2/3-item comparison rules (`precision.py`), and a normalized SQLite store with append-only source provenance, point-in-time reads and atomic fail-closed quota reservation (`store.py`). Provider catalog and preflight (`providers.py`), a bounded HTTPS transport (`transport.py`) and a dispatch pipeline (`ingest.py`) that runs preflight, atomic reservation, transport, a caller-supplied parser and provenance recording, with an append-only dispatch audit log. Every dispatch is made for a stored session and profile: the session/profile access policy (`session_policy.py`) must pass first, and quota is reserved on the profile's canonical billing scope (provider + quota subject), shared across sessions with no failover. Line snapshots are stored with provenance, and `backtest.py` replays the 15-game rule at a past cutoff (no look-ahead) and grades it as hit/miss/push/void/pending in append-only evaluation records; injury, availability, matchup and news checks are replayed from stored evidence when present (`context.py`) and results are counts, not probabilities. `research.py` adds descriptive margins, variance, line sensitivity and full-season aggregates, and `trends.py` adds anomaly/false-trend flags (outlier-dependent, thin-margin, recent misses) that fail qualification, as does a `questionable` status (owner decision #73); `calibration.py` breaks backtest runs down by tier, month and recorded trend flag (counts only); `report.py` composes a point-in-time pre-game report per candidate with provenance; `backtest.run_universe()` evaluates every line known at its cutoff in both directions, so runs are not hand-picked; `comparison.py` forms 2/3-item comparisons from those reports with stored dependence evidence (same team, opponent, date) for the required correlation review, and `strict_compare`/strict backtests use coverage-verified windows from `covered_research.py` ([details](docs/RESEARCH_ANALYTICS.md)). Optional Pandera validation of imported stat dataframes (`frame_validation.py`, pinned extra `requirements-validation.txt`; [details](docs/FRAME_VALIDATION.md)) quarantines bad rows with reasons. An admission-gated nflverse NFL schedule parser (`nflverse_schedule.py`, [details](docs/NFLVERSE_SCHEDULE.md)) parses approved snapshots and stores their games under source-scoped IDs (owner decision #82). Approved nflverse weekly player stats import through the same admission gate, checking each row's team against the stored game (`nflverse_stats.py`, [details](docs/NFLVERSE_STATS.md)). Tenant-scoped watchlists and deterministic material-change detection live in `alerts.py` ([details](docs/ALERTS.md)); alert delivery is not built. Injury/availability reports are stored with provenance and feed qualification, backtests and alerts (`availability.py`). No provider-specific parser or endpoint exists yet. Run `python -m unittest discover -s tests -v`. No working application, live provider, HTTP service or PostgreSQL port yet. Existing API bootstrap archive is separate and not yet imported. Next: import bootstrap; provider-specific parsers after documentation and terms review; PostgreSQL migration; statistical research engines; AI gateway; independent Android UI; fleet integration contracts and tests; live credential verification; security and data licensing review; build APK. No subscriptions or accounts created.
