from __future__ import annotations

from config import BEHAVIOR_CONFIG
from app.core.database import db_connection
from app.modules.behavior_triggers import BehaviorTriggerEngine


class SignalTriggerRunner:
    """Trigger discovery and follow-up execution for the signal agent."""

    def __init__(
        self,
        *,
        db_connection_factory=db_connection,
        trigger_engine: BehaviorTriggerEngine | None = None,
    ):
        self.db_connection_factory = db_connection_factory
        self.triggers = trigger_engine or BehaviorTriggerEngine()

    def check_link_clicks(self) -> list[int]:
        """Find leads that clicked a link, with no existing click follow-up."""
        with self.db_connection_factory() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT DISTINCT e.lead_id
                FROM events ev
                JOIN emails e ON ev.email_id = e.id
                WHERE ev.event_type = 'click'
                  AND e.status = 'sent'
                  AND e.lead_id IN (
                      SELECT id FROM leads
                      WHERE status IN ('emailed', 'sent')
                  )
                  AND e.lead_id NOT IN (
                      SELECT lead_id FROM emails
                      WHERE trigger_type = 'click'
                      AND status NOT IN ('rejected', 'cancelled')
                  )
                """
            )
            return [row[0] for row in cursor.fetchall()]

    def check_opens_threshold(self) -> list[int]:
        """Find leads with 3+ opens on the initial email and no reply."""
        threshold = BEHAVIOR_CONFIG["opens_threshold"]
        delay_days = BEHAVIOR_CONFIG["opens_follow_up_delay_days"]

        with self.db_connection_factory() as conn:
            cursor = conn.cursor()
            cursor.execute(
                f"""
                SELECT e.lead_id
                FROM emails e
                JOIN (
                    SELECT email_id, COUNT(*) AS open_count
                    FROM events
                    WHERE event_type = 'open'
                    GROUP BY email_id
                ) ev ON ev.email_id = e.id
                WHERE e.status = 'sent'
                  AND e.trigger_type IS NULL
                  AND ev.open_count >= ?
                  AND e.sent_at <= datetime('now', '-{delay_days} days')
                  AND e.lead_id IN (
                      SELECT id FROM leads
                      WHERE status IN ('emailed', 'sent')
                  )
                  AND e.lead_id NOT IN (
                      SELECT lead_id FROM emails
                      WHERE trigger_type = 'opens_3x'
                      AND status NOT IN ('rejected', 'cancelled')
                  )
                  AND e.lead_id NOT IN (SELECT lead_id FROM replies)
                """,
                (threshold,),
            )
            return [row[0] for row in cursor.fetchall()]

    def check_silence_7days(self) -> list[int]:
        """Find leads whose email was sent 7+ days ago with no activity."""
        silence_days = BEHAVIOR_CONFIG["silence_threshold_days"]
        max_followups = BEHAVIOR_CONFIG["max_follow_ups_per_sequence"]

        with self.db_connection_factory() as conn:
            cursor = conn.cursor()
            cursor.execute(
                f"""
                SELECT DISTINCT e.lead_id
                FROM emails e
                WHERE e.status = 'sent'
                  AND e.sent_at <= datetime('now', '-{silence_days} days')
                  AND e.lead_id IN (
                      SELECT id FROM leads
                      WHERE status IN ('emailed', 'sent')
                  )
                  AND e.lead_id NOT IN (
                      SELECT DISTINCT lead_id FROM events
                      WHERE event_type IN ('open', 'click')
                      AND occurred_at >= datetime('now', '-{silence_days} days')
                  )
                  AND e.lead_id NOT IN (SELECT lead_id FROM replies)
                  AND e.lead_id NOT IN (
                      SELECT lead_id FROM emails
                      WHERE trigger_type = 'silence_7d'
                      AND status NOT IN ('rejected', 'cancelled')
                  )
                  AND (
                      SELECT COUNT(*) FROM emails e2
                      WHERE e2.lead_id = e.lead_id
                      AND e2.trigger_type IS NOT NULL
                      AND e2.status NOT IN ('rejected', 'cancelled')
                  ) < ?
                """,
                (max_followups,),
            )
            return [row[0] for row in cursor.fetchall()]

    def check_all_triggers(self) -> dict[str, list[int]]:
        """Check all engagement triggers and create follow-up drafts."""
        triggered = {"clicks": [], "opens_3x": [], "silence_7d": []}

        for lead_id in self.check_link_clicks():
            if self.triggers.create_follow_up_email(lead_id, "click"):
                triggered["clicks"].append(lead_id)

        for lead_id in self.check_opens_threshold():
            if self.triggers.create_follow_up_email(lead_id, "opens_3x"):
                triggered["opens_3x"].append(lead_id)

        for lead_id in self.check_silence_7days():
            if self.triggers.create_follow_up_email(lead_id, "silence_7d"):
                triggered["silence_7d"].append(lead_id)

        return triggered
