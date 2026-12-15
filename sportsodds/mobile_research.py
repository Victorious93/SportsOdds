"""Read-only research from an independently verified, operator-owned catalog."""
from contextlib import contextmanager
from datetime import datetime
from decimal import DecimalException
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from .covered_research import covered_research
from .eligibility import CoverageManifest, Eligibility, Event, Scope
from .evidence_time import parse_evidence_time as _time
from .history import Sport
from .manifest_store import ManifestArchive, ManifestIntegrityError, ManifestRevision
from .precision import (BASE_WINDOW, MAX_CHECK_AGE, MAX_LINE_AGE, REQUIRED_CHECKS,
                        Direction, evidence_age_status)
from .store import Store, _ts

GAME_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
MAX_BYTES = 2_000_000
_SELECTOR_FIELDS = {"cutoff", "sport", "scope", "season", "player_id", "metric", "direction"}


class ResearchUnavailable(RuntimeError):
    """The stored report cannot be evaluated."""


class ResearchNotFound(LookupError):
    """This game has no operator-registered report."""


class ReadSnapshot(Store):
    """Reuse store reads without initialization or write transactions."""

    def __init__(self, path: str | Path):
        uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
        self.db = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=2)
        try:
            self._line_observation_time = any(
                col[1] == "observed_at" for col in self.db.execute("PRAGMA table_info(line_snapshots)"))
            news_columns = {col[1] for col in self.db.execute("PRAGMA table_info(news_checks)")}
            self._empty_news_review = "empty_review_note" in news_columns
            self._news_review_time = "reviewed_at" in news_columns
        except sqlite3.Error:
            self.db.close()
            raise


    def game(self, game_id: str) -> tuple[Sport, str, datetime] | None:
        """Require the store's exact UTC encoding for report and manifest games."""
        row = self.db.execute(
            "SELECT sport, season, scheduled_at FROM games WHERE game_id = ?", (game_id,)
        ).fetchone()
        if row is None:
            return None
        sport, season, recorded = row
        scheduled_at = _time(recorded)
        if recorded != _ts(scheduled_at):
            raise ValueError("invalid stored research game timestamp")
        return Sport(sport), season, scheduled_at

    @contextmanager
    def _tx(self):
        if self.db.in_transaction:
            yield  # Inner reads share the caller's pinned read-only snapshot.
            return
        self.db.execute("BEGIN")
        try:
            yield
        finally:
            self.db.rollback()


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _text(data, key, limit=128):
    value = data[key]
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or any(ord(c) < 32 for c in value)):
        raise ValueError("invalid text field")
    return value


def _reports(catalog: Path, expected_version: int):
    # Check the opened object, not a path that could be replaced between
    # checking and reading. A mistaken FIFO path must never wait for a writer.
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(catalog, flags), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("catalog must be a regular file")
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("catalog too large")
    data = json.loads(raw, object_pairs_hook=_unique)
    if (not isinstance(data, dict) or set(data) != {"version", "reports"}
            or type(data["version"]) is not int or data["version"] != expected_version):
        raise ValueError("invalid catalog")
    reports = data["reports"]
    if not isinstance(reports, dict) or len(reports) > 128:
        raise ValueError("invalid report set")
    return reports


def _entry(catalog: Path, game_id: str, expected_version: int):
    reports = _reports(catalog, expected_version)
    if game_id not in reports:
        raise ResearchNotFound
    return reports[game_id]


def list_registered_research(catalog: Path | None, now: datetime, *,
                             archive_path: Path | None = None) -> dict:
    """List only selector metadata, without evaluating or opening a report."""
    if catalog is None or archive_path is None or now.utcoffset() is None:
        raise ResearchUnavailable("Stored research index unavailable")
    try:
        entries = []
        for game_id, raw in _reports(catalog, 2).items():
            if (not GAME_ID.fullmatch(game_id) or type(raw) is not dict
                    or set(raw) != _SELECTOR_FIELDS):
                raise ValueError("invalid archive selector")
            cutoff = _time(raw["cutoff"])
            sport, scope = Sport(raw["sport"]), Scope(raw["scope"])
            _text(raw, "player_id")
            _text(raw, "season")
            _text(raw, "metric")
            Direction(raw["direction"])
            if scope is not Scope.ALL and sport is not Sport.MLB:
                raise ValueError("invalid archive selector scope")
            if cutoff <= now:
                entries.append((cutoff, game_id, sport))
        entries.sort(key=lambda entry: entry[1])
        entries.sort(key=lambda entry: entry[0], reverse=True)
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        raise ResearchUnavailable("Stored research index unavailable") from None
    return {
        "mode": "registered_stored_snapshots",
        "live_verified": False,
        "reports": [{"game_id": game, "sport": sport.value, "cutoff": at.isoformat()}
                    for at, game, sport in entries],
    }


def _catalog_manifest(raw, player, sport, season, scope, as_of):
    if (not isinstance(raw["events"], list) or len(raw["events"]) > 512
            or type(raw["universe_complete"]) is not bool):
        raise ValueError("invalid report inputs")
    events = tuple(
        Event(_text(e, "game_id"), sport, season, _time(e["scheduled_at"]),
              Eligibility(e["status"]), _text(e, "reason", 1024),
              _text(e, "source_ref", 1024), _time(e["known_at"]))
        for e in raw["events"]
    )
    return CoverageManifest(player, sport, season, scope, as_of, events,
                            _text(raw, "universe_source", 1024),
                            _time(raw["verified_at"]), raw["universe_complete"])


def read_research(db: str | Path, catalog: Path | None, game_id: str, now: datetime, *,
                  archive_path: Path | None = None) -> dict:
    """Evaluate one registered pre-game snapshot, with no current or live claim.

    When an archive is configured, the server catalog is selector-only. It
    cannot provide fallback evidence or change what was known by the cutoff.
    """
    if catalog is None or now.utcoffset() is None:
        raise ResearchUnavailable("Stored research unavailable")
    revision: ManifestRevision | None = None
    try:
        raw = _entry(catalog, game_id, 2 if archive_path is not None else 1)
        if archive_path is not None and (type(raw) is not dict or set(raw) != _SELECTOR_FIELDS):
            raise ValueError("invalid archive selector")
        as_of = _time(raw["cutoff"])
        if as_of > now:
            raise ValueError("future report")
        sport, scope = Sport(raw["sport"]), Scope(raw["scope"])
        season, player = _text(raw, "season"), _text(raw, "player_id")
        metric, direction = _text(raw, "metric"), Direction(raw["direction"])
        if archive_path is not None:
            with ManifestArchive(archive_path, read_only=True) as archive:
                revision = archive.read_revision(player, season, as_of, known_by=as_of, scope=scope)
            if revision is None or revision.manifest.sport is not sport:
                raise ResearchUnavailable("Stored research unavailable")
            manifest = revision.manifest
        else:
            manifest = _catalog_manifest(raw, player, sport, season, scope, as_of)
        snapshot = ReadSnapshot(db)
        try:
            result = covered_research(snapshot, player, game_id, metric, direction,
                                      as_of, manifest, scope=scope)
        finally:
            snapshot.close()
    except (OSError, sqlite3.Error, KeyError, ValueError, TypeError, AttributeError,
            OverflowError, RecursionError, DecimalException, ManifestIntegrityError):
        raise ResearchUnavailable("Stored research unavailable") from None
    freshness = {
        "line": evidence_age_status(result.line_evidence[0] if result.line_evidence else None,
                                    result.as_of, MAX_LINE_AGE),
        **{name: evidence_age_status(result.context.checks_verified_at.get(name),
                                     result.as_of, MAX_CHECK_AGE) for name in REQUIRED_CHECKS},
    }
    q = result.qualification
    hits = None if q is None else q.hits.get(BASE_WINDOW)
    if q is not None and not q.qualified and freshness["line"] == "outside_window":
        status = "not_qualified_at_cutoff"
        summary = ("Did not meet the research rule at the stored cutoff: the line was outside "
                   "the freshness window. No verified hit count is available.")
    elif q is None:
        status = "withheld"
        summary = "Qualification was withheld at the stored cutoff. No verified hit count is available."
    else:
        status = "qualified_at_cutoff" if q.qualified else "not_qualified_at_cutoff"
        summary = ("Met" if q.qualified else "Did not meet") + " the research rule at the stored cutoff"
        summary += (f": {hits} hits in {BASE_WINDOW} eligible games." if hits is not None
                    else ". No verified hit count is available.")
    summary += " This is not a live result or a forecast."
    if result.coverage.complete:
        coverage_answer = f"The stored metric covers the newest {BASE_WINDOW} eligible games at this cutoff."
    elif result.coverage.eligibility_complete:
        coverage_answer = (f"The newest {BASE_WINDOW} eligible games were established at this cutoff, "
                           "but the sample is incomplete because stored metric values are missing.")
    else:
        coverage_answer = (f"The sample is incomplete: the newest {BASE_WINDOW} eligible games "
                           "could not be established at this cutoff.")
    line_answer = "No usable stored line was found at this cutoff."
    if result.line_evidence is not None:
        line_at, fetch_id = result.line_evidence
        if result.line is None:
            line_answer = (
                f"The stored line is outside the freshness window at this cutoff (evidence #{fetch_id}). "
                f"Timestamp used for freshness: {line_at.isoformat()}. No usable line is shown."
            )
        else:
            line_answer = (
                f"Stored line: {result.direction.value} {result.line}, evidence #{fetch_id}. "
                f"Timestamp used for freshness: {line_at.isoformat()}. This is not a live line."
            )
    findings = []
    for state, label in (("missing", "No verified timestamp"),
                         ("outside_window", "Outside the allowed window")):
        names = [name for name, value in freshness.items() if value == state]
        if names:
            findings.append(f"{label}: {', '.join(names)}.")
    if not findings:
        findings.append("All recorded checks were within their allowed windows.")
    timing_answer = ("At the saved cutoff: " + " ".join(findings)
                     + " Timing alone does not establish qualification. Not a live check.")

    report = {
        "mode": "stored_pre_game_snapshot", "live_verified": False,
        "as_of": result.as_of.isoformat(), "game_id": result.game_id,
        "player_id": result.player_id, "sport": sport.value, "season": season,
        "metric": result.metric, "direction": result.direction.value, "scope": result.scope.value,
        "line": str(result.line) if result.line is not None else None,
        "status": status,
        "evidence_summary": summary,
        "evidence_freshness": freshness,
        "guided_answers": {"decision": summary, "coverage": coverage_answer,
                           "line": line_answer, "timing": timing_answer},
        "reasons": list(result.reasons),
        "qualification": None if q is None else {
            "hits": hits, "window": BASE_WINDOW,
            "tier": q.tier.value if q.tier else None,
        },
        "coverage": {
            "complete": result.coverage.complete,
            "eligibility_complete": result.coverage.eligibility_complete,
            "expected_game_ids": list(result.coverage.expected_game_ids),
            "missing_game_ids": list(result.coverage.missing_game_ids),
            "unknown_game_count": len(result.coverage.unknown_game_ids),
        },
        "provenance": {
            "line_and_stat_fetch_ids": list(result.source_fetch_ids),
            **({"line_freshness_at": result.line_evidence[0].isoformat(),
                "line_fetch_id": result.line_evidence[1]} if result.line_evidence is not None else {}),
            "coverage_verified_at": manifest.verified_at.isoformat(),
            **({"coverage_revision_id": revision.revision_id,
                "coverage_known_at": revision.known_at.isoformat()} if revision is not None else {}),
            **({"news_check_fetch_id": result.context.news_check_fetch_id}
               if result.context.news_check_fetch_id is not None else {}),
            **({"news_check_known_at": result.context.news_check_known_at.isoformat()}
               if result.context.news_check_known_at is not None else {}),
            **({"availability_check_fetch_id": result.context.availability_check_fetch_id}
               if result.context.availability_check_fetch_id is not None else {}),
            **({"matchup_check_fetch_id": result.context.matchup_check_fetch_id}
               if result.context.matchup_check_fetch_id is not None else {}),
            "context_checked_at": {
                name: at.isoformat() for name, at in result.context.checks_verified_at.items()
            },
        },
    }

    # Notebook references track the structured report, not its explanatory copy.
    # Hash only information already in this owner-authenticated response.
    structured = {k: v for k, v in report.items() if k not in {"evidence_summary", "guided_answers"}}
    payload = json.dumps(structured, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    report["report_revision"] = "v1:" + sha256(payload.encode("ascii")).hexdigest()
    return report
