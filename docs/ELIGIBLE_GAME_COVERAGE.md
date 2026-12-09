# Eligible-game coverage contract — P02 / issue #50

Internal evidence boundary for stored strict research. The trusted producer must independently establish a complete current-season game universe for one player and scope, with explicit event eligibility or exclusion/unknown, source references, reasons and point-in-time knowledge. Scope separates MLB starts and relief appearances. The contract validates identity, season, timestamps, finite decimal metrics, uniqueness and completeness flags. It sorts newest first with stable ID tie-breaking; missing recent values remain placeholders rather than being replaced by older observations. Unknown events that could enter the newest 15 block coverage. Explicit zero remains valid. Distinct MLB doubleheader game IDs stay distinct. Excluded games and unknowns remain visible. A qualification-ready summary is refused if the eligible window has incomplete coverage.

This is not a provider-backed discovery implementation. A trusted upstream producer must verify the truth of the universe attestation, provenance, completion, actual participation, role, and metric/settlement rules; a caller cannot self-attest from a list of stats. The source references here are opaque internal evidence identifiers, not externally verified URLs or fetch IDs. The contract is not an authorization boundary. Strict stored research and strict replay can use an approved manifest archive; the contract is not connected to live dispatch. Same-opponent history remains a separate descriptive view. No new external dependencies, network calls, live data, or paid entitlements. No changes to Claude-owned modules.

Next: independently verify actual schedule and participation evidence before live use. Preserve existing 15-game, 13-hit and freshness rules; never imply a probability from historical frequency. P01 source/dependency review remains a separate prerequisite to activating additional providers.

## Offline NBA and MLB stat batch planning

`plan_bdl_batch` reads the exact independently published archive revision
known by the requested cutoff and returns its revision ID and the newest 15
eligible, canonical BALLDONTLIE game IDs. It works before any metric exists
in the database, but that does **not** make the metric window complete or the
candidate qualify. MLB starts and relief use distinct archived scopes; a
doubleheader's two canonical game IDs remain separate. An uncertain recent
event, a short window, absent archive evidence, or a selected game without an
exact BALLDONTLIE ID refuses the batch. The helper does not synthesize a
coverage list from stats rows, resolve names, build provider requests,
reserve quota, or authorize a paid endpoint. It has no live configuration.
