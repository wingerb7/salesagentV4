from __future__ import annotations


class BounceMonitor:
    """Bounce-rate monitoring and pause enforcement checks."""

    def __init__(self, *, db_connection_factory, threshold: float = 0.05):
        self.db_connection_factory = db_connection_factory
        self.threshold = threshold

    def check_bounce_rate(self) -> bool:
        """
        Check if bounce rate exceeds threshold.

        Returns:
            True if bounce rate > threshold (pause sending)
        """
        with self.db_connection_factory() as conn:
            cursor = conn.cursor()

            cursor.execute(
                """
                SELECT COUNT(*) FROM emails
                WHERE sent_at >= datetime('now', '-7 days')
                AND status = 'sent'
                """
            )
            total_sent = cursor.fetchone()[0]

            if total_sent == 0:
                return False

            cursor.execute(
                """
                SELECT COUNT(*) FROM events
                WHERE event_type = 'bounce'
                AND occurred_at >= datetime('now', '-7 days')
                """
            )
            bounces = cursor.fetchone()[0]

            bounce_rate = bounces / total_sent if total_sent > 0 else 0
            return bounce_rate > self.threshold
