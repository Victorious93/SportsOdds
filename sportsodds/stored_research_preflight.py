"""Check registered offline research snapshots without disclosing their results."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

from .mobile_research import GAME_ID, ResearchNotFound, ResearchUnavailable, read_research


class _RedactedArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse can include unrecognized arguments and positional values.
        super().error("invalid arguments; see --help")


def _check(db: Path, catalog: Path, archive: Path, game_id: str, now: datetime) -> tuple[int, dict]:
    try:
        report = read_research(db, catalog, game_id, now, archive_path=archive)
    except (ResearchNotFound, ResearchUnavailable):
        return 1, {"state": "unavailable"}
    coverage = report["coverage"]
    if coverage["complete"]:
        coverage_state = "complete"
    elif coverage["eligibility_complete"]:
        coverage_state = "metrics_missing"
    else:
        coverage_state = "eligibility_unverified"
    withheld = report["status"] == "withheld"
    return (3 if withheld else 0), {
        "state": "withheld" if withheld else "evaluated",
        "coverage": coverage_state,
        "evidence_freshness": report["evidence_freshness"],
    }


def main(argv=None, *, clock=lambda: datetime.now(timezone.utc)) -> int:
    parser = _RedactedArgumentParser(
        prog="python -m sportsodds.stored_research_preflight", description=__doc__,
    )
    parser.add_argument("--db", type=Path, required=True, help="Read-only statistics snapshot")
    parser.add_argument("--catalog", type=Path, required=True, help="Operator's selector-only catalog")
    parser.add_argument("--archive", type=Path, required=True, help="Read-only coverage archive")
    parser.add_argument("--batch", action="store_true", help="Check 2 to 12 distinct registered game IDs")
    parser.add_argument("game_ids", metavar="game_id", nargs="+", help="Locally registered game ID(s)")
    args = parser.parse_args(argv)

    mode = "stored_research_batch_preflight" if args.batch else "stored_research_preflight"
    result = {"mode": mode, "live_verified": False, "state": "unavailable"}
    code = 1
    if args.batch:
        result["slots"] = []
        ids = args.game_ids
        if (2 <= len(ids) <= 12 and len(set(ids)) == len(ids)
                and all(GAME_ID.fullmatch(game_id) for game_id in ids)):
            now = clock()
            checks = [_check(args.db, args.catalog, args.archive, game_id, now) for game_id in ids]
            status_codes = {item[0] for item in checks}
            code = 1 if 1 in status_codes else (3 if 3 in status_codes else 0)
            result["state"] = {1: "unavailable", 3: "withheld", 0: "evaluated"}[code]
            result["slots"] = [item[1] for item in checks]
    elif len(args.game_ids) == 1 and GAME_ID.fullmatch(args.game_ids[0]):
        code, one = _check(args.db, args.catalog, args.archive, args.game_ids[0], clock())
        result.update(one)

    print(json.dumps(result, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
