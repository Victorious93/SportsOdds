# Point-in-time coverage archive

Issue #71 is split between the archive here and Claude's existing replay consumer from #72. No changes to the comparison or qualification policy.

## Publisher contract

Use a private SQLite `ManifestArchive(path)` for one canonical player namespace. A trusted operator or publisher calls `record_trusted(manifest, known_at=..., source_ref=...)` **only** with independently verified participant/schedule evidence and an auditable source reference. The library validates the existing eligibility schema and chronology; it cannot verify upstream licensing, who produced the coverage, or whether the publisher's attestation/timestamps are true. There is no HTTP write route, provider dispatch, or generation from stored stat rows. Keep the DB and publisher credentials outside the app and do not put secrets in references.

Revisions are immutable. A different correction for a player/season/role/cutoff must arrive with a strictly later `known_at`. Exact retries are idempotent. SHA-256 covers each canonical stored manifest plus its knowledge time and provenance reference for integrity checks, not signatures. The reader also checks that the selected revision’s knowledge time uses the archive’s fixed UTC microsecond format and is not after the requested audit cutoff. An invalid selected revision is unavailable; it cannot fall back to the older one. Keep the archive file under owner control; direct privileged file changes are outside this trust boundary.

## Claude replay integration

```python
from sportsodds.manifest_store import ManifestArchive

with ManifestArchive("/private/coverage.sqlite", read_only=True) as archive:
    with archive.replay_snapshot() as manifest_at:
        run_universe(store, run_id, sport, metric, start, end, lead,
                     evaluated_at, manifest_at=manifest_at)
```

The callback matches `manifest_at(player_id, season, cutoff)` used by Claude's existing strict replay. It only returns the latest stored revision for that **exact** cutoff, known at or before it. Missing coverage returns `None`; no prior snapshot or younger correction is substituted. Audit reads with `read_revision(..., known_by=...)` can inspect later corrections without affecting historical replay. A corrupted selected revision fails closed, not by falling back to an older revision. Use `replay_snapshot(scope=...)` with one appropriate MLB role scope for a run; it pins a consistent archive read transaction. Use a separate archive file from the research Store; organize the replay and publisher jobs to avoid SQLite locking while a long replay holds its read snapshot.

No real provider was called or NFL data imported. Next steps: independently authorized manifest production (including verified canonical identity and data rights), and a decision about job routing with mixed MLB roles. The Android draft remains untouched and uncompiled.
