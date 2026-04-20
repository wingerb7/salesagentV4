from __future__ import annotations

from datetime import datetime
from typing import Optional

from app.core.database import get_connection
from app.domain.state_machine import set_signal_status


def get_primary_signal_id(company_id: int) -> Optional[int]:
    """
    Pick the strongest pending signal for a company.
    """
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT id
        FROM signals
        WHERE company_id = ?
          AND status IN ('new', 'linked', 'released')
        ORDER BY
          CASE status WHEN 'new' THEN 0 WHEN 'linked' THEN 1 ELSE 2 END,
          COALESCE(signal_score, 0) DESC,
          detected_at DESC
        LIMIT 1
        """,
        (company_id,),
    )
    row = cursor.fetchone()
    conn.close()
    return row[0] if row else None


def mark_signal_linked(signal_id: Optional[int]) -> None:
    """Mark a signal as linked to at least one lead."""
    if not signal_id:
        return
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT status FROM signals WHERE id = ?", (signal_id,))
    row = cursor.fetchone()
    if row and row[0] in ("new", "released"):
        set_signal_status(cursor, signal_id, "linked")
    conn.commit()
    conn.close()


def attach_signal_to_company_contacts(company_id: int, signal_id: int) -> int:
    """Attach a signal_id to contact_found leads that are still missing it."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        UPDATE leads
        SET signal_id = ?, updated_at = ?
        WHERE company_id = ?
          AND status = 'contact_found'
          AND signal_id IS NULL
        """,
        (signal_id, datetime.now().isoformat(), company_id),
    )
    updated = cursor.rowcount or 0
    conn.commit()
    conn.close()
    if updated:
        mark_signal_linked(signal_id)
    return updated


def backfill_missing_signal_links() -> int:
    """Link previously discovered contacts to a pending signal."""
    conn = get_connection()
    cursor = conn.cursor()
    now = datetime.now().isoformat()
    cursor.execute(
        """
        UPDATE leads
        SET signal_id = (
                SELECT s.id
                FROM signals s
                WHERE s.company_id = leads.company_id
                  AND s.status IN ('new', 'released', 'linked')
                ORDER BY COALESCE(s.signal_score, 0) DESC, s.detected_at DESC
                LIMIT 1
            ),
            updated_at = ?
        WHERE status = 'contact_found'
          AND signal_id IS NULL
          AND EXISTS (
                SELECT 1
                FROM signals s2
                WHERE s2.company_id = leads.company_id
                  AND s2.status IN ('new', 'released', 'linked')
            )
        """,
        (now,),
    )
    updated = cursor.rowcount or 0
    conn.commit()
    conn.close()
    return updated


def sync_signal_link_status() -> int:
    """Mark signals as linked when they are already attached to at least one lead."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT DISTINCT signal_id
        FROM leads
        WHERE signal_id IS NOT NULL
        """
    )
    signal_ids = [row[0] for row in cursor.fetchall()]
    updated = 0
    for signal_id in signal_ids:
        cursor.execute("SELECT status FROM signals WHERE id = ?", (signal_id,))
        row = cursor.fetchone()
        if row and row[0] in ("new", "released"):
            set_signal_status(cursor, signal_id, "linked")
            updated += 1
    conn.commit()
    conn.close()
    return updated
