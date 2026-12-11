"""Read an explicitly approved local comparison of archived reports."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

from .mobile_research import ResearchUnavailable
from .registered_comparison import finish_locally_approved_review


def main(argv=None, *, clock=lambda: datetime.now(timezone.utc)) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="Read-only statistics snapshot")
    parser.add_argument("--catalog", type=Path, required=True, help="Operator's selector-only catalog")
    parser.add_argument("--archive", type=Path, required=True, help="Read-only coverage archive")
    parser.add_argument("--approval-dir", type=Path, required=True, help="Private local operator directory")
    parser.add_argument("game_ids", nargs="+", help="The registered game IDs in the reviewed order")
    args = parser.parse_args(argv)
    result = {
        "mode": "locally_reviewed_archived_comparison",
        "approved": False, "live_verified": False,
        "state": "unavailable", "comparison": None,
        "reasons": ["Registered comparison evidence unavailable"],
        "note": "This is historical research, not a live result or a forecast.",
    }
    code = 1
    try:
        reading = finish_locally_approved_review(
            args.db, args.catalog, args.archive, tuple(args.game_ids),
            approval_dir=args.approval_dir, clock=clock,
        )
    except ResearchUnavailable:
        pass
    else:
        comparison = reading.comparison
        if comparison is None:
            result.update(state="withheld", reasons=list(reading.reasons))
            code = 3
        else:
            result.update(
                state="reviewed_at_stored_cutoff", approved=True, reasons=[],
                comparison={
                    "game_ids": args.game_ids,
                    "candidate_ids": list(comparison.candidate_ids),
                    "historical_tiers": [tier.value for tier in comparison.tiers],
                },
            )
            code = 0
    print(json.dumps(result, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
