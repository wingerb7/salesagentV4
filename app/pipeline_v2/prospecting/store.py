"""
Persistence and backlog interaction for prospecting_v2.

Only explicit, minimal APIs:
  - load known company identifiers (for dedupe)
  - weekly prospect count (for cap enforcement)
  - persist an accepted candidate to companies table
  - upsert / update candidates in the backlog queue
  - load backlog candidates eligible for enrichment

No business logic here — just reads and writes.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Optional

from app.core.database import get_connection
from app.pipeline_v2.prospecting.field_extractors import (
    normalize_company_domain,
    normalize_company_name,
)
from app.pipeline_v2.common.models import Candidate

# Backlog statuses that are eligible for a second enrichment pass
_BACKLOG_ENRICH_STATUSES = ("discovered", "deferred_segment_mix")


def _default_page_history() -> dict[str, Any]:
    return {
        "pages": {},
        "pages_seen": [],
        "deep_jump_no_result_streak": 0,
        "weak_variant_runs": 0,
        "suppressed_reason": "",
        "last_page_plan": {},
    }


def _default_bucket_history() -> dict[str, Any]:
    return {}


def _parse_json_object(value: object, fallback: dict[str, Any]) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if value is None or value == "":
        return dict(fallback)
    try:
        parsed = json.loads(str(value))
    except (TypeError, ValueError, json.JSONDecodeError):
        return dict(fallback)
    if isinstance(parsed, dict):
        return dict(parsed)
    return dict(fallback)


def _parse_json_list(value: object, fallback: list[Any]) -> list[Any]:
    if isinstance(value, list):
        return list(value)
    if value is None or value == "":
        return list(fallback)
    try:
        parsed = json.loads(str(value))
    except (TypeError, ValueError, json.JSONDecodeError):
        return list(fallback)
    if isinstance(parsed, list):
        return list(parsed)
    return list(fallback)


def _normalize_page_history_from_row(
    page_history_json: object,
    bucket_history_json: object,
) -> dict[str, Any]:
    page_history = _parse_json_object(page_history_json, _default_page_history())
    bucket_history = _parse_json_object(bucket_history_json, _default_bucket_history())
    page_history.setdefault("pages", {})
    page_history.setdefault("pages_seen", [])
    page_history.setdefault("deep_jump_no_result_streak", 0)
    page_history.setdefault("weak_variant_runs", 0)
    page_history.setdefault("suppressed_reason", "")
    page_history.setdefault("last_page_plan", {})
    page_history["pages"] = _parse_json_object(page_history.get("pages", {}), {})
    page_history["pages_seen"] = _parse_json_list(page_history.get("pages_seen", []), [])
    page_history["deep_jump_no_result_streak"] = int(page_history.get("deep_jump_no_result_streak", 0) or 0)
    page_history["weak_variant_runs"] = int(page_history.get("weak_variant_runs", 0) or 0)
    page_history["suppressed_reason"] = str(page_history.get("suppressed_reason", "") or "")
    if not isinstance(page_history.get("last_page_plan"), dict):
        page_history["last_page_plan"] = {}
    return {
        "page_history": page_history,
        "bucket_history": bucket_history,
    }


def _page_history_page_entry(
    *,
    query_variant: str,
    page: int,
    raw_results: int,
    duplicates: int,
    shortlisted: int,
    accepted: int,
    duplicate_ratio: float,
    run_id: str,
    page_bucket: str,
    decision: str,
    target_page: Optional[int],
    reason: str,
    current_page_was_deep_jump: bool,
) -> dict[str, Any]:
    return {
        "query_variant": query_variant,
        "page": int(page),
        "raw_results_total": int(raw_results),
        "duplicates_total": int(duplicates),
        "shortlisted_total": int(shortlisted),
        "accepted_total": int(accepted),
        "duplicate_ratio": float(duplicate_ratio),
        "runs": 1,
        "no_result_count": 1 if int(raw_results) <= 0 else 0,
        "last_run_id": run_id,
        "page_bucket": page_bucket,
        "last_page_decision": decision,
        "last_target_page": int(target_page) if target_page is not None else None,
        "last_reason": reason,
        "last_deep_jump": bool(current_page_was_deep_jump),
    }


def _bucket_history_entry(
    *,
    raw_results: int,
    duplicates: int,
    shortlisted: int,
    accepted: int,
    duplicate_ratio: float,
    run_id: str,
    page: int,
    decision: str,
    target_page: Optional[int],
    reason: str,
) -> dict[str, Any]:
    return {
        "runs": 1,
        "raw_results_total": int(raw_results),
        "duplicates_total": int(duplicates),
        "shortlisted_total": int(shortlisted),
        "accepted_total": int(accepted),
        "no_result_count": 1 if int(raw_results) <= 0 else 0,
        "duplicate_ratio_total": float(duplicate_ratio),
        "last_run_id": run_id,
        "last_page": int(page),
        "last_page_decision": decision,
        "last_target_page": int(target_page) if target_page is not None else None,
        "last_reason": reason,
    }


def _merge_counts(current: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    merged = dict(current)
    merged["runs"] = int(merged.get("runs", 0) or 0) + 1
    for field in ("raw_results_total", "duplicates_total", "shortlisted_total", "accepted_total"):
        merged[field] = int(merged.get(field, 0) or 0) + int(incoming.get(field, 0) or 0)
    merged["no_result_count"] = int(merged.get("no_result_count", 0) or 0) + int(incoming.get("no_result_count", 0) or 0)
    existing_ratio = float(merged.get("duplicate_ratio_total", 0.0) or 0.0)
    incoming_ratio = float(incoming.get("duplicate_ratio_total", 0.0) or 0.0)
    merged["duplicate_ratio_total"] = existing_ratio + incoming_ratio
    merged["last_run_id"] = incoming.get("last_run_id", merged.get("last_run_id", ""))
    merged["last_page"] = incoming.get("last_page", merged.get("last_page"))
    merged["last_page_decision"] = incoming.get("last_page_decision", merged.get("last_page_decision", ""))
    merged["last_target_page"] = incoming.get("last_target_page", merged.get("last_target_page"))
    merged["last_reason"] = incoming.get("last_reason", merged.get("last_reason", ""))
    return merged


def _merge_page_history(
    page_history: dict[str, Any],
    bucket_history: dict[str, Any],
    *,
    page_observation: dict[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    page_history = _parse_json_object(page_history, _default_page_history())
    bucket_history = _parse_json_object(bucket_history, _default_bucket_history())
    page_history["pages"] = _parse_json_object(page_history.get("pages", {}), {})
    page_history["pages_seen"] = _parse_json_list(page_history.get("pages_seen", []), [])

    if not page_observation:
        return page_history, bucket_history

    page = int(page_observation.get("page", 0) or 0)
    bucket = str(page_observation.get("page_bucket", "") or "").strip()
    page_key = str(page)
    pages = page_history.setdefault("pages", {})
    existing_page = pages.get(page_key) or {}
    page_entry = _page_history_page_entry(
        query_variant=str(page_observation.get("query_variant", "") or ""),
        page=page,
        raw_results=int(page_observation.get("raw_results", 0) or 0),
        duplicates=int(page_observation.get("duplicates", 0) or 0),
        shortlisted=int(page_observation.get("shortlisted", 0) or 0),
        accepted=int(page_observation.get("accepted", 0) or 0),
        duplicate_ratio=float(page_observation.get("duplicate_ratio", 0.0) or 0.0),
        run_id=str(page_observation.get("run_id", "") or ""),
        page_bucket=bucket,
        decision=str(page_observation.get("decision", "") or ""),
        target_page=page_observation.get("target_page"),
        reason=str(page_observation.get("reason", "") or ""),
        current_page_was_deep_jump=bool(page_observation.get("current_page_was_deep_jump", False)),
    )
    pages[page_key] = _merge_counts(existing_page, page_entry)

    seen_pages = {int(item) for item in page_history.get("pages_seen", []) if str(item).strip() != ""}
    seen_pages.add(page)
    page_history["pages_seen"] = sorted(seen_pages)

    if bucket:
        existing_bucket = bucket_history.get(bucket) or {}
        bucket_history[bucket] = _merge_counts(existing_bucket, _bucket_history_entry(
            raw_results=int(page_observation.get("raw_results", 0) or 0),
            duplicates=int(page_observation.get("duplicates", 0) or 0),
            shortlisted=int(page_observation.get("shortlisted", 0) or 0),
            accepted=int(page_observation.get("accepted", 0) or 0),
            duplicate_ratio=float(page_observation.get("duplicate_ratio", 0.0) or 0.0),
            run_id=str(page_observation.get("run_id", "") or ""),
            page=page,
            decision=str(page_observation.get("decision", "") or ""),
            target_page=page_observation.get("target_page"),
            reason=str(page_observation.get("reason", "") or ""),
        ))

    current_streak = int(page_history.get("deep_jump_no_result_streak", 0) or 0)
    if bool(page_observation.get("current_page_was_deep_jump", False)) and int(page_observation.get("raw_results", 0) or 0) <= 0:
        page_history["deep_jump_no_result_streak"] = current_streak + 1
    elif int(page_observation.get("raw_results", 0) or 0) > 0:
        page_history["deep_jump_no_result_streak"] = 0

    if int(page_observation.get("raw_results", 0) or 0) <= 0 and int(page_observation.get("accepted", 0) or 0) <= 0 and int(page_observation.get("shortlisted", 0) or 0) <= 0:
        page_history["weak_variant_runs"] = int(page_history.get("weak_variant_runs", 0) or 0) + 1

    page_history["last_page_plan"] = {
        "decision": str(page_observation.get("decision", "") or ""),
        "target_page": page_observation.get("target_page"),
        "bucket": bucket,
        "reason": str(page_observation.get("reason", "") or ""),
        "duplicate_ratio": float(page_observation.get("duplicate_ratio", 0.0) or 0.0),
        "current_page": page,
        "run_id": str(page_observation.get("run_id", "") or ""),
        "deep_exploration_triggered": bool(page_observation.get("deep_exploration_triggered", False)),
    }
    page_history["suppressed_reason"] = str(page_observation.get("suppressed_reason", page_history.get("suppressed_reason", "")) or "")
    return page_history, bucket_history


def load_known_domains_and_names() -> tuple[set[str], set[str]]:
    """Load normalized domains and names of all known companies for dedupe."""
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT domain, name FROM companies")
    rows = cur.fetchall()
    conn.close()
    domains = {normalize_company_domain(r[0] or "") for r in rows if normalize_company_domain(r[0] or "")}
    names = {normalize_company_name(r[1] or "") for r in rows if normalize_company_name(r[1] or "")}
    return domains, names


def weekly_prospect_count() -> int:
    """Count qualified companies added by prospecting in the last 7 days."""
    since = (date.today() - timedelta(days=7)).isoformat()
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        """SELECT COUNT(*) FROM companies
           WHERE status = 'qualified'
             AND lookalike_score IS NOT NULL
             AND created_at >= ?""",
        (since,),
    )
    count = cur.fetchone()[0]
    conn.close()
    return count


def count_signal_ready_leads() -> int:
    """Count actionable signal-ready leads that have no email history yet."""
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT COUNT(*)
        FROM leads l
        WHERE l.status = 'signal_ready'
          AND NOT EXISTS (
                SELECT 1
                FROM emails e
                WHERE e.lead_id = l.id
            )
        """
    )
    count = cur.fetchone()[0]
    conn.close()
    return int(count or 0)


def get_signal_ready_inventory() -> dict[str, int]:
    """
    Return signal-ready inventory counts for prospecting stop decisions.

    This distinguishes truly actionable leads from rows that are already
    associated with email history.
    """
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT
            COUNT(*) AS raw_signal_ready_count,
            SUM(
                CASE
                    WHEN EXISTS (
                        SELECT 1
                        FROM emails e
                        WHERE e.lead_id = l.id
                    )
                    THEN 1 ELSE 0
                END
            ) AS signal_ready_with_email_count,
            SUM(
                CASE
                    WHEN EXISTS (
                        SELECT 1
                        FROM emails e
                        WHERE e.lead_id = l.id
                          AND e.sent_at IS NOT NULL
                    )
                    THEN 1 ELSE 0
                END
            ) AS signal_ready_with_sent_email_count,
            SUM(
                CASE
                    WHEN NOT EXISTS (
                        SELECT 1
                        FROM emails e
                        WHERE e.lead_id = l.id
                    )
                    THEN 1 ELSE 0
                END
            ) AS actionable_unsent_count
        FROM leads l
        WHERE l.status = 'signal_ready'
        """
    )
    row = cur.fetchone() or (0, 0, 0, 0)
    conn.close()
    return {
        "raw_signal_ready_count": int(row[0] or 0),
        "signal_ready_with_email_count": int(row[1] or 0),
        "signal_ready_with_sent_email_count": int(row[2] or 0),
        "actionable_unsent_count": int(row[3] or 0),
    }


def get_prospecting_page_cursor(query_variant: str) -> int:
    """Return the last processed page for a query variant, or -1 if missing."""
    query_variant = (query_variant or "").strip()
    if not query_variant:
        return -1

    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        "SELECT last_page FROM prospecting_page_cursor WHERE query_variant = ?",
        (query_variant,),
    )
    row = cur.fetchone()
    conn.close()
    if not row:
        return -1
    try:
        return int(row[0])
    except (TypeError, ValueError):
        return -1


def _default_query_variant_stats(query_variant: str) -> dict[str, object]:
    page_history = _default_page_history()
    return {
        "query_variant": query_variant,
        "times_run": 0,
        "raw_results_total": 0,
        "shortlisted_total": 0,
        "accepted_total": 0,
        "duplicates_total": 0,
        "page_history": page_history,
        "bucket_history": _default_bucket_history(),
        "last_seen_run_id": "",
        "last_seen_at": "",
    }


def get_query_variant_stats(query_variant: str) -> dict[str, object]:
    """Return cumulative performance stats for a query variant."""
    query_variant = (query_variant or "").strip()
    if not query_variant:
        return _default_query_variant_stats("")

    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT
            times_run,
            raw_results_total,
            shortlisted_total,
            accepted_total,
            duplicates_total,
            page_history_json,
            bucket_history_json,
            last_seen_run_id,
            last_seen_at
        FROM prospecting_query_variant_stats
        WHERE query_variant = ?
        """,
        (query_variant,),
    )
    row = cur.fetchone()
    conn.close()
    if not row:
        return _default_query_variant_stats(query_variant)
    histories = _normalize_page_history_from_row(row[5], row[6])
    return {
        "query_variant": query_variant,
        "times_run": int(row[0] or 0),
        "raw_results_total": int(row[1] or 0),
        "shortlisted_total": int(row[2] or 0),
        "accepted_total": int(row[3] or 0),
        "duplicates_total": int(row[4] or 0),
        "page_history": histories["page_history"],
        "bucket_history": histories["bucket_history"],
        "last_seen_run_id": row[7] or "",
        "last_seen_at": row[8] or "",
    }


def get_query_variant_stats_map(query_variants: Iterable[str]) -> dict[str, dict[str, object]]:
    """Load performance stats for multiple query variants."""
    labels = [str(label).strip() for label in query_variants if str(label).strip()]
    if not labels:
        return {}

    conn = get_connection()
    cur = conn.cursor()
    placeholders = ", ".join("?" for _ in labels)
    cur.execute(
        f"""
        SELECT
            query_variant,
            times_run,
            raw_results_total,
            shortlisted_total,
            accepted_total,
            duplicates_total,
            page_history_json,
            bucket_history_json,
            last_seen_run_id,
            last_seen_at
        FROM prospecting_query_variant_stats
        WHERE query_variant IN ({placeholders})
        """,
        tuple(labels),
    )
    rows = cur.fetchall()
    conn.close()
    by_label = {row[0]: row for row in rows}
    stats_map: dict[str, dict[str, object]] = {}
    for label in labels:
        row = by_label.get(label)
        if not row:
            stats_map[label] = _default_query_variant_stats(label)
            continue
        histories = _normalize_page_history_from_row(row[6], row[7])
        stats_map[label] = {
            "query_variant": label,
            "times_run": int(row[1] or 0),
            "raw_results_total": int(row[2] or 0),
            "shortlisted_total": int(row[3] or 0),
            "accepted_total": int(row[4] or 0),
            "duplicates_total": int(row[5] or 0),
            "page_history": histories["page_history"],
            "bucket_history": histories["bucket_history"],
            "last_seen_run_id": row[8] or "",
            "last_seen_at": row[9] or "",
        }
    return stats_map


def upsert_query_variant_stats(
    query_variant: str,
    *,
    run_id: str,
    raw_results_total: int = 0,
    shortlisted_total: int = 0,
    accepted_total: int = 0,
    duplicates_total: int = 0,
    page_observation: dict[str, object] | None = None,
) -> None:
    """Persist cumulative performance stats for a query variant."""
    query_variant = (query_variant or "").strip()
    if not query_variant:
        return

    current_stats = get_query_variant_stats(query_variant)
    merged_page_history = dict(current_stats.get("page_history") or _default_page_history())
    merged_bucket_history = dict(current_stats.get("bucket_history") or _default_bucket_history())
    merged_page_history, merged_bucket_history = _merge_page_history(
        merged_page_history,
        merged_bucket_history,
        page_observation=page_observation,
    )

    conn = get_connection()
    conn.execute(
        """
        INSERT INTO prospecting_query_variant_stats (
            query_variant,
            times_run,
            raw_results_total,
            shortlisted_total,
            accepted_total,
            duplicates_total,
            page_history_json,
            bucket_history_json,
            last_seen_run_id,
            last_seen_at,
            updated_at
        )
        VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))
        ON CONFLICT(query_variant) DO UPDATE SET
            times_run = times_run + 1,
            raw_results_total = raw_results_total + excluded.raw_results_total,
            shortlisted_total = shortlisted_total + excluded.shortlisted_total,
            accepted_total = accepted_total + excluded.accepted_total,
            duplicates_total = duplicates_total + excluded.duplicates_total,
            page_history_json = excluded.page_history_json,
            bucket_history_json = excluded.bucket_history_json,
            last_seen_run_id = excluded.last_seen_run_id,
            last_seen_at = excluded.last_seen_at,
            updated_at = excluded.updated_at
        """,
        (
            query_variant,
            int(raw_results_total or 0),
            int(shortlisted_total or 0),
            int(accepted_total or 0),
            int(duplicates_total or 0),
            json.dumps(merged_page_history, ensure_ascii=False, sort_keys=True),
            json.dumps(merged_bucket_history, ensure_ascii=False, sort_keys=True),
            run_id or "",
        ),
    )
    conn.commit()
    conn.close()


def get_cursor(query_variant: str) -> int:
    """Return the next page to fetch for a query variant."""
    last_page = get_prospecting_page_cursor(query_variant)
    return max(0, last_page + 1)


def upsert_prospecting_page_cursor(query_variant: str, last_page: int) -> None:
    """Persist the last used page for a query variant."""
    query_variant = (query_variant or "").strip()
    if not query_variant:
        return

    conn = get_connection()
    conn.execute(
        """
        INSERT INTO prospecting_page_cursor (query_variant, last_page, updated_at)
        VALUES (?, ?, datetime('now'))
        ON CONFLICT(query_variant) DO UPDATE SET
            last_page = excluded.last_page,
            updated_at = excluded.updated_at
        """,
        (query_variant, int(last_page)),
    )
    conn.commit()
    conn.close()


def update_cursor(query_variant: str, page: int) -> None:
    """Persist the next page to fetch for a query variant."""
    query_variant = (query_variant or "").strip()
    if not query_variant:
        return
    try:
        next_page = int(page)
    except (TypeError, ValueError):
        return
    upsert_prospecting_page_cursor(query_variant, max(-1, next_page - 1))


def reset_prospecting_page_cursor(query_variant: str) -> None:
    """Reset a query variant cursor back to page 0."""
    upsert_prospecting_page_cursor(query_variant, -1)


def persist_candidate(c: Candidate) -> Optional[int]:
    """Insert or update a company in the companies table.

    If the domain already exists, updates icp_segment, lookalike_score, and
    lookalike_reason. Otherwise inserts a new qualified company.

    Returns the company row id, or None if the candidate has no domain.
    """
    domain = normalize_company_domain(c.company_domain)
    if not domain:
        return None

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT id FROM companies WHERE domain = ?", (domain,))
    row = cur.fetchone()

    if row:
        company_id = row[0]
        cur.execute(
            """UPDATE companies
               SET icp_segment    = COALESCE(?, icp_segment),
                   lookalike_score = ?,
                   lookalike_reason = ?,
                   updated_at      = ?
               WHERE id = ?""",
            (c.icp_segment or None, c.lookalike_score, c.lookalike_reason, now, company_id),
        )
        conn.commit()
        conn.close()
        return company_id

    try:
        cur.execute(
            """INSERT INTO companies
               (domain, name, industry, employee_count, country, website, description,
                icp_segment, lookalike_score, lookalike_reason,
                icp_score, icp_qualified, status, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 70, 1, 'qualified', ?, ?)""",
            (
                domain,
                c.company_name,
                c.industry,
                c.employee_count,
                c.country,
                c.website,
                c.description,
                c.icp_segment,
                c.lookalike_score,
                c.lookalike_reason,
                now,
                now,
            ),
        )
        conn.commit()
        return cur.lastrowid
    except Exception:
        return None
    finally:
        conn.close()


def upsert_backlog(
    c: Candidate,
    run_id: str,
    status: str,
    priority: float,
    raw_search: dict,
) -> None:
    """Insert or update a candidate in the prospecting_backlog table.

    Skips candidates without a dedup_key.
    Does not overwrite candidates that are already activated or enriched.
    """
    if not c.dedup_key:
        return

    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        "SELECT id, discovery_status FROM prospecting_backlog WHERE dedup_key = ?",
        (c.dedup_key,),
    )
    existing = cur.fetchone()

    if existing:
        existing_id, existing_status = existing[0], existing[1]
        del existing_id  # unused
        if existing_status in ("activated", "enriched"):
            conn.close()
            return
        cur.execute(
            """UPDATE prospecting_backlog
               SET last_seen_at   = datetime('now'),
                   seen_count     = seen_count + 1,
                   discovery_run_id = ?,
                   company_name   = COALESCE(NULLIF(?, ''), company_name),
                   domain         = COALESCE(NULLIF(?, ''), domain),
                   country        = COALESCE(NULLIF(?, ''), country),
                   industry       = COALESCE(NULLIF(?, ''), industry),
                   employee_count = COALESCE(?, employee_count),
                   icp_segment    = COALESCE(NULLIF(?, ''), icp_segment),
                   priority_score = ?
               WHERE dedup_key = ?""",
            (
                run_id,
                c.company_name,
                c.company_domain,
                c.country,
                c.industry,
                c.employee_count,
                c.icp_segment,
                priority,
                c.dedup_key,
            ),
        )
    else:
        cur.execute(
            """INSERT INTO prospecting_backlog
               (lusha_company_id, company_name, domain, source_cluster,
                country, industry, employee_count, description,
                discovery_run_id, icp_segment, lookalike_score,
                discovery_status, priority_score, dedup_key, raw_search_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                c.company_id,
                c.company_name,
                c.company_domain,
                c.profile_name,
                c.country,
                c.industry,
                c.employee_count,
                (c.description or "")[:1000],
                run_id,
                c.icp_segment,
                c.lookalike_score,
                status,
                priority,
                c.dedup_key,
                json.dumps(raw_search, ensure_ascii=False) if raw_search else "",
            ),
        )
    conn.commit()
    conn.close()


def update_backlog_status(dedup_key: str, status: str, reject_reason: str = "") -> None:
    """Update the discovery_status (and optionally reject_reason) of a backlog entry."""
    if not dedup_key:
        return
    conn = get_connection()
    conn.execute(
        """UPDATE prospecting_backlog
           SET discovery_status = ?,
               reject_reason    = COALESCE(NULLIF(?, ''), reject_reason)
           WHERE dedup_key = ?""",
        (status, reject_reason, dedup_key),
    )
    conn.commit()
    conn.close()


def load_backlog_for_enrich(
    budget: int,
    *,
    exclude_ids: set[str],
    exclude_keys: set[str],
) -> list[tuple[str, str, dict]]:
    """Load backlog candidates eligible for enrichment.

    Returns a list of (dedup_key, lusha_company_id, raw_search_dict) tuples,
    ordered by priority_score descending, capped at budget.

    exclude_ids: lusha_company_ids already being enriched this run.
    exclude_keys: dedup_keys already seen this run.
    """
    if budget <= 0:
        return []

    fetch_limit = max(budget * 3, budget + 20)
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        """SELECT dedup_key, lusha_company_id, raw_search_json
           FROM prospecting_backlog
           WHERE discovery_status IN (?, ?)
             AND lusha_company_id != ''
           ORDER BY priority_score DESC
           LIMIT ?""",
        (*_BACKLOG_ENRICH_STATUSES, fetch_limit),
    )
    rows = cur.fetchall()
    conn.close()

    results: list[tuple[str, str, dict]] = []
    for row in rows:
        if len(results) >= budget:
            break
        dedup_key, company_id, raw_json = row[0], row[1], row[2]
        if dedup_key in exclude_keys or company_id in exclude_ids:
            continue
        try:
            raw = json.loads(raw_json) if raw_json else {}
        except Exception:
            raw = {}
        # Ensure company_id is present in the raw dict for enrich lookups
        if company_id and not (raw.get("companyId") or raw.get("id")):
            raw = {**raw, "companyId": company_id}
        results.append((dedup_key, company_id, raw))
    return results
