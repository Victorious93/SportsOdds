# SportsOddsAIPlus Android source preview

This module is source-only. It was not compiled, installed, or added to CI. Do not run an Android build until the owner releases the hold and the full readiness list in [MOBILE_READINESS.md](../docs/MOBILE_READINESS.md) is satisfied.

The intended toolchain is JDK 17 / Gradle 8.11.1 / AGP 8.9.2 / Kotlin-Compose plugin 2.1.21 / Android SDK 35. No Gradle wrapper or distribution bootstrap is committed yet. [AGP compatibility](https://developer.android.com/build/releases/agp-8-9-0-release-notes) and [Compose compiler setup](https://developer.android.com/develop/ui/compose/setup-compose-dependencies-and-compiler) are the toolchain references. Dependency resolution and Android runtime behavior are unverified on this branch.

The schedule notebook consumes the optional owner-only FastAPI read surface documented in the readiness file. It requires an HTTPS origin and a separately configured mobile token; nothing is shipped with an embedded key, and the entered token is held only for the active screen session. The stored slate is always marked as unverified for freshness. Offline examples are synthetic and intentionally contain no real statistics. Live providers, game research evidence, chat/assistant experience, device persistence, branding and accessibility verification remain separate work.
