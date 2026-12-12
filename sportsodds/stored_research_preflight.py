"""Check one registered offline research snapshot without disclosing its result."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

from .mobile_research import GAME_ID, ResearchNotFound, ResearchUnavailable, read_research


def main(argv=None, *, clock=lambda: datetime.now(timezone.utc)) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="Read-only statistics snapshot")
    parser.add_argument("--catalog", type=Path, required=True, help="Operator's selector-only catalog")
    parser.add_argument("--archive", type=Path, required=True, help="Read-only coverage archive")
    parser.add_argument("game_id", help="A locally registered game ID")
    args = parser.parse_args(argv)

    result = {"mode": "stored_research_preflight", "live_verified": False, "state": "unavailable"}
    code = 1
    if GAME_ID.fullmatch(args.game_id):
        try:
            report = read_research(args.db, args.catalog, args.game_id, clock(),
                                   archive_path=args.archive)
        except (ResearchNotFound, ResearchUnavailable):
            pass
        else:
            coverage = report["coverage"]
            if coverage["complete"]:
                coverage_state = "complete"
            elif coverage["eligibility_complete"]:
                coverage_state = "metrics_missing"
            else:
                coverage_state = "eligibility_unverified"
            withheld = report["status"] == "withheld"
            result.update(state="withheld" if withheld else "evaluated",
                          coverage=coverage_state,
                          evidence_freshness=report["evidence_freshness"])
            code = 3 if withheld else 0

    print(json.dumps(result, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
