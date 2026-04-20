"""
Pilot KPI report for Mode 1 live outreach.

Usage:
  python3 monitoring/pilot_kpi_report.py
"""

import os
import sys
from datetime import date

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core.database import get_connection


def _scalar(query: str, params: tuple = ()) -> int | float:
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(query, params)
    row = cur.fetchone()
    conn.close()
    if not row:
        return 0
    value = row[0]
    return value if value is not None else 0


def main():
    today = date.today().isoformat()

    contacts_found_today = _scalar(
        """
        SELECT COUNT(*) FROM leads
        WHERE DATE(found_via_lusha_at) = ?
        """,
        (today,),
    )

    drafts_today = _scalar(
        """
        SELECT COUNT(*) FROM emails
        WHERE DATE(created_at) = ?
          AND status = 'draft'
        """,
        (today,),
    )

    sent_today = _scalar(
        """
        SELECT COUNT(*) FROM emails
        WHERE DATE(sent_at) = ?
          AND status = 'sent'
        """,
        (today,),
    )

    sent_7d = _scalar(
        """
        SELECT COUNT(*) FROM emails
        WHERE status IN ('sent', 'bounced')
          AND sent_at >= datetime('now', '-7 days')
        """
    )

    bounced_7d = _scalar(
        """
        SELECT COUNT(*) FROM emails
        WHERE status = 'bounced'
          AND sent_at >= datetime('now', '-7 days')
        """
    )

    replies_today = _scalar(
        """
        SELECT COUNT(*) FROM replies
        WHERE DATE(received_at) = ?
        """,
        (today,),
    )

    interested_today = _scalar(
        """
        SELECT COUNT(*) FROM replies
        WHERE DATE(received_at) = ?
          AND classification = 'interested'
        """,
        (today,),
    )

    pending_review = _scalar(
        """
        SELECT COUNT(*) FROM emails
        WHERE review_status IN ('pending', 'pending_slack_review')
        """
    )

    no_contact_found = _scalar(
        """
        SELECT COUNT(*) FROM leads
        WHERE status = 'universe'
        """
    )

    bounce_rate_7d = (bounced_7d / sent_7d * 100.0) if sent_7d else 0.0

    print("\n=== Mode 1 Pilot KPI Report ===")
    print(f"Date: {today}")
    print(f"contacts_found_today: {int(contacts_found_today)}")
    print(f"drafts_today: {int(drafts_today)}")
    print(f"sent_today: {int(sent_today)}")
    print(f"replies_today: {int(replies_today)}")
    print(f"interested_today: {int(interested_today)}")
    print(f"pending_review_total: {int(pending_review)}")
    print(f"universe_leads_total: {int(no_contact_found)}")
    print(f"sent_7d: {int(sent_7d)}")
    print(f"bounced_7d: {int(bounced_7d)}")
    print(f"bounce_rate_7d: {bounce_rate_7d:.2f}%")


if __name__ == "__main__":
    main()
