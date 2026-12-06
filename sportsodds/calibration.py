"""Descriptive calibration and drift breakdowns of backtest runs.

Reads the append-only evaluation records written by ``backtest.evaluate``.
Every figure is a count. Comparing ``window_hits / window_games`` (what the
15-game history showed) with ``outcome_hits / graded`` (what then happened)
is how calibration and drift are read; neither ratio is a calibrated
probability, and small samples (``graded < SMALL_SAMPLE``, a heuristic) are
flagged rather than hidden.

- ``by="tier"``: preferred / minimum (passed records) and failed (records that
  did not pass), so selection effects stay visible.
- ``by="month"``: passed records grouped by the UTC month of the cutoff.
- ``by="coverage"``: every record by ``verified`` / ``unverified`` /
  ``not_checked`` (reasons collapsed), passed or not.
- ``by="flag"``: records that passed the 15-game history rule (``tier`` set),
  per recorded trend flag, plus ``none``; a record with several flags is
  counted in each. Since owner decision #73 failing flags fail the record,
  so this compares flagged and unflagged history passes.
"""
from dataclasses import dataclass
from datetime import datetime

from .precision import BASE_WINDOW
from .store import Store

SMALL_SAMPLE = 30
RESULTS = ("hit", "miss", "push", "void", "pending", "no_line")
FLAGS = ("outlier_dependent", "thin_margin", "recent_misses")  # flags a passed record can carry


@dataclass(frozen=True)
class Bucket:
    key: str
    records: int
    results: dict[str, int]  # every result kind, zero-filled
    graded: int              # hit + miss
    outcome_hits: int
    window_hits: int         # summed 15-game hits over records that had a line
    window_games: int        # 15 per record that had a line
    small_sample: bool


def _bucket(key: str, rows: list[dict]) -> Bucket:
    results = {r: 0 for r in RESULTS}
    for row in rows:
        results[row["result"]] += 1
    lined = [row for row in rows if row["hits"] is not None]
    graded = results["hit"] + results["miss"]
    return Bucket(key, len(rows), results, graded, results["hit"],
                  sum(row["hits"] for row in lined), BASE_WINDOW * len(lined),
                  graded < SMALL_SAMPLE)


def breakdown(store: Store, run_id: str, by: str) -> tuple[Bucket, ...]:
    if not run_id:
        raise ValueError("run_id required")
    rows = store.evaluations(run_id)
    groups: dict[str, list[dict]] = {}
    if by == "tier":
        for key in ("preferred", "minimum", "failed"):
            groups[key] = []
        for row in rows:
            groups[row["tier"] if row["passed"] else "failed"].append(row)
    elif by == "month":
        for row in rows:
            if row["passed"]:
                month = datetime.fromisoformat(row["cutoff"]).strftime("%Y-%m")
                groups.setdefault(month, []).append(row)
        groups = dict(sorted(groups.items()))
    elif by == "flag":
        for key in (*FLAGS, "none"):
            groups[key] = []
        for row in rows:
            if row["tier"] is not None:
                flags = [f for f in row["trend_flags"].split(",") if f]
                for flag in flags or ["none"]:
                    groups.setdefault(flag, []).append(row)
    elif by == "coverage":
        for key in ("verified", "unverified", "not_checked"):
            groups[key] = []
        for row in rows:
            groups[row["coverage"].split(":")[0]].append(row)
    else:
        raise ValueError('by must be "tier", "month", "flag" or "coverage"')
    return tuple(_bucket(k, v) for k, v in groups.items())
