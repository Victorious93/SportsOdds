"""Local operator preview for archived comparisons. Never approves a review."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

from .mobile_research import ResearchUnavailable
from .registered_comparison import prepare_registered_review


def main(argv=None, *, clock=lambda: datetime.now(timezone.utc)) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="Read-only statistics snapshot")
    parser.add_argument("--catalog", type=Path, required=True, help="Operator's selector-only catalog")
    parser.add_argument("--archive", type=Path, required=True, help="Read-only coverage archive")
    parser.add_argument("game_ids", nargs="+", help="Two or three registered game IDs in review order")
    args = parser.parse_args(argv)
    result = {
        "mode": "registered_offline_dependency_review",
        "approved": False, "live_verified": False,
        "state": "unavailable", "game_ids": [], "dependencies": [],
        "review_key": None, "reasons": ["Registered comparison evidence unavailable"],
    }
    code = 1
    try:
        preview = prepare_registered_review(args.db, args.catalog, args.archive,
                                            tuple(args.game_ids), clock())
    except ResearchUnavailable:
        pass
    else:
        ready = preview.key is not None
        result.update(
            state="ready_for_local_review" if ready else "withheld",
            game_ids=args.game_ids,
            dependencies=[
                {
                    "first": {"player_id": pair.a[0], "game_id": pair.a[1]},
                    "second": {"player_id": pair.b[0], "game_id": pair.b[1]},
                    "links": list(pair.links),
                }
                for pair in preview.evidence
            ],
            review_key=preview.key, reasons=list(preview.reasons),
        )
        code = 0 if ready else 3
    print(json.dumps(result, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
