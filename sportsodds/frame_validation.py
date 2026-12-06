"""Optional strict dataframe validation for offline stat imports (issue #49).

Requires the pinned extra in ``requirements-validation.txt`` (pandas +
Pandera). Nothing else in the library imports this module, so the base
package stays standard-library only.

``validate_stat_frame`` checks a dataframe of player-game stats before it is
recorded with ``Store.record_fetch``. It never replaces the Store's own checks
and never converts values through floats.

- Schema drift (a missing or unexpected column) rejects the whole frame.
- Rows are quarantined, with reasons, rather than silently dropped or fixed:
  empty/oversized/control-character IDs, values that are not finite exact
  decimals, naive or unparseable timestamps, games played at or after the
  retrieval time, and duplicate or conflicting (player, game, metric) rows
  (every copy is quarantined; none is picked).
- An empty ``value`` means "recorded with no value" (e.g. did not play) and
  stays ``None``; it is never turned into zero.
"""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation

import pandas as pd
import pandera.pandas as pa

COLUMNS = ("player_id", "game_id", "metric", "value", "played_at")
MAX_ID = 128
MAX_VALUE_TEXT = 40


def _id_ok(v) -> bool:
    return (isinstance(v, str) and 0 < len(v) <= MAX_ID and v.strip() == v
            and not any(ord(c) < 32 for c in v))


def _decimal(v) -> Decimal | None:
    """Exact decimal from text; None for an empty value. Raises otherwise."""
    if v is None or (isinstance(v, str) and v == ""):
        return None
    if not isinstance(v, str) or len(v) > MAX_VALUE_TEXT:
        raise ValueError("value must be decimal text (<= 40 chars), not a float or number")
    try:
        d = Decimal(v)
    except InvalidOperation as e:
        raise ValueError("not a decimal") from e
    if not d.is_finite():
        raise ValueError("not finite")
    return d


def _value_ok(v) -> bool:
    try:
        _decimal(v)
        return True
    except ValueError:
        return False


def _aware(v) -> datetime | None:
    if not isinstance(v, str) or not 1 <= len(v) <= 64:
        return None
    try:
        t = datetime.fromisoformat(v)
    except ValueError:
        return None
    return t if t.utcoffset() is not None else None


def _schema(retrieved_at: datetime) -> pa.DataFrameSchema:
    ident = pa.Check(_id_ok, element_wise=True, error="invalid identifier")
    return pa.DataFrameSchema(
        {
            "player_id": pa.Column(object, ident, nullable=False),
            "game_id": pa.Column(object, ident, nullable=False),
            "metric": pa.Column(object, ident, nullable=False),
            "value": pa.Column(object, pa.Check(_value_ok, element_wise=True,
                                                error="value not exact finite decimal text"),
                               nullable=True),
            "played_at": pa.Column(object, [
                pa.Check(lambda v: _aware(v) is not None, element_wise=True,
                         error="played_at not a timezone-aware ISO timestamp"),
                pa.Check(lambda v: _aware(v) is None or _aware(v) < retrieved_at,
                         element_wise=True, error="played_at not before retrieval"),
            ], nullable=False),
        },
        strict=True,
        unique=["player_id", "game_id", "metric"],
        report_duplicates="all",
        coerce=False,
    )


@dataclass(frozen=True)
class FrameValidation:
    accepted: tuple[tuple[str, str, str, Decimal | None], ...]  # Store.record_fetch rows
    quarantined: tuple[tuple[int, tuple[str, ...]], ...]       # (row position, reasons)


def validate_stat_frame(frame: pd.DataFrame, retrieved_at: datetime) -> FrameValidation:
    if retrieved_at.utcoffset() is None:
        raise ValueError("timezone-aware retrieved_at required")
    if not isinstance(frame, pd.DataFrame):
        raise ValueError("a pandas DataFrame is required")
    if tuple(sorted(map(str, frame.columns))) != tuple(sorted(COLUMNS)):
        raise ValueError(f"schema drift: expected columns {COLUMNS}, got {tuple(frame.columns)}")
    df = frame.reset_index(drop=True).astype(object)
    df = df.where(pd.notna(df), None)  # pandas missing markers -> None, never NaN floats
    reasons: dict[int, set[str]] = {}
    try:
        _schema(retrieved_at).validate(df, lazy=True)
    except pa.errors.SchemaErrors as err:
        for _, case in err.failure_cases.iterrows():
            idx = case["index"]
            if idx is None or pd.isna(idx):
                raise ValueError(f"frame-level schema failure: {case['check']}") from None
            check = str(case["check"])
            reasons.setdefault(int(idx), set()).add(
                "duplicate or conflicting (player, game, metric)"
                if "unique" in check or "duplicate" in check.lower() else check)
    accepted = []
    for pos, row in enumerate(df.itertuples(index=False)):
        if pos not in reasons:
            accepted.append((row.player_id, row.game_id, row.metric, _decimal(row.value)))
    return FrameValidation(tuple(accepted),
                           tuple((i, tuple(sorted(r))) for i, r in sorted(reasons.items())))
