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

## Implementation status

| Area | Current evidence |
| --- | --- |
| Research engine | Python tests cover point-in-time NBA, NFL and MLB-starts reports using synthetic inputs, independent coverage manifests, and audited stat and news imports. The 15 eligible games / 13 hits rule and stale or incomplete evidence refusals are covered. These fixtures do not establish live coverage. |
| Stored research API | [Single-owner FastAPI preview](docs/MOBILE_READINESS.md) serves saved schedules and [registered reports](docs/MOBILE_RESEARCH_API.md). The index lists registrations, not qualifications; a report detail evaluates stored evidence at the declared cutoff. No public API, player-selection endpoint, or live verification. |
| Android | [Kotlin/Compose source preview](android/README.md) for the slate, synthetic demo and stored-report notebook. No Android compilation, APK, or device verification. |
| Providers | Approved saved inputs can be imported offline. [GDELT](docs/GDELT_NEWS.md) provides discovery leads only; a separate audited review is required for news evidence. Live credentials, independently verified participation coverage, and authorization for production feeds remain open. |

See [Android source and release readiness](docs/MOBILE_READINESS.md#remaining-gates) for what must be completed before the owner can authorize the first build. The chatbot, notebook sync, multi-user authorization and production integrations are not finished. The Python research core remains dependency-free; the FastAPI preview and optional dataframe validation use separate dependencies.

```sh
python -m unittest discover -s tests -v
# After installing requirements-mobile-api-test.txt:
python -m unittest discover -s api_tests -v
```

CI also runs the optional Pandera validation suite. These are Python checks, not an Android build.
