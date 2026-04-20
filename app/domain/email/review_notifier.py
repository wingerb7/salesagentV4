from __future__ import annotations

import requests


class ReviewNotifier:
    """Slack review notification formatting and dispatch."""

    def __init__(
        self,
        *,
        db_connection_factory,
        slack_webhook_url: str,
        requests_module=requests,
    ):
        self.db_connection_factory = db_connection_factory
        self.slack_webhook_url = slack_webhook_url
        self.requests = requests_module

    @staticmethod
    def _build_review_text(row: dict) -> str:
        naam = f"{row['first_name']} {row['last_name']}"
        bedrijf = row["name"]
        return (
            f"📬 Nieuwe email klaar voor review: {naam} @ {bedrijf} → http://localhost:8080\n"
            f"*Functie:* {row['job_title']} | *Onderwerp:* {row['subject']}"
        )

    def post_slack_review_notification(self, email_id: int) -> bool:
        """
        Post a read-only Slack webhook notification for manual review.

        Args:
            email_id: Email to notify about

        Returns:
            True if notification was posted successfully
        """
        if not self.slack_webhook_url:
            return False

        with self.db_connection_factory() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT
                    e.id, e.subject, e.body_text,
                    l.id as lead_id,
                    l.first_name, l.last_name, l.email, l.job_title,
                    c.name, c.country,
                    s.signal_summary
                FROM emails e
                JOIN leads l ON e.lead_id = l.id
                JOIN companies c ON e.company_id = c.id
                LEFT JOIN signals s ON e.signal_id = s.id
                WHERE e.id = ?
                """,
                (email_id,),
            )

            row = cursor.fetchone()
            if not row:
                return False

            text = self._build_review_text(dict(row))

            print(f"[SLACK DEBUG] Sending to webhook (url present: {bool(self.slack_webhook_url)})")
            print(f"[SLACK DEBUG] Message: {text[:100]}")
            try:
                response = self.requests.post(
                    self.slack_webhook_url,
                    json={"text": text},
                    timeout=10,
                )
                print(
                    f"[SLACK DEBUG] Response status: {response.status_code}, "
                    f"body: {response.text!r}"
                )
                return response.status_code == 200
            except Exception as exc:
                print(f"[SLACK DEBUG] Exception: {exc}")
                return False
