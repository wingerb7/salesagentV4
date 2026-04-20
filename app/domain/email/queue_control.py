from __future__ import annotations

from app.core.database import db_connection
from app.domain.state_machine import set_email_status


def pause_queued_emails(*, db_connection_factory=db_connection) -> int:
    """Pause all queued emails after a global bounce-rate breach."""
    with db_connection_factory() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM emails WHERE status = 'queued' ORDER BY id")
        queued_email_ids = [row[0] for row in cursor.fetchall()]
        for email_id in queued_email_ids:
            set_email_status(cursor, email_id, "paused")
        return len(queued_email_ids)
