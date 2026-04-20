"""
SalesAgent V4 — Unsubscribe Handler Module

Handles GDPR opt-out requests via multiple channels:
  - Email unsubscribe link (one-click token)
  - Inbound reply detected by Conversation Agent
  - Manual removal via dashboard

Processing:
  1. Validate token → find lead
  2. Update lead status to 'unsubscribed'
  3. Cancel all pending/queued emails for that lead
  4. Log to unsubscribe_log (GDPR audit trail)
  5. Optional Slack alert (no personal data)

Execution: Called on-demand by ConversationAgent, SignalAgent, or Flask route
"""

import os
import sys
import uuid
from datetime import datetime

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from config import DB_PATH
from app.core.database import get_connection, db_connection
from app.domain.state_machine import release_signal, set_email_status, set_lead_status


class UnsubscribeHandler:
    """Handles opt-out requests and GDPR compliance."""

    def __init__(self):
        self.db_path = DB_PATH

    def generate_unsubscribe_token(self, lead_id: int) -> str:
        """
        Return the lead's existing unsubscribe token, or generate and store one.

        Args:
            lead_id: Lead to get token for

        Returns:
            UUID token string
        """
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT unsubscribe_token FROM leads WHERE id = ?", (lead_id,))
        row = cursor.fetchone()

        if row and row[0]:
            conn.close()
            return row[0]

        token = str(uuid.uuid4())
        cursor.execute(
            "UPDATE leads SET unsubscribe_token = ? WHERE id = ?",
            (token, lead_id),
        )
        conn.commit()
        conn.close()
        return token

    def process_unsubscribe(self, token: str, method: str = "link") -> bool:
        """
        Process an unsubscribe request by token.

        Args:
            token: Unsubscribe token (UUID)
            method: Channel — 'link', 'reply', 'manual', 'hard_bounce'

        Returns:
            True if lead was found and unsubscribed
        """
        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute(
            "SELECT id, company_id, status FROM leads WHERE unsubscribe_token = ?",
            (token,),
        )
        row = cursor.fetchone()

        if not row:
            conn.close()
            return False

        lead_id = row["id"]
        company_id = row["company_id"]

        if row["status"] == "unsubscribed":
            conn.close()
            return True  # Already processed

        # 1. Mark lead as unsubscribed
        set_lead_status(cursor, lead_id, "unsubscribed")

        # 2. Cancel pending and queued emails for this lead
        cursor.execute(
            """
            SELECT DISTINCT signal_id
            FROM emails
            WHERE lead_id = ?
              AND status IN ('draft', 'queued', 'pending')
              AND signal_id IS NOT NULL
            """,
            (lead_id,),
        )
        signal_ids = [row[0] for row in cursor.fetchall()]
        cursor.execute(
            "SELECT id FROM emails WHERE lead_id = ? AND status IN ('draft', 'queued', 'pending') ORDER BY id",
            (lead_id,),
        )
        email_ids = [row[0] for row in cursor.fetchall()]
        for email_id in email_ids:
            set_email_status(cursor, email_id, "cancelled")
        for signal_id in signal_ids:
            release_signal(cursor, signal_id)

        # 3. GDPR audit log — no personal data, just IDs + method + timestamp
        cursor.execute(
            """INSERT INTO unsubscribe_log (lead_id, company_id, token, method, unsubscribed_at)
               VALUES (?, ?, ?, ?, ?)""",
            (lead_id, company_id, token, method, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )

        conn.commit()
        conn.close()
        return True
