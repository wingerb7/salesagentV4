#!/usr/bin/env python3
"""
Run the time-based follow-up engine directly.

Usage:
  python3 scripts/run_followups.py
  python3 scripts/run_followups.py --dry-run
  python3 scripts/run_followups.py --limit 25

Interpretation of --limit:
  Caps the total number of follow-up drafts created across the run.
  Triggers are processed in silence_4d -> silence_9d -> silence_21d order.
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.database import init_database
from app.agents.followup_agent import FollowUpAgent


def _format_trigger_summary(trigger_type: str, rows: list[int], *, dry_run: bool) -> str:
    if not rows:
        return f"  {trigger_type}: 0"

    lead_ids = ", ".join(str(lead_id) for lead_id in rows)
    if dry_run:
        return f"  {trigger_type}: would process {len(rows)} lead(s) [{lead_ids}]"

    return f"  {trigger_type}: created {len(rows)} draft(s) for lead(s) [{lead_ids}]"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run time-based follow-up checks")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Evaluate eligibility only; do not insert draft emails.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum number of follow-up drafts to create across the run.",
    )
    args = parser.parse_args(argv)

    limit = None if args.limit is None else max(0, args.limit)

    init_database()

    agent = FollowUpAgent()
    results = agent.run(dry_run=args.dry_run, limit=limit)
    total = sum(len(rows) for rows in results.values())

    print("Follow-up run summary")
    print(f"  dry_run: {str(args.dry_run).lower()}")
    print(f"  limit: {limit if limit is not None else 'unlimited'}")
    print(f"  total_follow_ups: {total}")
    for trigger_type in ("silence_4d", "silence_9d", "silence_21d"):
        print(_format_trigger_summary(trigger_type, results.get(trigger_type, []), dry_run=args.dry_run))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
