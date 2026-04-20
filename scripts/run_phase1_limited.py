#!/usr/bin/env python3
"""
Run a bounded Phase 1 batch without editing config.py.

Examples:
  python3 scripts/run_phase1_limited.py --target-drafts 10 --prospect-limit 20
  python3 scripts/run_phase1_limited.py --target-drafts 5 --no-prospecting

What this does:
  1. Optionally runs limited prospecting for this run only
  2. Runs signal discovery + company detection
  3. Runs the normal outreach chain
  4. Reports whether the review queue reached the requested target

Notes:
  - This does not change config.py.
  - The prospecting limit is enforced only for the current process.
  - Draft count is not guaranteed; it still depends on signals, enrichment, budgets, and quality gates.
"""

import argparse
import csv
import os
import sys
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.database import get_connection, init_database
import config as config_module
from app.pipeline_v2.prospecting.flow import run_prospecting as run_prospecting_v2
from app.domain.leads import repair as lead_repair
from monitoring.cost_tracker import get_resource_summary
from config import TEST_MODE, TEST_RECIPIENT_EMAIL, TIER_2_FALLBACK_AFTER_DAYS

PENDING_REVIEW_STATUSES = ("pending", "pending_slack_review")
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEBUG_FUNNEL_CSV = os.path.join(PROJECT_ROOT, "data", "debug_phase1_funnel.csv")
DEBUG_EMAIL_GENERATION_CSV = os.path.join(PROJECT_ROOT, "data", "debug_email_generation_v2.csv")


def _scalar(sql: str, params: tuple = ()) -> int:
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(sql, params)
    value = cur.fetchone()[0]
    conn.close()
    return value or 0


def count_pending_review() -> int:
    placeholders = ",".join("?" for _ in PENDING_REVIEW_STATUSES)
    return _scalar(
        f"SELECT COUNT(*) FROM emails WHERE review_status IN ({placeholders})",
        PENDING_REVIEW_STATUSES,
    )


def count_new_signals() -> int:
    return _scalar("SELECT COUNT(*) FROM signals WHERE status = 'new'")


def count_signal_ready_leads() -> int:
    return _scalar(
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


def repair_signal_ready_leads_with_sent_email() -> int:
    repaired = lead_repair.repair_signal_ready_with_sent_email()
    if repaired:
        print(f"[repair] signal_ready_leads_reclassified count={repaired} target_status=emailed")
    return repaired


def count_weekly_prospected_companies() -> int:
    since = (date.today() - timedelta(days=7)).isoformat()
    return _scalar(
        """
        SELECT COUNT(*)
        FROM companies
        WHERE status = 'qualified'
          AND lookalike_score IS NOT NULL
          AND created_at >= ?
        """,
        (since,),
    )


def collect_recent_accepted_company_ids(since: str) -> list[int]:
    if not since:
        return []

    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT id
        FROM companies
        WHERE status = 'qualified'
          AND lookalike_score IS NOT NULL
          AND updated_at >= ?
        ORDER BY updated_at DESC, id DESC
        """,
        (since,),
    )
    company_ids = [row[0] for row in cur.fetchall()]
    conn.close()
    return company_ids


def run_limited_prospecting(additional_limit: int) -> str | None:
    original_cap = config_module.LUSHA_WEEKLY_PROSPECT_CAP

    if additional_limit <= 0:
        print("== Prospecting skipped (limit <= 0) ==")
        return None

    current_weekly_count = count_weekly_prospected_companies()
    effective_cap = min(original_cap, current_weekly_count + additional_limit)

    print("== Prospecting (limited) ==")
    print(
        f"  Current weekly prospected companies: {current_weekly_count} | "
        f"Requested additional limit: {additional_limit} | "
        f"Effective weekly cap this run: {effective_cap}"
    )

    if effective_cap <= current_weekly_count:
        print("  Nothing to do: the requested limit would not add any new weekly slots.")
        return None

    prospecting_started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    config_module.LUSHA_WEEKLY_PROSPECT_CAP = effective_cap
    original_limit_hint = getattr(config_module, "PROSPECTING_LIMIT_HINT", None)
    config_module.PROSPECTING_LIMIT_HINT = additional_limit
    try:
        run_prospecting_v2()
        return prospecting_started_at
    finally:
        config_module.LUSHA_WEEKLY_PROSPECT_CAP = original_cap
        if original_limit_hint is None:
            try:
                delattr(config_module, "PROSPECTING_LIMIT_HINT")
            except AttributeError:
                pass
        else:
            config_module.PROSPECTING_LIMIT_HINT = original_limit_hint


def run_signal_pipeline():
    from app.workflows.company_gate.discovery_gate import CompanyDetectionAgent
    from app.workflows.signal_discovery.discovery import SignalDiscoveryAgent

    print("== Signal discovery ==")
    before_new = count_new_signals()
    SignalDiscoveryAgent().run_discovery_pipeline()
    CompanyDetectionAgent().run_detection_pipeline()
    after_new = count_new_signals()
    print(f"  New signals available: {after_new} (delta {after_new - before_new:+d})")


def run_outreach_pipeline(
    accepted_company_ids: list[int] | None = None,
    *,
    prefer_current_run: bool = False,
) -> tuple[list[dict], list[dict], dict[str, int]]:
    from app.agents.personalization_agent import PersonalizationAgent
    from app.agents.orchestration_agent import OrchestrationAgent
    from app.workflows.contact_discovery.discovery import ContactDiscoveryAgent
    from app.workflows.lead_qualification.qualification import QualificationAgent

    print("== Outreach chain ==")
    eligible_count = len(accepted_company_ids or [])
    print(f"  Accepted companies eligible for contact discovery: {eligible_count}")
    if prefer_current_run:
        print("  Contact discovery intake priority: current_run_preferred")

    repair_signal_ready_leads_with_sent_email()

    contact_discovery = ContactDiscoveryAgent(prefer_current_run=prefer_current_run)
    contact_discovery_records: list[dict] = []
    if contact_discovery.has_pending_work():
        print("  Running contact discovery...")
        contact_discovery.run_discovery_pipeline()
        contact_discovery_records = list(contact_discovery.debug_records)
    else:
        print("  No pending contact discovery work.")

    before_signal_ready = count_signal_ready_leads()
    print(f"  Actionable signal-ready leads before qualification: {before_signal_ready}")
    QualificationAgent().run_qualification_pipeline()
    after_signal_ready = count_signal_ready_leads()
    print(f"  Actionable signal-ready leads after qualification:  {after_signal_ready}")

    before_pending = count_pending_review()
    personalization = PersonalizationAgent()
    personalization.run_personalization_pipeline()
    orchestration = OrchestrationAgent()
    orchestration.run_orchestration_pipeline()
    orchestration.run_send_pipeline()
    after_pending = count_pending_review()
    print(f"  Pending review drafts: {after_pending} (delta {after_pending - before_pending:+d})")
    if os.path.exists(DEBUG_EMAIL_GENERATION_CSV):
        print(f"  Email generation diagnostics: {DEBUG_EMAIL_GENERATION_CSV}")
    resource_summary = get_resource_summary("today")
    lusha = resource_summary.get("providers", {}).get("lusha", {})
    llm = resource_summary.get("providers", {}).get("llm", {})
    print(
        f"  Lusha credits today: {lusha.get('today_used', 0)} / {lusha.get('today_cap', 'n/a')} "
        f"(remaining_total={lusha.get('remaining_total', 'n/a')})"
    )
    print(
        f"  LLM calls today:     {llm.get('today_used', 0)} / {llm.get('today_cap', 'n/a')} "
        f"(remaining_total={llm.get('remaining_total', 'n/a')})"
    )
    return (
        personalization.debug_records,
        contact_discovery_records,
        {
            "signal_ready_before": before_signal_ready,
            "signal_ready_after": after_signal_ready,
            "signal_ready_delta": after_signal_ready - before_signal_ready,
            "pending_review_before": before_pending,
            "pending_review_after": after_pending,
            "pending_review_delta": after_pending - before_pending,
        },
    )


def _latest_lead_status(company_id: int) -> str:
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT status
        FROM leads
        WHERE company_id = ?
        ORDER BY datetime(updated_at) DESC, id DESC
        LIMIT 1
        """,
        (company_id,),
    )
    row = cur.fetchone()
    conn.close()
    return row[0] if row else ""


def _to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "y"}


def _load_email_generation_debug(company_ids: list[int]) -> dict[int, dict[str, Any]]:
    """
    Best-effort loader for debug_email_generation_v2.csv.

    This function is intentionally tolerant:
    - if the file does not exist, returns {}
    - if some columns do not exist yet, falls back safely
    - keeps the latest row per company_id
    """
    if not company_ids or not os.path.exists(DEBUG_EMAIL_GENERATION_CSV):
        return {}

    wanted = {int(company_id) for company_id in company_ids}
    by_company: dict[int, dict[str, Any]] = {}

    with open(DEBUG_EMAIL_GENERATION_CSV, "r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            raw_company_id = row.get("company_id") or ""
            try:
                company_id = int(raw_company_id)
            except (TypeError, ValueError):
                continue

            if company_id not in wanted:
                continue

            by_company[company_id] = row

    return by_company


def _count_records(records: list[dict[str, Any]], predicate) -> int:
    return sum(1 for record in records if predicate(record))


def _bucket_counts(records: list[dict[str, Any]], field_name: str) -> dict[str, int]:
    counts = Counter()
    for record in records:
        bucket = str(record.get(field_name, "")).strip() or "unknown"
        counts[bucket] += 1
    return dict(counts)


def _record_company_id(record: dict[str, Any]) -> int:
    try:
        return int(record.get("company_id") or 0)
    except (TypeError, ValueError):
        return 0


def _derive_dropoff_stage(
    signal_count: int,
    contact_count: int,
    lead_status: str,
    draft_count: int,
    days_since_accept: int,
    generation_attempted: bool = False,
    blocked_by_budget: bool = False,
    blocked_by_quality: bool = False,
    generation_completed: bool = False,
    draft_store_status: str = "",
) -> str:
    if draft_store_status == "stored_pending_review":
        return "draft_pending_review_created"
    if draft_store_status == "stored_other_status":
        return "draft_created"
    if draft_count > 0:
        return "draft_created"
    if blocked_by_budget:
        return "draft_blocked_by_resource"
    if blocked_by_quality:
        return "draft_blocked_by_quality"
    if generation_attempted and not generation_completed:
        return "draft_generation_attempted_no_store"
    if lead_status == "signal_ready" and signal_count == 0:
        return "qualified_no_signal_fallback"
    if lead_status == "signal_ready":
        return "signal_ready_no_draft"
    if lead_status == "dormant":
        return "dormant_after_qualification"
    if contact_count > 0 and signal_count == 0:
        return "contact_found_no_signal"
    if contact_count > 0:
        return "contact_found_no_signal_ready"
    if signal_count > 0:
        return "signal_created_no_contact"
    if days_since_accept < TIER_2_FALLBACK_AFTER_DAYS:
        return "pending_signal_window"
    return "accepted_into_universe"


def build_funnel_rows(
    company_ids: list[int],
    generation_records: list[dict] | None = None,
) -> list[dict]:
    unique_ids = sorted(set(company_ids))
    if not unique_ids:
        return []

    if generation_records is None:
        email_generation_debug = _load_email_generation_debug(unique_ids)
    else:
        email_generation_debug = {
            int(row["company_id"]): row
            for row in generation_records
            if row.get("company_id") not in (None, "")
        }

    conn = get_connection()
    cur = conn.cursor()
    rows: list[dict] = []

    for company_id in unique_ids:
        cur.execute(
            """
            SELECT name, domain, icp_segment, lookalike_score, created_at
            FROM companies
            WHERE id = ?
            """,
            (company_id,),
        )
        company_row = cur.fetchone()
        if not company_row:
            continue

        company_name, domain, icp_segment, lookalike_score, created_at = company_row

        cur.execute("SELECT COUNT(*) FROM signals WHERE company_id = ?", (company_id,))
        signal_count = cur.fetchone()[0]

        cur.execute(
            """
            SELECT COUNT(*)
            FROM leads
            WHERE company_id = ?
              AND email IS NOT NULL
              AND TRIM(email) != ''
            """,
            (company_id,),
        )
        contact_count = cur.fetchone()[0]

        cur.execute(
            """
            SELECT COUNT(*)
            FROM emails e
            JOIN leads l ON l.id = e.lead_id
            WHERE l.company_id = ?
            """,
            (company_id,),
        )
        draft_count = cur.fetchone()[0]

        lead_status = _latest_lead_status(company_id)
        accepted_date = (created_at or "")[:10]
        try:
            days_since_accept = max(0, (date.today() - date.fromisoformat(accepted_date)).days)
        except ValueError:
            days_since_accept = 0

        email_debug = email_generation_debug.get(company_id, {})
        generation_attempted = _to_bool(email_debug.get("generation_attempted"))
        generation_completed = _to_bool(email_debug.get("generation_completed"))
        blocked_by_budget = _to_bool(email_debug.get("generation_blocked_budget"))
        blocked_by_quality = (
            str(email_debug.get("quality_status", "")).strip().lower() == "failed"
            or _to_bool(email_debug.get("generation_blocked_quality"))
        )
        draft_store_status = str(email_debug.get("draft_store_status", "")).strip()
        activation_mode = str(email_debug.get("activation_mode", "")).strip()
        signal_source = str(email_debug.get("signal_source", "")).strip()
        failure_reason = str(email_debug.get("failure_reason", "")).strip()
        quality_status = str(email_debug.get("quality_status", "")).strip()

        pending_signal_window = (
            signal_count == 0
            and contact_count == 0
            and lead_status != "signal_ready"
            and days_since_accept < TIER_2_FALLBACK_AFTER_DAYS
        )

        rows.append(
            {
                "company_id": company_id,
                "company_name": company_name or "",
                "domain": domain or "",
                "icp_segment": icp_segment or "",
                "lookalike_score": lookalike_score if lookalike_score is not None else "",
                "signal_count": signal_count,
                "contact_count": contact_count,
                "lead_status": lead_status,
                "draft_count": draft_count,
                "days_since_accept": days_since_accept,
                "pending_signal_window": pending_signal_window,
                "generation_attempted": generation_attempted,
                "generation_completed": generation_completed,
                "blocked_by_budget": blocked_by_budget,
                "blocked_by_quality": blocked_by_quality,
                "draft_store_status": draft_store_status,
                "activation_mode": activation_mode,
                "signal_source": signal_source,
                "quality_status": quality_status,
                "failure_reason": failure_reason,
                "dropoff_stage": _derive_dropoff_stage(
                    signal_count=signal_count,
                    contact_count=contact_count,
                    lead_status=lead_status,
                    draft_count=draft_count,
                    days_since_accept=days_since_accept,
                    generation_attempted=generation_attempted,
                    blocked_by_budget=blocked_by_budget,
                    blocked_by_quality=blocked_by_quality,
                    generation_completed=generation_completed,
                    draft_store_status=draft_store_status,
                ),
            }
        )

    conn.close()
    return rows


def summarize_run_execution(
    rows: list[dict],
    *,
    generation_records: list[dict] | None = None,
    contact_records: list[dict] | None = None,
    run_metrics: dict[str, int] | None = None,
) -> dict[str, Any]:
    accepted_company_ids = {row["company_id"] for row in rows}
    relevant_generation_records = [
        record
        for record in (generation_records or [])
        if _record_company_id(record) in accepted_company_ids
    ]
    relevant_contact_records = [
        record
        for record in (contact_records or [])
        if _record_company_id(record) in accepted_company_ids
    ]

    run_metrics = run_metrics or {}
    signal_ready_before = int(run_metrics.get("signal_ready_before", 0) or 0)
    signal_ready_after = int(run_metrics.get("signal_ready_after", 0) or 0)
    pending_review_before = int(run_metrics.get("pending_review_before", 0) or 0)
    pending_review_after = int(run_metrics.get("pending_review_after", 0) or 0)

    current_run_contact_records = [
        record
        for record in relevant_contact_records
        if str(record.get("company_source", "")).strip() == "current_run"
    ]
    current_run_generation_records = relevant_generation_records

    queue_bucket_counts = _bucket_counts(current_run_contact_records, "queue_priority_bucket")
    queue_class_counts = _bucket_counts(current_run_contact_records, "queue_priority_class")

    return {
        "accepted_this_run": len(rows),
        "current_run_contact_considered_this_run": len(current_run_contact_records),
        "current_run_contact_queued_this_run": _count_records(
            current_run_contact_records,
            lambda record: _to_bool(record.get("queued_for_contact_discovery")),
        ),
        "current_run_contact_skipped_this_run": _count_records(
            current_run_contact_records,
            lambda record: not _to_bool(record.get("queued_for_contact_discovery")),
        ),
        "contact_attempted_this_run": _count_records(
            current_run_contact_records,
            lambda record: _to_bool(record.get("contact_discovery_attempted")),
        ),
        "contacts_found_this_run": _count_records(
            current_run_contact_records,
            lambda record: str(record.get("contact_application_status", "")).strip() in {"created", "reused"},
        ),
        "signal_ready_this_run": max(0, signal_ready_after - signal_ready_before),
        "draft_generation_attempted_this_run": _count_records(
            current_run_generation_records,
            lambda record: _to_bool(record.get("generation_attempted")),
        ),
        "draft_generation_completed_this_run": _count_records(
            current_run_generation_records,
            lambda record: _to_bool(record.get("generation_completed")),
        ),
        "drafts_stored_this_run": _count_records(
            current_run_generation_records,
            lambda record: str(record.get("draft_store_status", "")).startswith("stored_"),
        ),
        "pending_review_delta_this_run": pending_review_after - pending_review_before,
        "pending_review_created_this_run": _count_records(
            current_run_generation_records,
            lambda record: str(record.get("draft_store_status", "")) == "stored_pending_review",
        ),
        "current_run_queue_candidates_by_priority_bucket": queue_bucket_counts,
        "current_run_queue_candidates_by_priority_class": queue_class_counts,
    }


def summarize_current_state_snapshot(rows: list[dict]) -> dict[str, Any]:
    companies_with_draft_history = sum(1 for row in rows if row["draft_count"] > 0)
    pending_signal_window = sum(1 for row in rows if row["pending_signal_window"])
    delayed_conversion_likely = sum(
        1
        for row in rows
        if row["dropoff_stage"] in {
            "pending_signal_window",
            "qualified_no_signal_fallback",
            "signal_ready_no_draft",
        }
    )

    return {
        "companies_with_draft_history": companies_with_draft_history,
        "pending_signal_window": pending_signal_window,
        "delayed_conversion_likely": delayed_conversion_likely,
        "company_statuses": [
            {
                "company_name": row["company_name"],
                "lead_status": row["lead_status"],
                "dropoff_stage": row["dropoff_stage"],
                "draft_count": row["draft_count"],
                "queue_priority_bucket": row.get("queue_priority_bucket", ""),
            }
            for row in rows
        ],
    }


def export_funnel_rows(path: str, rows: list[dict]):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "company_id",
                "company_name",
                "domain",
                "icp_segment",
                "lookalike_score",
                "signal_count",
                "contact_count",
                "lead_status",
                "draft_count",
                "days_since_accept",
                "pending_signal_window",
                "generation_attempted",
                "generation_completed",
                "blocked_by_budget",
                "blocked_by_quality",
                "draft_store_status",
                "activation_mode",
                "signal_source",
                "quality_status",
                "failure_reason",
                "dropoff_stage",
            ],
        )
        writer.writeheader()
        writer.writerows(rows)


def print_funnel_summary(
    rows: list[dict],
    *,
    generation_records: list[dict] | None = None,
    contact_records: list[dict] | None = None,
    run_metrics: dict[str, int] | None = None,
):
    execution = summarize_run_execution(
        rows,
        generation_records=generation_records,
        contact_records=contact_records,
        run_metrics=run_metrics,
    )
    snapshot = summarize_current_state_snapshot(rows)

    print("== Funnel diagnostics ==")
    print("  == Run execution ==")
    print(f"    - accepted_this_run: {execution['accepted_this_run']}")
    print(f"    - current_run_contact_considered_this_run: {execution['current_run_contact_considered_this_run']}")
    print(f"    - current_run_contact_queued_this_run: {execution['current_run_contact_queued_this_run']}")
    print(f"    - current_run_contact_skipped_this_run: {execution['current_run_contact_skipped_this_run']}")
    print(f"    - contact_attempted_this_run: {execution['contact_attempted_this_run']}")
    print(f"    - contacts_found_this_run: {execution['contacts_found_this_run']}")
    print(f"    - signal_ready_this_run: {execution['signal_ready_this_run']}")
    print(f"    - draft_generation_attempted_this_run: {execution['draft_generation_attempted_this_run']}")
    print(f"    - draft_generation_completed_this_run: {execution['draft_generation_completed_this_run']}")
    print(f"    - drafts_stored_this_run: {execution['drafts_stored_this_run']}")
    print(f"    - pending_review_created_this_run: {execution['pending_review_created_this_run']}")
    print(f"    - pending_review_delta_this_run: {execution['pending_review_delta_this_run']:+d}")

    print("    - current_run queue candidates by priority bucket:")
    if execution["current_run_queue_candidates_by_priority_bucket"]:
        for bucket, count in sorted(
            execution["current_run_queue_candidates_by_priority_bucket"].items(),
            key=lambda item: item[0],
        ):
            print(f"      * {bucket}: {count}")
    else:
        print("      * none")

    if execution["current_run_queue_candidates_by_priority_class"]:
        print("    - current_run queue candidates by priority class:")
        for bucket, count in sorted(
            execution["current_run_queue_candidates_by_priority_class"].items(),
            key=lambda item: item[0],
        ):
            print(f"      * {bucket}: {count}")

    accepted_company_ids = {row["company_id"] for row in rows}
    relevant_generation_records = [
        record
        for record in (generation_records or [])
        if _record_company_id(record) in accepted_company_ids
    ]
    relevant_contact_records = [
        record
        for record in (contact_records or [])
        if _record_company_id(record) in accepted_company_ids
    ]
    signal_based = {
        record.get("company_id")
        for record in relevant_generation_records
        if str(record.get("activation_mode", "")).strip() == "signal_based"
    }
    no_signal_fallback = {
        record.get("company_id")
        for record in relevant_generation_records
        if str(record.get("activation_mode", "")).strip() == "no_signal_fallback"
    }
    reused_existing_contact = {
        record.get("company_id")
        for record in relevant_contact_records
        if str(record.get("contact_application_status", "")).strip() == "reused"
    }
    print(
        "    - activation_breakdown: "
        f"signal_based={len(signal_based)}, "
        f"no_signal_fallback={len(no_signal_fallback)}, "
        f"reused_existing_contact={len(reused_existing_contact)}"
    )

    print("  == Current state snapshot ==")
    print(f"    - companies_with_draft_history: {snapshot['companies_with_draft_history']}")
    print(f"    - pending_signal_window: {snapshot['pending_signal_window']}")
    print(f"    - delayed_conversion_likely: {snapshot['delayed_conversion_likely']}")

    if not rows:
        print("    - No newly accepted companies to trace.")
        print(f"  Funnel export:               {DEBUG_FUNNEL_CSV}")
        return

    print("    - company_statuses:")
    for row in rows:
        activation_suffix = ""
        if row.get("activation_mode"):
            activation_suffix = f" activation={row['activation_mode']}"
        failure_suffix = ""
        if row.get("failure_reason"):
            failure_suffix = f" reason={row['failure_reason']}"
        print(
            f"      * {row['company_name']} [{row['icp_segment'] or 'unknown'}] "
            f"signal={row['signal_count']} contact={row['contact_count']} "
            f"status={row['lead_status'] or '-'} drafts={row['draft_count']} "
            f"age={row['days_since_accept']}d -> {row['dropoff_stage']}"
            f"{activation_suffix}{failure_suffix}"
        )

    print(f"  Funnel export:               {DEBUG_FUNNEL_CSV}")
    if os.path.exists(DEBUG_EMAIL_GENERATION_CSV):
        print(f"  Email generation export:     {DEBUG_EMAIL_GENERATION_CSV}")


def final_run_status_message(ending_pending: int, target_drafts: int, funnel_rows: list[dict]) -> str:
    if ending_pending >= target_drafts:
        return f"Target reached: {ending_pending}/{target_drafts}"

    accepted = len(funnel_rows)
    pending_signal_window = sum(1 for row in funnel_rows if row["pending_signal_window"])
    generation_attempted = sum(1 for row in funnel_rows if row.get("generation_attempted"))
    blocked_budget = sum(1 for row in funnel_rows if row.get("blocked_by_budget"))
    blocked_quality = sum(1 for row in funnel_rows if row.get("blocked_by_quality"))

    same_run_line = (
        f"Same-run draft target not reached: {ending_pending}/{target_drafts}. "
        "That is not necessarily a pipeline failure."
    )

    if accepted <= 0:
        return (
            same_run_line
            + " This batch did not add accepted companies, so the bottleneck is still upstream "
              "in retrieval, validation, or contactability."
        )

    if generation_attempted > 0:
        return (
            same_run_line
            + f" Pipeline growth this run: {accepted} accepted compan"
            + ("y" if accepted == 1 else "ies")
            + f"; draft attempts={generation_attempted}, "
            + f"resource-blocked={blocked_budget}, quality-blocked={blocked_quality}, "
            + f"pending-signal-window={pending_signal_window}."
        )

    return (
        same_run_line
        + f" Pipeline growth this run: {accepted} accepted compan"
        + ("y" if accepted == 1 else "ies")
        + f"; {pending_signal_window} still inside the Tier 2 signal window."
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a limited Phase 1 batch")
    parser.add_argument(
        "--target-drafts",
        type=int,
        default=10,
        metavar="N",
        help="Target number of reviewable drafts to aim for (default: 10)",
    )
    parser.add_argument(
        "--prospect-limit",
        type=int,
        default=20,
        metavar="N",
        help="Maximum number of additional prospecting slots to open for this run only (default: 20)",
    )
    parser.add_argument(
        "--no-prospecting",
        action="store_true",
        help="Skip prospecting and only process the current database state",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    target_drafts = max(1, args.target_drafts)
    prospect_limit = max(0, args.prospect_limit)

    print("=" * 70)
    print("SALESAGENT V4 - LIMITED PHASE 1 RUN")
    print("=" * 70)
    print(f"Target drafts: {target_drafts}")
    print(f"Prospecting limit for this run: {prospect_limit}")
    print(f"TEST_MODE: {'on' if TEST_MODE else 'off'}")
    if TEST_MODE:
        print(f"Test recipient: {TEST_RECIPIENT_EMAIL or 'NOT SET'}")
    print("=" * 70)

    init_database()

    starting_pending = count_pending_review()
    print(f"Starting pending review drafts: {starting_pending}")
    if starting_pending >= target_drafts:
        print("Target already met. No run needed.")
        return

    prospecting_started_at = None
    if not args.no_prospecting:
        prospecting_started_at = run_limited_prospecting(prospect_limit)
    else:
        print("== Prospecting skipped by flag ==")

    accepted_company_ids = collect_recent_accepted_company_ids(prospecting_started_at or "")
    run_signal_pipeline()
    prefer_current_run = bool(accepted_company_ids) and starting_pending < target_drafts
    generation_records, contact_records, run_metrics = run_outreach_pipeline(
        accepted_company_ids=accepted_company_ids,
        prefer_current_run=prefer_current_run,
    )

    funnel_rows = build_funnel_rows(accepted_company_ids, generation_records=generation_records)
    export_funnel_rows(DEBUG_FUNNEL_CSV, funnel_rows)
    print_funnel_summary(
        funnel_rows,
        generation_records=generation_records,
        contact_records=contact_records,
        run_metrics=run_metrics,
    )

    ending_pending = count_pending_review()
    print("=" * 70)
    print(f"Ending pending review drafts: {ending_pending}")
    print(final_run_status_message(ending_pending, target_drafts, funnel_rows))
    print("Dashboard: http://127.0.0.1:8080")
    print("=" * 70)


if __name__ == "__main__":
    main()
