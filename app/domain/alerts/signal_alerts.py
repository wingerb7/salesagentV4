from __future__ import annotations

from typing import Any

import requests

from config import BOUNCE_RATE_THRESHOLD, SLACK_WEBHOOK_URL


def build_bounce_alert_text(rate: float, *, threshold: float = BOUNCE_RATE_THRESHOLD) -> str:
    """Build the bounce alert message text for Slack."""
    return (
        f"🚨 *SalesAgent bounce alert*: bounce rate is *{rate:.1%}* "
        f"(threshold: {threshold:.0%}). "
        "All queued sends paused automatically."
    )


def post_bounce_alert(
    rate: float,
    *,
    threshold: float = BOUNCE_RATE_THRESHOLD,
    slack_webhook_url: str = SLACK_WEBHOOK_URL,
    requests_module: Any = requests,
) -> bool:
    """Dispatch the bounce alert to Slack, if configured."""
    if not slack_webhook_url:
        return False

    try:
        requests_module.post(
            slack_webhook_url,
            json={"text": build_bounce_alert_text(rate, threshold=threshold)},
            timeout=5,
        )
        return True
    except Exception:
        return False

