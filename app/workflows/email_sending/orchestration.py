from __future__ import annotations

from app.domain.state_machine import set_email_status, set_lead_status


TIER_1_SIGNAL_TYPES = frozenset(
    {
        "hiring_spike",
        "data_analytics_vacancy",
        "leadership_change",
        "acquisition_merge",
    }
)


class EmailSendingOrchestrationWorkflow:
    """Routing and send-pipeline coordination for outbound emails."""

    def __init__(
        self,
        *,
        db_connection_factory,
        auto_send_threshold: int,
        tier_1_signal_types=TIER_1_SIGNAL_TYPES,
    ):
        self.db_connection_factory = db_connection_factory
        self.auto_send_threshold = auto_send_threshold
        self.tier_1_signal_types = frozenset(tier_1_signal_types)

    def route_to_review(self, email_id: int):
        """
        Route email to manual review queue.

        Args:
            email_id: Email to route
        """
        with self.db_connection_factory() as conn:
            cursor = conn.cursor()
            set_email_status(
                cursor,
                email_id,
                "draft",
                extra_updates={"review_status": "pending_slack_review"},
            )
            cursor.execute(
                """
                SELECT lead_id
                FROM emails
                WHERE id = ?
                """,
                (email_id,),
            )
            row = cursor.fetchone()
            if row:
                set_lead_status(cursor, row[0], "pending_review")

    def route_to_auto_send(self, email_id: int, *, assign_send_window_fn):
        """
        Route email to auto-send queue.

        Args:
            email_id: Email to queue
        """
        with self.db_connection_factory() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT l.id, c.country
                FROM emails e
                JOIN leads l ON e.lead_id = l.id
                JOIN companies c ON l.company_id = c.id
                WHERE e.id = ?
                """,
                (email_id,),
            )

            result = cursor.fetchone()
            if not result:
                return

            lead_country = dict(result).get("country", "NL")
            send_window = assign_send_window_fn({"country": lead_country})

            set_email_status(
                cursor,
                email_id,
                "queued",
                extra_updates={
                    "scheduled_at": send_window,
                    "review_status": "auto_approved",
                },
            )
            cursor.execute(
                """
                SELECT lead_id
                FROM emails
                WHERE id = ?
                """,
                (email_id,),
            )
            row = cursor.fetchone()
            if row:
                set_lead_status(cursor, row[0], "approved")

    def _get_pending_drafts(self):
        with self.db_connection_factory() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT e.id, e.subject, COALESCE(s.signal_type, e.trigger_type, 'no_signal_fallback'), l.priority_score
                FROM emails e
                JOIN leads l ON e.lead_id = l.id
                LEFT JOIN signals s ON e.signal_id = s.id
                WHERE e.status = 'draft'
                AND e.review_status = 'pending'
                ORDER BY l.priority_score DESC
                """
            )
            return cursor.fetchall()

    def run_orchestration_pipeline(
        self,
        *,
        week_number: int,
        calculate_daily_limit_fn,
        check_bounce_rate_fn,
        route_to_review_fn,
        route_to_auto_send_fn,
        post_slack_review_notification_fn,
    ):
        """Execute orchestration for all pending emails."""
        print(f"\n📋 Orchestration Agent — Week {week_number}")
        print(f"   Daily limit: {calculate_daily_limit_fn()} emails")
        print(f"   Bounce rate pause: {check_bounce_rate_fn()}")

        drafts = self._get_pending_drafts()
        if not drafts:
            print("   ✓ No pending emails to route")
            return

        print(f"   Processing {len(drafts)} draft emails...")

        for row in drafts:
            email_dict = dict(row)
            email_id = email_dict["id"]
            priority_score = email_dict.get("priority_score", 0) or 0
            signal_type = email_dict.get("signal_type", "unknown")

            print(
                f"      [debug] email {email_id} signal_type={signal_type!r} "
                f"score={priority_score}"
            )
            is_tier_1 = signal_type in self.tier_1_signal_types
            qualifies_auto = is_tier_1 and priority_score >= (self.auto_send_threshold or 85)

            if qualifies_auto and self.auto_send_threshold > 0:
                route_to_auto_send_fn(email_id)
                print(f"      ✓ Email {email_id} → Auto-send queue (score {priority_score})")
            else:
                route_to_review_fn(email_id)
                notified = post_slack_review_notification_fn(email_id)
                print(
                    f"      ✓ Email {email_id} → Review queue (score {priority_score})"
                    f"{' — Slack ✓' if notified else ''}"
                )

        print("   ✅ Orchestration complete\n")

    def run_send_pipeline(
        self,
        *,
        week_number: int,
        check_bounce_rate_fn,
        calculate_daily_limit_fn,
        process_queued_emails_fn,
    ):
        """Coordinate queued-email sending."""
        print(f"\n📧 Send Pipeline — Week {week_number}")

        if check_bounce_rate_fn():
            print("   ⚠️  Bounce rate > 5%, pausing sends")
            return

        daily_limit = calculate_daily_limit_fn()
        if daily_limit == 0:
            print("   ⚠️  Not a preferred send day (no Mon/Fri), pausing")
            return

        queued_count, sent_count, failed_count = process_queued_emails_fn(daily_limit)
        if queued_count == 0:
            return

        print(f"   ✅ Send pipeline complete: {sent_count} sent, {failed_count} failed\n")
