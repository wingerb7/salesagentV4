from __future__ import annotations


class EmailSenderWorkflow:
    """Queued email rendering, tracking setup, and send execution."""

    def __init__(self, *, db_connection_factory):
        self.db_connection_factory = db_connection_factory

    @staticmethod
    def body_starts_with_greeting(body_text: str) -> bool:
        """
        Detect whether generated body already starts with a salutation.
        Prevents duplicate 'Hi Name, Hi Name,' rendering.
        """
        import re

        if not body_text:
            return False
        return bool(
            re.match(
                r"^\s*(?:<p>\s*)?(hi|hello|hallo)\b",
                body_text.strip(),
                flags=re.IGNORECASE,
            )
        )

    def _get_queued_emails(self, daily_limit: int):
        with self.db_connection_factory() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT e.id, e.subject, e.body_text, l.email, l.first_name,
                       c.country
                FROM emails e
                JOIN leads l ON e.lead_id = l.id
                JOIN companies c ON e.company_id = c.id
                WHERE e.status = 'queued'
                AND e.scheduled_at <= datetime('now', 'localtime')
                ORDER BY l.priority_score DESC
                LIMIT ?
                """,
                (daily_limit,),
            )
            return cursor.fetchall()

    @staticmethod
    def render_html_body(body: str, first_name: str, *, starts_with_greeting: bool) -> str:
        if starts_with_greeting:
            return f"""<html><body>
                    {body}
                    </body></html>
                    """
        return f"""<html><body>
                    <p>Hi {first_name},</p>
                    {body}
                    </body></html>
                    """

    def process_queued_emails(
        self,
        *,
        daily_limit: int,
        body_starts_with_greeting_fn,
        send_email_fn,
    ) -> tuple[int, int, int]:
        queued = self._get_queued_emails(daily_limit)

        if not queued:
            print("   ✓ No queued emails to send")
            return 0, 0, 0

        print(f"   Sending {len(queued)} emails...")
        sent_count = 0
        failed_count = 0

        for row in queued:
            row_dict = dict(row)
            email_id = row_dict["id"]
            to_email = row_dict["email"]
            subject = row_dict["subject"]
            body = row_dict["body_text"]
            first_name = row_dict["first_name"]

            html_body = self.render_html_body(
                body,
                first_name,
                starts_with_greeting=body_starts_with_greeting_fn(body),
            )

            success, msg_id = send_email_fn(
                to_email=to_email,
                subject=subject,
                body=html_body,
                email_id=email_id,
            )

            if success:
                sent_count += 1
                print(f"      ✓ Email {email_id} sent to {to_email}")
            else:
                failed_count += 1
                print(f"      ✗ Email {email_id} failed (will retry)")

        return len(queued), sent_count, failed_count
