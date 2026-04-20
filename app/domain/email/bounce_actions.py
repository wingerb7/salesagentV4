from __future__ import annotations

from app.core.database import db_connection
from app.domain.alerts.signal_alerts import post_bounce_alert
from app.domain.email.queue_control import pause_queued_emails as pause_queued_emails_action
from app.domain.state_machine import set_lead_status
from app.modules.unsubscribe_handler import UnsubscribeHandler
from app.domain.leads.unsubscribe_actions import process_hard_bounce_unsubscribe


class BounceActionService:
    """Bounce processing and global pause coordination for SignalAgent."""

    def __init__(
        self,
        *,
        db_connection_factory=db_connection,
        soft_bounce_retry_limit: int,
        bounce_rate_threshold: float,
        unsubscribe_handler: UnsubscribeHandler | None = None,
    ):
        self.db_connection_factory = db_connection_factory
        self.soft_bounce_retry_limit = soft_bounce_retry_limit
        self.bounce_rate_threshold = bounce_rate_threshold
        self.unsubscribe_handler = unsubscribe_handler or UnsubscribeHandler()

    def check_bounces(self) -> dict[str, int]:
        """Process hard and soft bounce events."""
        stats = {"hard_bounces": 0, "soft_bounces_archived": 0}

        with self.db_connection_factory() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT DISTINCT e.lead_id
                FROM events ev
                JOIN emails e ON ev.email_id = e.id
                WHERE ev.event_type = 'hard_bounce'
                  AND e.lead_id NOT IN (
                      SELECT id FROM leads WHERE status IN ('unsubscribed', 'archived')
                  )
                """
            )
            hard_bounces = cursor.fetchall()

        for (lead_id,) in hard_bounces:
            process_hard_bounce_unsubscribe(
                lead_id,
                unsubscribe_handler=self.unsubscribe_handler,
            )
            stats["hard_bounces"] += 1

        with self.db_connection_factory() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT e.lead_id, COUNT(*) AS bounce_count
                FROM events ev
                JOIN emails e ON ev.email_id = e.id
                WHERE ev.event_type = 'soft_bounce'
                  AND e.lead_id NOT IN (
                      SELECT id FROM leads WHERE status IN ('unsubscribed', 'archived')
                  )
                GROUP BY e.lead_id
                HAVING bounce_count >= ?
                """,
                (self.soft_bounce_retry_limit,),
            )
            for lead_id, _ in cursor.fetchall():
                set_lead_status(cursor, lead_id, "archived")
                stats["soft_bounces_archived"] += 1

        return stats

    def check_global_bounce_rate(self) -> bool:
        """Return True if the 7-day bounce rate exceeds threshold."""
        with self.db_connection_factory() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT COUNT(*) FROM emails WHERE status='sent' AND sent_at >= datetime('now','-7 days')"
            )
            total = cursor.fetchone()[0]
            if total == 0:
                return False

            cursor.execute(
                """SELECT COUNT(*) FROM events
                   WHERE event_type IN ('hard_bounce','soft_bounce')
                   AND occurred_at >= datetime('now','-7 days')"""
            )
            bounces = cursor.fetchone()[0]

        rate = bounces / total
        if rate > self.bounce_rate_threshold:
            print(
                f"  ⚠️  Bounce rate {rate:.1%} > threshold {self.bounce_rate_threshold:.0%} — pausing sends"
            )
            post_bounce_alert(rate, threshold=self.bounce_rate_threshold)
            return True
        return False

    def pause_queued_emails(self) -> int:
        """Pause queued emails after a global bounce-rate breach."""
        return pause_queued_emails_action(db_connection_factory=self.db_connection_factory)
