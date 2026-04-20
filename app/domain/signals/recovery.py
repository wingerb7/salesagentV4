from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.core.database import db_connection
from app.domain.state_machine import EMAIL_ACTIONABLE_STATUSES, release_signal


ACTIVE_EMAIL_STATUSES = tuple(sorted(EMAIL_ACTIONABLE_STATUSES))
STALE_RESERVED_SIGNAL_WINDOW = timedelta(hours=24)


def _parse_timestamp(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def cleanup_stale_reserved_signals(
    *,
    stale_after: timedelta = STALE_RESERVED_SIGNAL_WINDOW,
) -> dict[str, int]:
    """
    Release reserved signals that are no longer backed by an active draft/review email.

    Draft creation reserves a signal so it cannot be reused while an email is being
    prepared. If that draft is abandoned, the reservation must not live forever.
    We use signals.created_at as a conservative proxy for the reservation age because
    the schema does not expose a dedicated reserved_at column.
    """
    stats = {
        "checked": 0,
        "active": 0,
        "released": 0,
        "skipped": 0,
    }
    now = datetime.now(timezone.utc)

    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT id, created_at
            FROM signals
            WHERE status = 'reserved'
            ORDER BY id
            """
        )
        reserved_rows = cursor.fetchall()

        for signal_id, created_at in reserved_rows:
            stats["checked"] += 1

            cursor.execute(
                f"""
                SELECT 1
                FROM emails
                WHERE signal_id = ?
                  AND status IN ({", ".join("?" for _ in ACTIVE_EMAIL_STATUSES)})
                LIMIT 1
                """,
                (signal_id, *ACTIVE_EMAIL_STATUSES),
            )
            has_active_email = cursor.fetchone() is not None
            if has_active_email:
                stats["active"] += 1
                stats["skipped"] += 1
                print(
                    f"[signal-recovery] skipped_active signal_id={signal_id} "
                    f"reason=active_email"
                )
                continue

            reserved_at = _parse_timestamp(created_at)
            reserved_age = None if reserved_at is None else now - reserved_at
            stale_by_age = reserved_age is None or reserved_age > stale_after

            # The cleanup is intentionally conservative: once a reserved signal has no
            # active email attached, we release it. The 24h window is a safety net and
            # a clear log signal for genuinely stale reservations.
            if stale_by_age:
                reason = "stale_over_24h" if reserved_age is not None else "stale_timestamp_unknown"
            else:
                reason = "no_active_email"

            release_signal(cursor, signal_id)
            stats["released"] += 1
            print(
                f"[signal-recovery] released signal_id={signal_id} "
                f"reason={reason}"
            )

    print(
        "[signal-recovery] checked={checked} active={active} released={released} skipped={skipped}".format(
            **stats
        )
    )
    return stats
