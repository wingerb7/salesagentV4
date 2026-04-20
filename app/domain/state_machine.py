from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Mapping


@dataclass(frozen=True, slots=True)
class EntityStateDefinition:
    entity: str
    statuses: frozenset[str]
    allowed_transitions: Mapping[str, frozenset[str]]
    terminal_states: frozenset[str]
    recovery_states: frozenset[str]


LEAD_STATUSES = frozenset(
    {
        "contact_found",
        "signal_ready",
        "draft_created",
        "pending_review",
        "approved",
        "emailed",
        "sent",
        "in_conversation",
        "interested",
        "replied",
        "not_now",
        "wrong_person",
        "closed_no_reply",
        "closed_rejected",
        "unsubscribed",
        "dormant",
        "paused",
        "archived",
    }
)

LEAD_ACTIVE_OUTREACH_STATUSES = frozenset(
    {
        "signal_ready",
        "draft_created",
        "pending_review",
        "approved",
        "emailed",
        "sent",
        "in_conversation",
        "interested",
        "replied",
        "not_now",
        "wrong_person",
    }
)

LEAD_FOLLOW_UP_ELIGIBLE_STATUSES = frozenset({"emailed", "sent"})

LEAD_POST_SEND_STATUSES = frozenset(
    {
        "emailed",
        "sent",
        "in_conversation",
        "interested",
        "replied",
        "not_now",
        "wrong_person",
        "closed_no_reply",
        "closed_rejected",
        "unsubscribed",
        "archived",
    }
)

LEAD_TERMINAL_STATUSES = frozenset(
    {
        "closed_no_reply",
        "closed_rejected",
        "unsubscribed",
        "archived",
    }
)

LEAD_RECOVERY_STATUSES = frozenset(
    {
        "contact_found",
        "signal_ready",
        "draft_created",
        "pending_review",
        "approved",
        "dormant",
        "paused",
    }
)

LEAD_ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "contact_found": frozenset(
        {
            "signal_ready",
            "dormant",
            "paused",
            "closed_no_reply",
            "closed_rejected",
            "unsubscribed",
            "archived",
        }
    ),
    "signal_ready": frozenset(
        {
            "draft_created",
            "emailed",
            "dormant",
            "paused",
            "closed_no_reply",
            "closed_rejected",
            "unsubscribed",
            "archived",
        }
    ),
    "draft_created": frozenset(
        {
            "pending_review",
            "approved",
            "signal_ready",
            "dormant",
            "paused",
            "closed_no_reply",
            "closed_rejected",
            "unsubscribed",
            "archived",
        }
    ),
    "pending_review": frozenset(
        {
            "approved",
            "emailed",
            "signal_ready",
            "dormant",
            "paused",
            "closed_no_reply",
            "closed_rejected",
            "unsubscribed",
            "archived",
        }
    ),
    "approved": frozenset(
        {
            "emailed",
            "pending_review",
            "signal_ready",
            "dormant",
            "paused",
            "closed_no_reply",
            "closed_rejected",
            "unsubscribed",
            "archived",
        }
    ),
    "emailed": frozenset(
        {
            "in_conversation",
            "interested",
            "closed_no_reply",
            "closed_rejected",
            "unsubscribed",
            "archived",
        }
    ),
    "sent": frozenset(
        {
            "in_conversation",
            "interested",
            "closed_no_reply",
            "closed_rejected",
            "unsubscribed",
            "archived",
        }
    ),
    "in_conversation": frozenset(
        {
            "interested",
            "not_now",
            "wrong_person",
            "closed_no_reply",
            "closed_rejected",
            "unsubscribed",
            "archived",
        }
    ),
    "interested": frozenset(
        {
            "in_conversation",
            "closed_no_reply",
            "closed_rejected",
            "unsubscribed",
            "archived",
        }
    ),
    "replied": frozenset(
        {
            "in_conversation",
            "interested",
            "not_now",
            "wrong_person",
            "closed_no_reply",
            "closed_rejected",
            "unsubscribed",
            "archived",
        }
    ),
    "not_now": frozenset({"paused", "contact_found", "signal_ready", "archived"}),
    "wrong_person": frozenset({"contact_found", "signal_ready", "archived"}),
    "closed_no_reply": frozenset({"contact_found", "signal_ready", "archived"}),
    "closed_rejected": frozenset({"contact_found", "signal_ready", "archived"}),
    "unsubscribed": frozenset({"archived"}),
    "dormant": frozenset({"contact_found", "signal_ready", "paused", "archived"}),
    "paused": frozenset({"contact_found", "signal_ready", "dormant", "archived"}),
    "archived": frozenset(),
}

LEAD_STATE = EntityStateDefinition(
    entity="lead",
    statuses=LEAD_STATUSES,
    allowed_transitions=LEAD_ALLOWED_TRANSITIONS,
    terminal_states=LEAD_TERMINAL_STATUSES,
    recovery_states=LEAD_RECOVERY_STATUSES,
)

SIGNAL_STATUSES = frozenset(
    {
        "new",
        "linked",
        "reserved",
        "used",
        "released",
        "expired",
        "rejected",
    }
)

SIGNAL_AVAILABLE_STATUSES = frozenset({"new", "linked", "released"})

SIGNAL_TERMINAL_STATUSES = frozenset({"used", "expired", "rejected"})

SIGNAL_RECOVERY_STATUSES = frozenset({"new", "linked", "reserved", "released"})

SIGNAL_ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "new": frozenset({"linked", "reserved", "used", "rejected", "expired", "released"}),
    "linked": frozenset({"reserved", "used", "released", "rejected", "expired"}),
    "reserved": frozenset({"used", "released", "expired", "rejected"}),
    "used": frozenset({"expired"}),
    "released": frozenset({"linked", "reserved", "expired"}),
    "rejected": frozenset({"expired"}),
    "expired": frozenset(),
}

SIGNAL_STATE = EntityStateDefinition(
    entity="signal",
    statuses=SIGNAL_STATUSES,
    allowed_transitions=SIGNAL_ALLOWED_TRANSITIONS,
    terminal_states=SIGNAL_TERMINAL_STATUSES,
    recovery_states=SIGNAL_RECOVERY_STATUSES,
)

EMAIL_STATUSES = frozenset(
    {
        "draft",
        "pending_review",
        "approved",
        "scheduled",
        "queued",
        "sent",
        "rejected",
        "failed",
        "cancelled",
        "paused",
    }
)

EMAIL_ACTIONABLE_STATUSES = frozenset({"draft", "pending_review", "approved", "scheduled", "queued"})

EMAIL_TERMINAL_STATUSES = frozenset({"sent", "rejected", "failed", "cancelled"})

EMAIL_RECOVERY_STATUSES = frozenset({"draft", "pending_review", "approved", "scheduled", "queued", "paused"})

EMAIL_ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "draft": frozenset({"pending_review", "approved", "scheduled", "queued", "rejected", "failed", "cancelled"}),
    "pending_review": frozenset({"approved", "rejected", "failed", "cancelled", "scheduled", "queued"}),
    "approved": frozenset({"scheduled", "queued", "sent", "rejected", "failed", "cancelled"}),
    "scheduled": frozenset({"queued", "sent", "failed", "cancelled", "paused"}),
    "queued": frozenset({"sent", "failed", "cancelled", "paused"}),
    "sent": frozenset(),
    "rejected": frozenset(),
    "failed": frozenset({"queued", "scheduled", "draft"}),
    "cancelled": frozenset(),
    "paused": frozenset({"queued", "scheduled", "draft", "cancelled"}),
}

EMAIL_STATE = EntityStateDefinition(
    entity="email",
    statuses=EMAIL_STATUSES,
    allowed_transitions=EMAIL_ALLOWED_TRANSITIONS,
    terminal_states=EMAIL_TERMINAL_STATUSES,
    recovery_states=EMAIL_RECOVERY_STATUSES,
)

ENTITY_STATE_DEFINITIONS = {
    "lead": LEAD_STATE,
    "signal": SIGNAL_STATE,
    "email": EMAIL_STATE,
}


def _normalize_status(value: object) -> str:
    return str(value or "").strip().lower()


def get_entity_definition(entity: str) -> EntityStateDefinition:
    key = _normalize_status(entity)
    if key not in ENTITY_STATE_DEFINITIONS:
        raise KeyError(f"Unknown entity state machine: {entity!r}")
    return ENTITY_STATE_DEFINITIONS[key]


def allowed_statuses(entity: str) -> frozenset[str]:
    return get_entity_definition(entity).statuses


def is_terminal(entity: str, status: object) -> bool:
    definition = get_entity_definition(entity)
    return _normalize_status(status) in definition.terminal_states


def is_recovery_state(entity: str, status: object) -> bool:
    definition = get_entity_definition(entity)
    return _normalize_status(status) in definition.recovery_states


def is_post_send_lead_status(status: object) -> bool:
    return _normalize_status(status) in LEAD_POST_SEND_STATUSES


def can_transition(entity: str, from_status: object, to_status: object) -> bool:
    definition = get_entity_definition(entity)
    current = _normalize_status(from_status)
    target = _normalize_status(to_status)
    if not current or not target:
        return False
    if current == target:
        return True
    if current not in definition.statuses or target not in definition.statuses:
        return False
    allowed = definition.allowed_transitions.get(current, frozenset())
    return target in allowed


def assert_valid_transition(entity: str, from_status: object, to_status: object) -> None:
    if can_transition(entity, from_status, to_status):
        return
    raise ValueError(
        f"Invalid {entity} status transition: {from_status!r} -> {to_status!r}"
    )


def transition_entity(
    cursor,
    *,
    entity: str,
    table: str,
    entity_id: int,
    to_status: str,
    status_column: str = "status",
    updated_at_column: str | None = "updated_at",
    extra_updates: Mapping[str, object] | None = None,
    allow_same_status: bool = True,
) -> str:
    """
    Transition a row to a new status after validating the state machine.
    Returns the previous status.
    """
    cursor.execute(
        f"SELECT {status_column} FROM {table} WHERE id = ?",
        (entity_id,),
    )
    row = cursor.fetchone()
    if not row:
        raise ValueError(f"{entity} {entity_id} not found")

    from_status = _normalize_status(row[0])
    target_status = _normalize_status(to_status)
    if not allow_same_status and from_status == target_status:
        raise ValueError(f"{entity} {entity_id} already in status {target_status!r}")
    assert_valid_transition(entity, from_status, target_status)

    updates = [f"{status_column} = ?"]
    params: list[object] = [target_status]

    if updated_at_column:
        updates.append(f"{updated_at_column} = ?")
        params.append(datetime.now().isoformat())

    if extra_updates:
        for column, value in extra_updates.items():
            updates.append(f"{column} = ?")
            params.append(value)

    params.append(entity_id)
    cursor.execute(
        f"UPDATE {table} SET {', '.join(updates)} WHERE id = ?",
        params,
    )
    return from_status


def set_lead_status(cursor, lead_id: int, to_status: str, *, extra_updates: Mapping[str, object] | None = None) -> str:
    return transition_entity(
        cursor,
        entity="lead",
        table="leads",
        entity_id=lead_id,
        to_status=to_status,
        extra_updates=extra_updates,
    )


def set_signal_status(
    cursor,
    signal_id: int,
    to_status: str,
    *,
    used_in_email_id: int | None | object = None,
    meta: str | None = None,
) -> str:
    updates: dict[str, object] = {}
    if used_in_email_id is not None or to_status in {"linked", "reserved", "released", "used", "rejected", "expired"}:
        updates["used_in_email_id"] = used_in_email_id
    if meta is not None:
        updates["meta"] = meta
    return transition_entity(
        cursor,
        entity="signal",
        table="signals",
        entity_id=signal_id,
        to_status=to_status,
        updated_at_column=None,
        extra_updates=updates or None,
    )


def set_email_status(cursor, email_id: int, to_status: str, *, extra_updates: Mapping[str, object] | None = None) -> str:
    return transition_entity(
        cursor,
        entity="email",
        table="emails",
        entity_id=email_id,
        to_status=to_status,
        extra_updates=extra_updates,
    )


def reserve_signal(cursor, signal_id: int) -> str:
    return set_signal_status(cursor, signal_id, "reserved", used_in_email_id=None)


def release_signal(cursor, signal_id: int) -> str:
    return set_signal_status(cursor, signal_id, "released", used_in_email_id=None)


def use_signal(cursor, signal_id: int, *, email_id: int) -> str:
    return set_signal_status(cursor, signal_id, "used", used_in_email_id=email_id)


def reject_signal(cursor, signal_id: int, *, reason: str = "") -> str:
    return set_signal_status(cursor, signal_id, "rejected", used_in_email_id=None, meta=reason or None)
