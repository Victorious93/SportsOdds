<div align="center">

<img src="docs/assets/sportsodds-logo.jpg" alt="SportsOdds logo: glass ball with neon V and arrow" width="360" />

# SportsOdds

**AI sports research with attributed evidence. Source-first preview, by Victorious.**

No wagering. This project never places bets, moves money or touches sportsbook accounts.

<p>
  <img src="https://img.shields.io/badge/Status-Source--first%20preview-00E5FF?style=flat-square&labelColor=0B0F1A" alt="Status: Source-first preview" />
  <img src="https://img.shields.io/badge/Leagues-NBA%20/%20NFL%20/%20MLB-00E5FF?style=flat-square&labelColor=0B0F1A" alt="Leagues: NBA / NFL / MLB" />
  <a href="https://victorious-framework.pages.dev"><img src="https://img.shields.io/badge/Fleet-Victorious_Framework-FF2BD6?style=flat-square&labelColor=0B0F1A" alt="Victorious Framework fleet" /></a>
</p>

</div>

## What it is

SportsOdds (working project name **SportsOddsAIPlus**) is an Android-first research app and Python backend for sports statistics. It is built to answer questions from **saved, attributed evidence**, not from guesses. It covers NBA, NFL and MLB. It has **no wager placement, deposits, withdrawals or sportsbook account automation**.

[Certain] Trademark clearance for the working name is still pending. Do not treat it as cleared for public release.

## Status (what exists today)

| Area | Current evidence |
| --- | --- |
| Research engine | Python tests cover point-in-time NBA, NFL and MLB-starts reports using synthetic inputs, independent coverage manifests, and audited stat and news imports. The 15 eligible games / 13 hits rule and stale or incomplete evidence refusals are covered. These fixtures do not prove live coverage. |
| Stored research API | A single-owner FastAPI preview serves saved schedules and [registered reports](docs/MOBILE_RESEARCH_API.md) ([readiness](docs/MOBILE_READINESS.md)). The index lists registrations, not qualifications; a report detail evaluates stored evidence at the declared cutoff. No public API, no player-selection endpoint, no live verification. |
| Research chat | An opt-in, owner-only chat over **stored evidence only** ([docs/RESEARCH_CHAT.md](docs/RESEARCH_CHAT.md)). A fixed read-only tool set reads saved schedules and reports, fixed formatters write the displayed claims (not the model), and every answer carries citations. A request about wagering is refused. The Android saved-chat screen is connected in source. Optional local tracing of each question, responder turn and stored-evidence tool call stays off unless `SPORTSODDS_TRACING=1` is set ([docs/TRACING.md](docs/TRACING.md)). |
| Research store | SQLite store with append-only rules. A PostgreSQL schema is the first step of the port ([docs/POSTGRES.md](docs/POSTGRES.md)); the store itself still runs on SQLite. |
| Android | A [Kotlin/Compose source preview](android/README.md) for the slate, a synthetic demo, stored reports and saved chat. **Not compiled, no APK, not tried on a device.** |
| Providers | Approved saved inputs can be imported offline. GDELT gives discovery leads only. Live credentials, verified participation coverage and production feed rights are still open. |

[Certain] There are no releases and no downloads. Not finished: live provider feeds, notebook sync, multi-user authorization, and the first Android build (see the [remaining gates](docs/MOBILE_READINESS.md#remaining-gates)).

## Design goals

These are goals from the [product blueprint](docs/PRODUCT_BLUEPRINT.md), not shipped features:

- A chatbot-first daily briefing: schedules, networks, player and team statistics, injuries, rest, weather and attributed news.
- Historical research over up to 15 recent current-season games for NBA, NFL and MLB, with full-season numbers kept separate.
- A **Precision Engine** for 2- or 3-item research comparisons: at least 13 of 15 historical hits, no cherry-picked windows, no incomplete samples or stale lines. Historical frequency is not a calibrated probability.
- Watchlists, change alerts, deterministic calculations, chronological backtests and immutable evaluation records.
- A free-first provider budget with no automatic upgrades or paid overages, and no credentials in git or in client binaries.
- An AI Control Center with named provider profiles (cloud gateways, Ollama, llama.cpp, or VictorLinux-hosted inference).

## How it is built

Kotlin and Jetpack Compose Android client; Python and FastAPI backend; SQLite today with PostgreSQL planned; deterministic sport-specific analytics in `sportsodds/`; a tool-limited chatbot gateway. Code map: [ARCHITECTURE.md](ARCHITECTURE.md). Agent rules: [AGENTS.md](AGENTS.md).

## Run the checks

```sh
python -m unittest discover -s tests -v
# After python -m pip install --require-hashes -r requirements-mobile-api-test.txt:
python -m unittest discover -s api_tests -v
```

[Certain] CI (`ci.yml`, Python 3.12) runs the research core tests, the mobile API tests, the dataframe validation tests, and the PostgreSQL schema checks (`pg_tests`). These are Python checks, **not an Android build**. The research core itself needs no extra packages.

## Optional fleet connectivity

All connections are off by default and need explicit pairing and scoped permissions. SportsOdds stays independent and runs without any of them.

- [droidcommand-AI](https://github.com/Victorious93/droidcommand-AI): optional research and briefing connector.
- [VictorBots](https://github.com/Victorious93/VictorBots): optional research bots with read-only evidence retrieval. No claim that this integration exists yet.
- [VictorLinux](https://github.com/Victorious93/VictorLinux): optional local inference and backend hosting.

## Data sources

Target providers include BALLDONTLIE, The Odds API, SportsDataIO, Sportradar and official league sources. Free access, history and redistribution rights are **not guaranteed**.

## License

[Certain] No license file is in this repo. All rights reserved by the owner for now.

## Part of the Victorious fleet

Built by Victorious (Team Victorious). See the [fleet roster](https://github.com/Victorious93/victorious-fleet), live status in [fleet-manifest](https://github.com/Victorious93/fleet-manifest), and the [Victorious Framework site](https://victorious-framework.pages.dev).

## Security checks

`.github/workflows/security-scan.yml` scans for committed secrets (gitleaks, full git history) and known-vulnerable dependencies (osv-scanner, plus direct Gradle dependencies) on every pull request, on pushes to `main` and weekly. It is report-only: findings show as warnings and in the run summary, with secret values redacted, and never block a merge.
