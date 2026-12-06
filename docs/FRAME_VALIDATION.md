# Optional dataframe validation (Pandera)

Owner decision (issue #49, 2026-12-06): add Pandera as an **optional**, pinned
validation extra. The research core stays standard-library only; nothing in
`sportsodds/` except `frame_validation.py` imports pandas or Pandera, and the
base `tests/` suite never imports it.

## Install

```
python -m pip install --require-hashes -r requirements-validation.txt
```

The file pins exact versions with SHA-256 hashes for CPython 3.12 on Linux
x86_64 (the CI platform). Other platforms need their own hash set; do not
loosen the pins to make an install work.

| Package | Version | Licence |
|---|---|---|
| pandera | 0.36.0 | MIT |
| pandas | 3.1.2 | BSD-3-Clause |
| numpy | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| pydantic / pydantic-core | 2.14.4 / 2.50.5 | MIT |
| typeguard, typing-inspect, typing-inspection, annotated-types, mypy-extensions | see file | MIT |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause |
| python-dateutil | 4.0.0 | BSD-3-Clause |
| tzdata | 2026.6 | Apache-2.0 |
| typing-extensions | 4.16.0 | PSF-2.0 |

All are free, permissive licences; no paid service is involved.

## Behaviour

`validate_stat_frame(frame, retrieved_at)` checks a frame with exactly the
columns `player_id, game_id, metric, value, played_at` before the rows are
passed to `Store.record_fetch`. It adds checks; it never replaces the Store's.

- **Schema drift** (missing or extra column), a non-DataFrame, a naive
  `retrieved_at` or any frame-level failure raises `ValueError`: the frame is
  rejected whole.
- **Row problems are quarantined with reasons**, never dropped silently or
  repaired:
  - `invalid identifier`: empty, over 128 characters, surrounding whitespace
    or control characters;
  - `value not exact finite decimal text`: values must be decimal *text* of at
    most 40 characters; floats, NaN and infinities are refused (no float
    conversion ever happens);
  - `played_at not a timezone-aware ISO timestamp`;
  - `played_at not before retrieval` (no look-ahead);
  - `duplicate or conflicting (player, game, metric)`: every copy is
    quarantined, none is picked.
- An empty or missing `value` means "recorded with no value" and stays `None`;
  it is never turned into zero.

Tests: `validation_tests/` (CI job `validation-tests`).
