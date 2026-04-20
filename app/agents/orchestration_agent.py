"""
SalesAgent V4 — Orchestration Agent

Orchestrates email sending with two review modes:

Mode 1 (Manual Review):
  - Triggered: Tier 1 score 70-84, all Tier 2/3
  - Draft → Slack notificatie → Review via dashboard (http://localhost:8080)
  - Used for calibration period (first 4-6 weeks)

Mode 2 (Auto-send):
  - Triggered: Tier 1 score >= 85
  - Draft → quality check → direct send queue
  - Activated after score calibration

Throttling:
  - Bounce rate protection: if bounce_rate > 5%, pause all sends
  - Warmup schedule: week 1-4 have daily caps (5, 15, 30, 50)
  - Geo quota: NL 60%, Nordics 25%, DACH 15%
  - Company contact limit: max 2 per 30 days
  - Send window: 08:45-10:15 random per prospect
  - Preferred days: Tuesday-Thursday (no Monday/Friday)

Execution: Called from outreach stage in scheduler send window.
"""

import os
import sys
import random
from datetime import datetime

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from config import (
    AUTO_SEND_THRESHOLD,
    WARMUP_SCHEDULE,
    GEO_DISTRIBUTION,
    SEND_WINDOW_START,
    SEND_WINDOW_END,
    PREFERRED_SEND_DAYS,
    PIPELINE_START_DATE,
    SLACK_WEBHOOK_URL,
    TEST_MODE,
)
from app.core.database import db_connection
from app.domain.email.bounce_monitor import BounceMonitor
from app.domain.email.review_notifier import ReviewNotifier
from app.domain.email.send_scheduler import EmailSendScheduler
from app.workflows.email_sending.orchestration import (
    EmailSendingOrchestrationWorkflow,
    TIER_1_SIGNAL_TYPES,
)
from app.workflows.email_sending.sender import EmailSenderWorkflow
from mailing.email_sender import send_email


class OrchestrationAgent:
    """Routes emails to review or auto-send based on score and mode."""

    def __init__(self):
        """Initialize orchestration agent."""
        self.start_date = datetime.fromisoformat(PIPELINE_START_DATE)
        self.today = datetime.now().date()
        self.send_scheduler = EmailSendScheduler(
            start_date=self.start_date,
            today=self.today,
            warmup_schedule=WARMUP_SCHEDULE,
            geo_distribution=GEO_DISTRIBUTION,
            send_window_start=SEND_WINDOW_START,
            send_window_end=SEND_WINDOW_END,
            preferred_send_days=PREFERRED_SEND_DAYS,
            random_module=random,
        )
        self.week_number = self.send_scheduler.week_number
        self.bounce_monitor = BounceMonitor(db_connection_factory=db_connection)
        self.review_notifier = ReviewNotifier(
            db_connection_factory=db_connection,
            slack_webhook_url=SLACK_WEBHOOK_URL,
        )
        self.sender_workflow = EmailSenderWorkflow(db_connection_factory=db_connection)
        self.orchestration_workflow = EmailSendingOrchestrationWorkflow(
            db_connection_factory=db_connection,
            auto_send_threshold=AUTO_SEND_THRESHOLD,
            tier_1_signal_types=TIER_1_SIGNAL_TYPES,
        )

    def _calculate_week_number(self) -> int:
        """Calculate which warmup week we're in."""
        return self.send_scheduler.calculate_week_number()

    def check_bounce_rate(self) -> bool:
        """
        Check if bounce rate exceeds threshold.

        Returns:
            True if bounce rate > 5% (pause sending)
        """
        return self.bounce_monitor.check_bounce_rate()

    def calculate_daily_limit(self) -> int:
        """
        Calculate daily email limit based on warmup schedule.

        Returns:
            Max emails allowed today
        """
        return self.send_scheduler.calculate_daily_limit(test_mode=TEST_MODE)

    def calculate_geo_quota(self) -> dict:
        """
        Calculate how many emails to send per geography today.

        Returns:
            Dict of country -> count allowed
        """
        return self.send_scheduler.calculate_geo_quota(test_mode=TEST_MODE)

    def _get_time_zone(self, country: str) -> str:
        """Map country to timezone."""
        return self.send_scheduler.get_time_zone(country)

    def assign_send_window(self, lead: dict) -> str:
        """
        Assign random send time 08:45-10:15 in prospect's local timezone.

        Args:
            lead: Lead dict with 'country' field

        Returns:
            ISO datetime of send time
        """
        return self.send_scheduler.assign_send_window(lead)

    @staticmethod
    def _body_starts_with_greeting(body_text: str) -> bool:
        """
        Detect whether generated body already starts with a salutation.
        Prevents duplicate 'Hi Name, Hi Name,' rendering.
        """
        return EmailSenderWorkflow.body_starts_with_greeting(body_text)

    def route_to_review(self, email_id: int):
        """
        Route email to Mode 1 (Slack review).

        Args:
            email_id: Email to route
        """
        self.orchestration_workflow.route_to_review(email_id)

    def route_to_auto_send(self, email_id: int):
        """
        Route email to Mode 2 (auto-send queue).

        Args:
            email_id: Email to queue
        """
        self.orchestration_workflow.route_to_auto_send(
            email_id,
            assign_send_window_fn=self.assign_send_window,
        )

    def post_slack_review_notification(self, email_id: int) -> bool:
        """
        Post a read-only Slack webhook notification for manual review.
        Review (Approve/Reject) happens in the dashboard: http://localhost:8080/leads/{lead_id}

        Args:
            email_id: Email to notify about

        Returns:
            True if notification was posted successfully
        """
        return self.review_notifier.post_slack_review_notification(email_id)

    def run_orchestration_pipeline(self):
        """Execute orchestration for all pending emails."""
        self.orchestration_workflow.run_orchestration_pipeline(
            week_number=self.week_number,
            calculate_daily_limit_fn=self.calculate_daily_limit,
            check_bounce_rate_fn=self.check_bounce_rate,
            route_to_review_fn=self.route_to_review,
            route_to_auto_send_fn=self.route_to_auto_send,
            post_slack_review_notification_fn=self.post_slack_review_notification,
        )

    def run_send_pipeline(self):
        """Send queued emails to recipients."""
        self.orchestration_workflow.run_send_pipeline(
            week_number=self.week_number,
            check_bounce_rate_fn=self.check_bounce_rate,
            calculate_daily_limit_fn=self.calculate_daily_limit,
            process_queued_emails_fn=self._process_queued_emails,
        )

    def run(self):
        """Execute full orchestration pipeline."""
        self.run_orchestration_pipeline()
        self.run_send_pipeline()

    def _process_queued_emails(self, daily_limit: int) -> tuple[int, int, int]:
        return self.sender_workflow.process_queued_emails(
            daily_limit=daily_limit,
            body_starts_with_greeting_fn=self._body_starts_with_greeting,
            send_email_fn=self._send_email,
        )

    @staticmethod
    def _send_email(
        *,
        to_email: str,
        subject: str,
        body: str,
        email_id: int = None,
        message_id: str = None,
    ):
        return send_email(
            to_email=to_email,
            subject=subject,
            body=body,
            email_id=email_id,
            message_id=message_id,
        )


if __name__ == "__main__":
    agent = OrchestrationAgent()
    agent.run()
