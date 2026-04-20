from __future__ import annotations

from app.modules.unsubscribe_handler import UnsubscribeHandler


def process_hard_bounce_unsubscribe(
    lead_id: int,
    *,
    unsubscribe_handler: UnsubscribeHandler | None = None,
) -> bool:
    """Resolve a hard bounce by generating/executing a GDPR unsubscribe."""
    handler = unsubscribe_handler or UnsubscribeHandler()
    token = handler.generate_unsubscribe_token(lead_id)
    return handler.process_unsubscribe(token, method="hard_bounce")

