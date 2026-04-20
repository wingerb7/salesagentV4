#!/usr/bin/env python3
"""
Backfill legacy sent emails with real Gmail Message-ID values.

Usage:
  python3 scripts/backfill_message_ids.py
  python3 scripts/backfill_message_ids.py --dry-run
  python3 scripts/backfill_message_ids.py --limit 25
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import DB_PATH, EMAIL_SENDER_ADDRESS, EMAIL_SENDER_PASSWORD
from app.core.database import db_connection
from mailing.email_sender import _fetch_actual_sent_message_id


PLACEHOLDER_MESSAGE_ID_SUFFIX = "@salesagent.local"


@dataclass(frozen=True, slots=True)
class MessageIdBackfillCandidate:
    email_id: int
    lead_id: int
    lead_email: str
    subject: str
    sent_at: str
    message_id: str


def _is_placeholder_message_id(value: str) -> bool:
    return PLACEHOLDER_MESSAGE_ID_SUFFIX in str(value or "")


def _parse_sent_at(value: str) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None

    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        pass

    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return None


def _load_candidates(limit: int | None = None) -> list[MessageIdBackfillCandidate]:
    params: tuple[object, ...] = ()
    limit_clause = ""
    if limit is not None:
        limit_clause = "LIMIT ?"
        params = (limit,)

    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            f"""
            SELECT
                e.id AS email_id,
                e.lead_id,
                COALESCE(l.email, '') AS lead_email,
                COALESCE(e.subject, '') AS subject,
                e.sent_at,
                e.message_id
            FROM emails e
            JOIN leads l ON l.id = e.lead_id
            WHERE e.status = 'sent'
              AND e.sent_at IS NOT NULL
              AND e.message_id LIKE ?
            ORDER BY datetime(e.sent_at) DESC, e.id DESC
            {limit_clause}
            """,
            (f"%{PLACEHOLDER_MESSAGE_ID_SUFFIX}%", *params),
        )
        rows = cursor.fetchall()

    return [
        MessageIdBackfillCandidate(
            email_id=row["email_id"],
            lead_id=row["lead_id"],
            lead_email=row["lead_email"],
            subject=row["subject"],
            sent_at=row["sent_at"],
            message_id=row["message_id"],
        )
        for row in rows
    ]


def _repair_candidate(candidate: MessageIdBackfillCandidate, *, dry_run: bool) -> tuple[str, str | None]:
    sent_started_at = _parse_sent_at(candidate.sent_at)
    if sent_started_at is None:
        return "skipped:invalid_sent_at", None

    real_message_id = _fetch_actual_sent_message_id(
        actual_recipient=candidate.lead_email,
        subject=candidate.subject,
        sent_started_at=sent_started_at,
    )
    if not real_message_id:
        return "unmatched", None

    if dry_run:
        return "matched", real_message_id

    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE emails
            SET message_id = ?, updated_at = ?
            WHERE id = ?
              AND status = 'sent'
              AND message_id LIKE ?
            """,
            (
                real_message_id,
                datetime.now().isoformat(),
                candidate.email_id,
                f"%{PLACEHOLDER_MESSAGE_ID_SUFFIX}%",
            ),
        )
        if cursor.rowcount == 0:
            return "skipped:concurrent_update", real_message_id

    return "repaired", real_message_id


def run_backfill(*, dry_run: bool = False, limit: int | None = None) -> dict[str, int]:
    candidates = _load_candidates(limit=limit)
    stats = {
        "candidates_scanned": len(candidates),
        "matched": 0,
        "repaired": 0,
        "skipped": 0,
        "unmatched": 0,
    }

    print("Backfill message_id run")
    print(f"  db_path: {DB_PATH}")
    print(f"  dry_run: {str(dry_run).lower()}")
    print(f"  limit: {limit if limit is not None else 'unlimited'}")
    print(f"  candidates_scanned: {stats['candidates_scanned']}")

    for candidate in candidates:
        outcome, real_message_id = _repair_candidate(candidate, dry_run=dry_run)
        if outcome == "repaired":
            stats["repaired"] += 1
            print(f"  ✓ email {candidate.email_id} lead {candidate.lead_id} -> {real_message_id}")
        elif outcome == "matched":
            stats["matched"] += 1
            print(f"  ↷ dry-run email {candidate.email_id} lead {candidate.lead_id} -> {real_message_id}")
        elif outcome == "unmatched":
            stats["unmatched"] += 1
            print(f"  ↷ email {candidate.email_id} lead {candidate.lead_id}: no Sent-folder match")
        else:
            stats["skipped"] += 1
            if outcome == "skipped:invalid_sent_at":
                print(f"  ↷ email {candidate.email_id} lead {candidate.lead_id}: skipped (invalid sent_at)")
            elif outcome == "skipped:concurrent_update":
                print(f"  ↷ email {candidate.email_id} lead {candidate.lead_id}: skipped (concurrent update)")
            else:
                print(f"  ↷ email {candidate.email_id} lead {candidate.lead_id}: skipped")

    print("Backfill summary")
    print(f"  candidates_scanned: {stats['candidates_scanned']}")
    print(f"  matched: {stats['matched']}")
    print(f"  repaired: {stats['repaired']}")
    print(f"  skipped: {stats['skipped']}")
    print(f"  unmatched: {stats['unmatched']}")
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backfill legacy sent email Message-ID values")
    parser.add_argument("--dry-run", action="store_true", help="Evaluate matches without updating the database.")
    parser.add_argument("--limit", type=int, default=None, help="Maximum number of candidate emails to scan.")
    args = parser.parse_args(argv)

    if not EMAIL_SENDER_ADDRESS or not EMAIL_SENDER_PASSWORD:
        print("❌ EMAIL_SENDER_ADDRESS / EMAIL_SENDER_PASSWORD must be configured to query Gmail IMAP")
        return 1

    limit = None if args.limit is None else max(0, args.limit)
    run_backfill(dry_run=args.dry_run, limit=limit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
