"""
SalesAgent V4 — Dormant Scanner Module

Scans dormant companies and leads for re-engagement or archival.

Logic:
  - Companies with no contact after 45 days → status='paused'
  - Dormant leads at companies with a new signal → reactivate to 'signal_ready'
  - Leads with classification 'not_now' → reschedule:
      positive sentiment  → next_contact_after = now + 90 days
      neutral sentiment   → next_contact_after = now + 180 days
  - Leads with >180 days no contact and no active reply → archive

Execution: Daily at 17:30
"""

import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from config import (
    DB_PATH,
    PAUSE_EMPTY_COMPANY_AFTER_DAYS,
    HERCHECK_DELAY_NOT_NOW_POSITIVE,
    HERCHECK_DELAY_NOT_NOW_NEUTRAL,
)
from app.core.database import get_connection, db_connection
from app.domain.state_machine import LEAD_ACTIVE_OUTREACH_STATUSES, LEAD_TERMINAL_STATUSES, set_lead_status


class DormantScanner:
    """Handles dormant company and lead re-engagement."""

    def __init__(self):
        self.db_path = DB_PATH
        self.stats = {
            "companies_paused": 0,
            "leads_reactivated": 0,
            "leads_rescheduled": 0,
            "leads_archived": 0,
            "scan_dates_updated": 0,
        }

    # -------------------------------------------------------------------------
    # Company-level: pause stale companies
    # -------------------------------------------------------------------------

    def pause_stale_companies(self):
        """
        Pause ICP-qualified companies that have been in the universe for
        PAUSE_EMPTY_COMPANY_AFTER_DAYS without any contact attempt.
        """
        cutoff = (
            datetime.now() - timedelta(days=PAUSE_EMPTY_COMPANY_AFTER_DAYS)
        ).strftime("%Y-%m-%d %H:%M:%S")

        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                UPDATE companies
                SET status = 'paused', updated_at = ?
                WHERE icp_qualified = 1
                  AND status = 'qualified'
                  AND last_contacted_at IS NULL
                  AND created_at <= ?
                """,
                (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), cutoff),
            )
            self.stats["companies_paused"] += cursor.rowcount

    # -------------------------------------------------------------------------
    # Lead-level: reactivate on new signal
    # -------------------------------------------------------------------------

    def reactivate_on_new_signal(self, company_id: int, signal_id: int):
        """
        Reactivate dormant leads at a company that just received a new signal.

        Sets the lead's signal_id to the new signal and moves status back to
        'contact_found' so Phase 1 can re-run qualification on a reusable lead.

        Args:
            company_id: Company that received the new signal
            signal_id: The new signal to attach
        """
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT id
                FROM leads
                WHERE company_id = ?
                  AND status = 'dormant'
                ORDER BY id
                """,
                (company_id,),
            )
            lead_ids = [row[0] for row in cursor.fetchall()]
            for lead_id in lead_ids:
                set_lead_status(
                    cursor,
                    lead_id,
                    "contact_found",
                    extra_updates={
                        "priority_score": None,
                        "signal_id": signal_id,
                    },
                )
            reactivated = len(lead_ids)
            self.stats["leads_reactivated"] += reactivated

        if reactivated:
            print(f"  ✓ Reactivated {reactivated} dormant lead(s) at company {company_id} (signal {signal_id})")

    def scan_and_reactivate(self):
        """
        Find all companies that have a new (unused) signal AND have dormant leads,
        and reactivate those leads.
        """
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT DISTINCT s.company_id, s.id AS signal_id
            FROM signals s
            WHERE s.status IN ('new', 'released')
              AND s.company_id IN (
                  SELECT DISTINCT company_id FROM leads WHERE status = 'dormant'
              )
            ORDER BY s.signal_score DESC
            """
        )
        rows = cursor.fetchall()
        conn.close()

        seen_companies = set()
        for row in rows:
            company_id, signal_id = row[0], row[1]
            if company_id not in seen_companies:
                self.reactivate_on_new_signal(company_id, signal_id)
                seen_companies.add(company_id)

    # -------------------------------------------------------------------------
    # Lead-level: reschedule 'not_now' leads
    # -------------------------------------------------------------------------

    def reschedule_not_now(self):
        """
        Reschedule leads whose replies were classified as 'not_now'.

        Uses reply sentiment to determine delay:
          positive → HERCHECK_DELAY_NOT_NOW_POSITIVE days (default 90)
          neutral  → HERCHECK_DELAY_NOT_NOW_NEUTRAL days (default 180)

        Stores reschedule date in companies.next_scan_at for the pipeline
        to pick up automatically.
        """
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT r.lead_id, r.sentiment, l.company_id AS company_id
            FROM replies r
            JOIN leads l ON l.id = r.lead_id
            WHERE r.classification = 'not_now'
              AND l.status NOT IN ('unsubscribed', 'archived', 'in_conversation')
              AND l.company_id NOT IN (
                  SELECT id FROM companies
                  WHERE next_scan_at > datetime('now')
              )
            """
        )
        rows = cursor.fetchall()
        conn.close()

        now = datetime.now()
        for row in rows:
            lead_id, sentiment, company_id = row[0], row[1], row[2]

            delay_days = (
                HERCHECK_DELAY_NOT_NOW_POSITIVE
                if sentiment == "positive"
                else HERCHECK_DELAY_NOT_NOW_NEUTRAL
            )
            next_contact = (now + timedelta(days=delay_days)).strftime("%Y-%m-%d %H:%M:%S")

            with db_connection() as conn:
                cursor = conn.cursor()
                # Pause the lead until the reschedule date.
                set_lead_status(cursor, lead_id, "paused")
                # Set next_scan_at on the company so signal discovery picks them up
                cursor.execute(
                    "UPDATE companies SET next_scan_at=?, updated_at=? WHERE id=?",
                    (next_contact, now.strftime("%Y-%m-%d %H:%M:%S"), company_id),
                )
            self.stats["leads_rescheduled"] += 1
            print(f"  ✓ Lead {lead_id} rescheduled: {delay_days} days ({sentiment} sentiment)")

    # -------------------------------------------------------------------------
    # Lead-level: archive long-inactive leads
    # -------------------------------------------------------------------------

    def archive_long_inactive(self):
        """
        Archive leads with more than 180 days of inactivity (no sent email,
        no open/click event, no reply) and no upcoming reschedule.
        """
        cutoff = (datetime.now() - timedelta(days=180)).strftime("%Y-%m-%d %H:%M:%S")
        blocked_statuses = tuple(sorted(LEAD_ACTIVE_OUTREACH_STATUSES | LEAD_TERMINAL_STATUSES | {"in_conversation"}))
        blocked_placeholders = ", ".join("?" for _ in blocked_statuses)

        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                f"""
                SELECT id
                FROM leads
                WHERE status NOT IN ({blocked_placeholders})
                  AND updated_at <= ?
                  AND id NOT IN (
                      SELECT DISTINCT lead_id FROM emails
                      WHERE status = 'sent'
                      AND sent_at >= ?
                  )
                  AND id NOT IN (
                      SELECT DISTINCT lead_id FROM events
                      WHERE occurred_at >= ?
                  )
                  AND id NOT IN (
                      SELECT DISTINCT lead_id FROM replies
                  )
                ORDER BY id
                """,
                (
                    *blocked_statuses,
                    cutoff,
                    cutoff,
                    cutoff,
                ),
            )
            lead_ids = [row[0] for row in cursor.fetchall()]
            for lead_id in lead_ids:
                set_lead_status(cursor, lead_id, "archived")
            self.stats["leads_archived"] += len(lead_ids)

    # -------------------------------------------------------------------------
    # Scan date maintenance
    # -------------------------------------------------------------------------

    def update_next_scan_dates(self):
        """
        Set next_scan_at = now + 7 days for active companies that have no
        upcoming scan date scheduled.
        """
        next_scan = (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                UPDATE companies
                SET next_scan_at = ?, updated_at = ?
                WHERE status IN ('qualified', 'active')
                  AND (next_scan_at IS NULL OR next_scan_at <= datetime('now'))
                """,
                (next_scan, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            )
            self.stats["scan_dates_updated"] += cursor.rowcount

    # -------------------------------------------------------------------------
    # Main entry point
    # -------------------------------------------------------------------------

    def run(self):
        """Execute full dormant scanning pass."""
        print("\n💤 Dormant Scanner")

        print("  Pausing stale companies (45d no contact)...")
        self.pause_stale_companies()

        print("  Reactivating dormant leads with new signals...")
        self.scan_and_reactivate()

        print("  Rescheduling 'not_now' leads...")
        self.reschedule_not_now()

        print("  Archiving long-inactive leads (180d)...")
        self.archive_long_inactive()

        print("  Updating scan dates...")
        self.update_next_scan_dates()

        print(f"\n📊 Dormant Scanner Statistics:")
        print(f"  ✓ Companies paused: {self.stats['companies_paused']}")
        print(f"  ✓ Leads reactivated: {self.stats['leads_reactivated']}")
        print(f"  ✓ Leads rescheduled: {self.stats['leads_rescheduled']}")
        print(f"  ✓ Leads archived: {self.stats['leads_archived']}")
        print(f"  ✓ Scan dates updated: {self.stats['scan_dates_updated']}")
        print("✅ Dormant Scanner complete\n")


if __name__ == "__main__":
    scanner = DormantScanner()
    scanner.run()
