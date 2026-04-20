from __future__ import annotations

from datetime import datetime

from app.core.database import get_connection
from app.domain.state_machine import set_signal_status
from app.integrations.news.google_news_rss import parse_signal_datetime


def inspect_lead_signal_link(lead_id: int) -> dict | None:
    """Return the exact signal row currently linked to a lead for qualification."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT l.id,
               l.status,
               l.signal_id,
               c.id,
               c.name,
               c.domain,
               s.signal_type,
               s.signal_score,
               s.signal_date,
               s.detected_at,
               s.status,
               s.signal_hash,
               s.signal_url,
               s.signal_summary
        FROM leads l
        JOIN companies c ON l.company_id = c.id
        LEFT JOIN signals s ON l.signal_id = s.id
        WHERE l.id = ?
        LIMIT 1
        """,
        (lead_id,),
    )
    row = cursor.fetchone()
    conn.close()
    if not row:
        return None
    return {
        "lead_id": row[0],
        "lead_status": row[1],
        "signal_id": row[2],
        "company_id": row[3],
        "company_name": row[4],
        "company_domain": row[5],
        "signal_type": row[6],
        "signal_score": row[7],
        "signal_date": row[8],
        "detected_at": row[9],
        "signal_status": row[10],
        "signal_hash": row[11],
        "signal_url": row[12],
        "signal_summary": row[13],
    }


def signal_effective_datetime(signal_date, detected_at):
    """Prefer event date; fall back to detection time when needed."""
    parsed_signal_date = parse_signal_datetime(signal_date)
    if parsed_signal_date is not None:
        return parsed_signal_date
    return parse_signal_datetime(detected_at)


def signal_is_valid_for_qualification(
    signal_type: str,
    signal_date,
    detected_at,
    *,
    tier_1_signals: dict[str, dict],
) -> bool:
    """Return True when a signal is a reasonable current qualification input."""
    effective_datetime = signal_effective_datetime(signal_date, detected_at)
    if effective_datetime is None:
        return False
    if signal_type not in tier_1_signals:
        return True
    max_age_days = tier_1_signals[signal_type]["max_age_days"]
    age_days = (datetime.now() - effective_datetime).days
    return age_days <= max_age_days


def find_fresher_signal_for_company(
    *,
    company_id: int,
    current_signal_id: int,
    current_effective_datetime: datetime,
    tier_1_signals: dict[str, dict],
) -> dict | None:
    """Return the best fresher qualification input for the same company."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT id, signal_type, signal_score, signal_date, detected_at, status
        FROM signals
        WHERE company_id = ?
          AND id != ?
          AND status IN ('new', 'linked', 'released')
        ORDER BY COALESCE(signal_score, 0) DESC, detected_at DESC, id DESC
        """,
        (company_id, current_signal_id),
    )
    rows = cursor.fetchall()
    conn.close()

    best_candidate = None
    best_sort_key = None

    for row in rows:
        candidate_id, signal_type, signal_score, signal_date, detected_at, status = row
        if not signal_is_valid_for_qualification(
            signal_type,
            signal_date,
            detected_at,
            tier_1_signals=tier_1_signals,
        ):
            continue

        effective_datetime = signal_effective_datetime(signal_date, detected_at)
        if effective_datetime is None or effective_datetime <= current_effective_datetime:
            continue

        sort_key = (
            effective_datetime,
            int(signal_score or 0),
            parse_signal_datetime(detected_at) or effective_datetime,
            candidate_id,
        )
        if best_sort_key is None or sort_key > best_sort_key:
            best_sort_key = sort_key
            best_candidate = {
                "id": candidate_id,
                "signal_type": signal_type,
                "signal_score": signal_score,
                "signal_date": signal_date,
                "detected_at": detected_at,
                "status": status,
            }

    return best_candidate


def inspect_stale_tier_1_signal_relinks(
    *,
    limit: int,
    stale_link_statuses: set[str],
    tier_1_signals: dict[str, dict],
) -> list[dict]:
    """
    Inspect pre-outreach leads linked to stale Tier 1 signals.

    Returns a conservative remediation report without mutating the DB.
    """
    conn = get_connection()
    cursor = conn.cursor()
    status_placeholders = ", ".join("?" for _ in stale_link_statuses)
    cursor.execute(
        f"""
        SELECT l.id,
               l.status,
               l.signal_id,
               l.company_id,
               s.signal_type,
               s.signal_date,
               s.detected_at
        FROM leads l
        JOIN signals s ON l.signal_id = s.id
        WHERE l.status IN ({status_placeholders})
          AND l.signal_id IS NOT NULL
        ORDER BY l.id
        LIMIT ?
        """,
        (*tuple(stale_link_statuses), limit),
    )
    lead_rows = cursor.fetchall()
    conn.close()

    report = []
    for lead_id, lead_status, signal_id, company_id, signal_type, signal_date, detected_at in lead_rows:
        del lead_status
        if signal_type not in tier_1_signals:
            continue

        current_effective_datetime = signal_effective_datetime(signal_date, detected_at)
        if current_effective_datetime is None:
            report.append(
                {
                    "lead_id": lead_id,
                    "old_signal_id": signal_id,
                    "old_signal_date": signal_date,
                    "new_signal_id": None,
                    "new_signal_date": None,
                    "relinked": False,
                    "reason": "current_signal_date_unparseable",
                }
            )
            continue

        current_max_age_days = tier_1_signals[signal_type]["max_age_days"]
        current_age_days = (datetime.now() - current_effective_datetime).days
        if current_age_days <= current_max_age_days:
            continue

        candidate = find_fresher_signal_for_company(
            company_id=company_id,
            current_signal_id=signal_id,
            current_effective_datetime=current_effective_datetime,
            tier_1_signals=tier_1_signals,
        )
        if not candidate:
            report.append(
                {
                    "lead_id": lead_id,
                    "old_signal_id": signal_id,
                    "old_signal_date": signal_date,
                    "new_signal_id": None,
                    "new_signal_date": None,
                    "relinked": False,
                    "reason": "no_fresher_valid_signal",
                }
            )
            continue

        report.append(
            {
                "lead_id": lead_id,
                "old_signal_id": signal_id,
                "old_signal_date": signal_date,
                "new_signal_id": candidate["id"],
                "new_signal_date": candidate["signal_date"],
                "relinked": False,
                "reason": "fresher_valid_signal_available",
            }
        )

    return report


def remediate_stale_tier_1_signal_relinks(
    *,
    limit: int,
    stale_link_statuses: set[str],
    tier_1_signals: dict[str, dict],
) -> list[dict]:
    """
    Re-link impacted pre-outreach leads when a clearly fresher valid signal exists.

    This is intended as a one-off conservative remediation helper.
    """
    report = inspect_stale_tier_1_signal_relinks(
        limit=limit,
        stale_link_statuses=stale_link_statuses,
        tier_1_signals=tier_1_signals,
    )
    now = datetime.now().isoformat()

    conn = get_connection()
    cursor = conn.cursor()
    status_placeholders = ", ".join("?" for _ in stale_link_statuses)

    for item in report:
        if item["reason"] != "fresher_valid_signal_available" or not item["new_signal_id"]:
            continue

        cursor.execute(
            f"""
            UPDATE leads
            SET signal_id = ?, updated_at = ?
            WHERE id = ?
              AND status IN ({status_placeholders})
            """,
            (item["new_signal_id"], now, item["lead_id"], *tuple(stale_link_statuses)),
        )
        if cursor.rowcount:
            item["relinked"] = True
            item["reason"] = "relinked_to_fresher_valid_signal"
            set_signal_status(cursor, item["new_signal_id"], "linked")
        else:
            item["reason"] = "lead_status_no_longer_target"

    conn.commit()
    conn.close()
    return report
