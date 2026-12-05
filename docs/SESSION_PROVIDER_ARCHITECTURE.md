# Provider control and isolated execution sessions

Owner requirement: independently toggle each API, MCP server, or fleet connection; use paid and free provider profiles and deploy independent sessions through VictorBots or other authorized workers. SportsOddsAIPlus remains independently usable.

## Target system

One application/backend is the control plane; optional local, PC and cloud workers are execution environments. A deployment can host separate tenants and sessions. Each has explicit account/profile grants, separate conversation memory, job state, secrets namespace, result visibility and revocation. No global access by default. A single person or organization may operate multiple authorized provider profiles only within the provider's account, credit and promotional terms. Never create accounts, rotate keys, spoof identities or launch new environments to bypass quotas or free-tier restrictions.

Provider profiles: API, MCP, fleet; free, paid or local; owner/tenant, opaque vault reference, endpoint identity and verified canonical billing scope. Separate configuration, DNS/TLS reachability, authentication, operation entitlement, quota and live response status. Reachability is not entitlement. Enable/disable independently at owner and session level; revocation must block new dispatch and cancel/expire active grants. Paid profiles can be saved without enabling spend. Future paid execution requires explicit hard monetary budget, price verification, atomic reservation and no automatic overages. Default remains zero spend. Provider-reported entitlements must be verified, not self-attested by AI.

All credentials under server-side vault; workers get scoped short-lived capability tokens, never a shared key dump. TLS and origin/endpoint pinning, SSRF controls, MCP allow-listed tools with read-only scopes, bounded calls, untrusted results, per-tenant audit trails. Custom MCP endpoint registration and discovery require owner review; no arbitrary shell or unrestricted browser. Droidcommand-AI and VictorBots can request authorized research tasks and receive scoped results, not gain device execution authority or each other's credentials. VictorLinux/local inference remains optional.

Quota ledger keyed by provider and actual billing/account quota scope, not session or key. Shared account keys share usage across all cloud workers. Reserve atomically before dispatch, conservative failure accounting, explicit cooldown and no account failover on quota exhaustion. Independently authorized accounts are selected explicitly for jobs; no automatic quota-hopping. Use licensed cached data where permitted; cross-tenant sharing only with explicit authorization and license. Distributed workers use central ledger, queue leases, idempotency, cancellation, and bounded concurrency; no duplicate polling.

## Current PR scope

Adds pure session/profile policy and quota-key helper with six unit tests. No persisted profiles, identity verification, vault, MCP implementation, diagnostics, UI, worker deployment or network requests yet. Does not modify the current provider transport PR or its store. The gate is not wired to dispatch; do not expose sessions until enforcement and canonical quota identity are implemented. Local profiles use explicit scoped identity too. Paid execution is intentionally denied by this implementation; paid diagnostics must be designed to avoid charges.

Update (issue #7, Claude Code): profiles, sessions, grants and quota scopes keyed by canonical quota subject are now persisted in `sportsodds/store.py`, and `sportsodds/ingest.py` enforces `authorize()` as a mandatory gate before preflight, reservation and dispatch. Still not implemented: authentication, vault, worker queue/leases, MCP and fleet adapters, diagnostics UI.

## Handoff / next

Coordinate with the provider transport branch before adding the server-side profile persistence, quota-scope migration and mandatory dispatch gate. Add authenticated session lifecycle, worker queue and audit; then provider diagnostic UI and MCP/fleet adapters. Test isolation, simultaneous requests across workers, quota exhaustion, revoked grants and unauthorized tool calls before real deployment. Existing historical research and product constraints unchanged.
