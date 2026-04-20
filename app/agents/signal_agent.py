"""
SalesAgent V4 — Signal Agent

Thin runtime facade for engagement-trigger processing, bounce handling, and
pause enforcement.
"""

import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from config import BOUNCE_RATE_THRESHOLD, SOFT_BOUNCE_RETRY_LIMIT
from app.domain.alerts import signal_alerts
from app.domain.email.bounce_actions import BounceActionService
from app.workflows.signal_actions.trigger_runner import SignalTriggerRunner


class SignalAgent:
    """Tracks engagement events and triggers follow-ups."""

    def __init__(
        self,
        *,
        trigger_runner: SignalTriggerRunner | None = None,
        bounce_actions: BounceActionService | None = None,
    ):
        self.trigger_runner = trigger_runner or SignalTriggerRunner()
        self.bounce_actions = bounce_actions or BounceActionService(
            soft_bounce_retry_limit=SOFT_BOUNCE_RETRY_LIMIT,
            bounce_rate_threshold=BOUNCE_RATE_THRESHOLD,
        )
        self.triggers = self.trigger_runner.triggers
        self.unsubscribe = self.bounce_actions.unsubscribe_handler
        self.stats = {
            "clicks_found": 0,
            "opens_threshold_reached": 0,
            "silence_found": 0,
            "hard_bounces": 0,
            "soft_bounces_archived": 0,
            "follow_ups_created": 0,
        }

    def check_link_clicks(self) -> list[int]:
        return self.trigger_runner.check_link_clicks()

    def check_opens_threshold(self) -> list[int]:
        return self.trigger_runner.check_opens_threshold()

    def check_silence_7days(self) -> list[int]:
        return self.trigger_runner.check_silence_7days()

    def check_bounces(self):
        bounce_stats = self.bounce_actions.check_bounces()
        self.stats["hard_bounces"] += bounce_stats["hard_bounces"]
        self.stats["soft_bounces_archived"] += bounce_stats["soft_bounces_archived"]

    def _check_global_bounce_rate(self) -> bool:
        return self.bounce_actions.check_global_bounce_rate()

    def _post_bounce_alert(self, rate: float):
        return signal_alerts.post_bounce_alert(rate, threshold=BOUNCE_RATE_THRESHOLD)

    def _pause_queued_emails(self) -> int:
        return self.bounce_actions.pause_queued_emails()

    def check_all_triggers(self) -> dict[str, list[int]]:
        triggered = self.trigger_runner.check_all_triggers()
        self.stats["clicks_found"] += len(triggered["clicks"])
        self.stats["opens_threshold_reached"] += len(triggered["opens_3x"])
        self.stats["silence_found"] += len(triggered["silence_7d"])
        self.stats["follow_ups_created"] += (
            len(triggered["clicks"]) + len(triggered["opens_3x"]) + len(triggered["silence_7d"])
        )
        return triggered

    def run(self):
        """Execute full engagement tracking run."""
        print("\n🔔 Signal Agent — Engagement Tracker")

        if self._check_global_bounce_rate():
            self._pause_queued_emails()

        print("  Checking bounces...")
        self.check_bounces()

        print("  Checking engagement triggers...")
        self.check_all_triggers()

        print("\n📊 Signal Agent Statistics:")
        print(f"  ✓ Click follow-ups: {self.stats['clicks_found']}")
        print(f"  ✓ 3x open follow-ups: {self.stats['opens_threshold_reached']}")
        print(f"  ✓ Silence breakups: {self.stats['silence_found']}")
        print(f"  ✓ Hard bounces unsubscribed: {self.stats['hard_bounces']}")
        print(f"  ✓ Soft bounces archived: {self.stats['soft_bounces_archived']}")
        print(f"  ✓ Total follow-ups created: {self.stats['follow_ups_created']}")
        print("✅ Signal Agent complete\n")


if __name__ == "__main__":
    agent = SignalAgent()
    agent.run()
