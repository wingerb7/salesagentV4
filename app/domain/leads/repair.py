from __future__ import annotations

from app.core.database import get_connection
from app.domain.state_machine import set_email_status, set_lead_status


def repair_signal_ready_without_email() -> int:
    """
    Repair invalid state where signal_ready leads have no email address.

    - lead status is reset back to contact_found
    - unsent emails for those leads are rejected to prevent bad sends
    """
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute(
        """
        SELECT id
        FROM leads
        WHERE status = 'signal_ready'
          AND (email IS NULL OR TRIM(email) = '')
        """
    )
    lead_ids = [row[0] for row in cursor.fetchall()]
    if not lead_ids:
        conn.close()
        return 0

    placeholders = ",".join("?" for _ in lead_ids)
    for lead_id in lead_ids:
        set_lead_status(cursor, lead_id, "contact_found", extra_updates={"priority_score": None})

    cursor.execute(
        f"""
        SELECT id
        FROM emails
        WHERE lead_id IN ({placeholders})
          AND status IN ('draft', 'queued')
        ORDER BY id
        """,
        lead_ids,
    )
    email_ids = [row[0] for row in cursor.fetchall()]
    for email_id in email_ids:
        set_email_status(cursor, email_id, "rejected", extra_updates={"review_status": "rejected"})

    conn.commit()
    conn.close()
    return len(lead_ids)


def repair_signal_ready_with_sent_email(target_status: str = "emailed") -> int:
    """
    Repair leads that were left in signal_ready after an email was successfully sent.

    The lead should move to a downstream outreach status so prospecting no longer
    counts it as actionable.
    """
    target_status = (target_status or "").strip() or "emailed"
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT id
        FROM leads
        WHERE status = 'signal_ready'
          AND EXISTS (
                SELECT 1
                FROM emails e
                WHERE e.lead_id = leads.id
                  AND e.sent_at IS NOT NULL
            )
        ORDER BY id
        """,
    )
    lead_ids = [row[0] for row in cursor.fetchall()]
    for lead_id in lead_ids:
        set_lead_status(cursor, lead_id, target_status)
    repaired = len(lead_ids)
    conn.commit()
    conn.close()
    return repaired
