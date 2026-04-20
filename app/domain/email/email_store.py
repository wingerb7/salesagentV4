from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Dict, Optional

from app.domain.state_machine import reserve_signal, set_lead_status


@dataclass(frozen=True, slots=True)
class EmailDraftStoreOutcome:
    status: str
    email_id: Optional[int] = None
    review_status: str = ""
    error_message: str = ""


class EmailDraftStore:
    """Persist generated email drafts and update signal lifecycle state."""

    def __init__(self, *, get_connection_fn):
        self.get_connection = get_connection_fn

    def store_email_draft_with_status(
        self,
        lead_id: int,
        signal_id: int | None,
        email_data: Dict,
    ) -> EmailDraftStoreOutcome:
        """Store generated email and return a structured outcome."""
        conn = self.get_connection()
        cursor = conn.cursor()

        try:
            cursor.execute(
                """
                SELECT 1
                FROM emails
                WHERE lead_id = ?
                  AND status = 'draft'
                LIMIT 1
                """,
                (lead_id,),
            )
            if cursor.fetchone() is not None:
                conn.close()
                return EmailDraftStoreOutcome(status="duplicate_existing_draft")

            cursor.execute(
                """
                INSERT INTO emails (lead_id, company_id, signal_id, subject, body_text,
                                   trigger_type, status, review_status, created_at)
                SELECT ?, company_id, ?, ?, ?, ?, 'draft', 'pending', ?
                FROM leads WHERE id = ?
                """,
                (
                    lead_id,
                    signal_id,
                    email_data["subject"],
                    email_data["body"],
                    email_data["signal_type"],
                    datetime.now().isoformat(),
                    lead_id,
                ),
            )

            email_id = cursor.lastrowid
            if not email_id:
                raise ValueError(f"Failed to create email draft for lead {lead_id}")

            if signal_id is not None:
                reserve_signal(cursor, signal_id)

            set_lead_status(cursor, lead_id, "draft_created")

            conn.commit()

            cursor.execute(
                """
                SELECT status, review_status
                FROM emails
                WHERE id = ?
                """,
                (email_id,),
            )
            row = cursor.fetchone()
            status = row[0] if row else "draft"
            review_status = row[1] if row else "pending"
            conn.close()
            if status == "draft" and review_status == "pending":
                return EmailDraftStoreOutcome(
                    status="stored_pending_review",
                    email_id=email_id,
                    review_status=review_status,
                )
            return EmailDraftStoreOutcome(
                status="stored_other_status",
                email_id=email_id,
                review_status=review_status,
            )
        except Exception as exc:
            print(f"Error storing email draft: {exc}")
            try:
                conn.rollback()
            except Exception:
                pass
            conn.close()
            return EmailDraftStoreOutcome(
                status="store_failed_exception",
                error_message=str(exc),
            )

    def store_email_draft(
        self,
        lead_id: int,
        signal_id: int | None,
        email_data: Dict,
    ) -> Optional[int]:
        """Store generated email as draft in database."""
        outcome = self.store_email_draft_with_status(lead_id, signal_id, email_data)
        return outcome.email_id if outcome.status.startswith("stored_") else None
