from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable, Optional

import config
from app.domain.companies import signal_gate
from app.core.database import get_connection
from app.domain.leads import reuse as lead_reuse
from app.domain.signals import linking as signal_linking
from monitoring.cost_tracker import ResourceDecision

_VALID_CONTACT_DISCOVERY_SCOPES = {
    "current_run_only",
    "backlog_only",
    "current_run_first",
}


@dataclass(frozen=True, slots=True)
class QueuedCompany:
    company_id: int
    domain: str
    name: str
    country: str = ""
    company_source: str = ""
    queue_priority_bucket: str = ""


@dataclass(frozen=True, slots=True)
class QueueStopDecision:
    should_stop: bool
    skip_reason: str = ""
    message: str = ""


@dataclass(frozen=True, slots=True)
class CompanyRunGuardDecision:
    should_process: bool
    signal_id: Optional[int] = None
    activation_mode: str = ""
    signal_source: str = ""
    queued_for_contact_discovery: bool = False
    skip_reason: str = ""
    message: str = ""


def normalize_contact_discovery_scope(scope: str | None = None) -> str:
    """Normalize the configured contact discovery scope."""
    raw_scope = scope if scope is not None else getattr(config, "CONTACT_DISCOVERY_SCOPE", "current_run_first")
    clean = str(raw_scope or "").strip().lower()
    return clean if clean in _VALID_CONTACT_DISCOVERY_SCOPES else "current_run_first"


def _limit_from_config(limit: int | None = None) -> int:
    configured_limit = limit if limit is not None else getattr(config, "CONTACT_DISCOVERY_MAX_COMPANIES_PER_RUN", 10)
    try:
        return max(0, int(configured_limit))
    except (TypeError, ValueError):
        return 0


def _current_run_preferred_from_config(prefer_current_run: bool | None = None) -> bool:
    if prefer_current_run is not None:
        return bool(prefer_current_run)
    return bool(getattr(config, "CONTACT_DISCOVERY_PREFER_CURRENT_RUN", False))


def _load_queued_companies(
    *,
    limit: int | None,
    where_clause: str,
    active_outreach_statuses: Iterable[str],
    actionable_email_statuses: Iterable[str],
    actionable_review_statuses: Iterable[str],
) -> list[QueuedCompany]:
    if limit is not None and limit <= 0:
        return []

    active_statuses = tuple(active_outreach_statuses)
    email_statuses = tuple(actionable_email_statuses)
    review_statuses = tuple(actionable_review_statuses)
    active_placeholders = ", ".join("?" for _ in active_statuses)
    email_placeholders = ", ".join("?" for _ in email_statuses)
    review_placeholders = ", ".join("?" for _ in review_statuses)

    conn = get_connection()
    cursor = conn.cursor()
    limit_clause = "" if limit is None else "LIMIT ?"
    params: tuple[object, ...]
    params = (
        *active_statuses,
        *email_statuses,
        *review_statuses,
    )
    if limit is not None:
        params = (*params, limit)

    cursor.execute(
        f"""
        SELECT DISTINCT
            c.id,
            c.domain,
            c.name,
            COALESCE(c.country, ''),
            CASE
                WHEN DATE(c.created_at, 'localtime') = DATE('now', 'localtime') THEN 'current_run'
                ELSE 'backlog'
            END AS company_source
            ,
            CASE
                WHEN EXISTS (
                    SELECT 1
                    FROM leads l
                    WHERE l.company_id = c.id
                      AND l.status IN ({active_placeholders})
                ) THEN 'already_in_active_sequence'
                WHEN EXISTS (
                    SELECT 1
                    FROM emails e
                    WHERE e.company_id = c.id
                      AND (
                            e.status IN ({email_placeholders})
                            OR e.review_status IN ({review_placeholders})
                      )
                ) THEN 'existing_draft_flow'
                WHEN DATE(c.created_at, 'localtime') = DATE('now', 'localtime') THEN 'new_attemptable'
                ELSE 'backlog_reuse'
            END AS queue_priority_bucket
        FROM companies c
        WHERE c.status = 'qualified'
          AND {where_clause}
        ORDER BY
            CASE queue_priority_bucket
                WHEN 'new_attemptable' THEN 0
                WHEN 'backlog_reuse' THEN 1
                WHEN 'existing_draft_flow' THEN 2
                WHEN 'already_in_active_sequence' THEN 3
                ELSE 4
            END,
            c.created_at ASC,
            c.id ASC
        {limit_clause}
        """,
        params,
    )
    rows = cursor.fetchall()
    conn.close()
    return [
        QueuedCompany(
            company_id=company_id,
            domain=domain,
            name=name,
            country=country,
            company_source=company_source,
            queue_priority_bucket=queue_priority_bucket,
        )
        for company_id, domain, name, country, company_source, queue_priority_bucket in rows
    ]


def has_pending_contact_discovery_work(
    *,
    scope: str | None = None,
    limit: int | None = None,
) -> bool:
    """Return True if there are qualified companies that can be contacted."""
    queue = get_qualified_company_queue(limit=1 if limit is None else limit, scope=scope)
    return bool(queue)


def get_qualified_company_queue(
    limit: int | None = None,
    *,
    scope: str | None = None,
    prefer_current_run: bool | None = None,
) -> list[QueuedCompany]:
    """Load the current contact-discovery company queue."""
    queue_limit = _limit_from_config(limit)
    normalized_scope = normalize_contact_discovery_scope(scope)
    current_run_preferred = _current_run_preferred_from_config(prefer_current_run)

    if normalized_scope == "current_run_only":
        return _load_queued_companies(
            limit=queue_limit,
            where_clause="DATE(c.created_at, 'localtime') = DATE('now', 'localtime')",
            active_outreach_statuses=signal_gate.CONTACT_CAP_ACTIVE_OUTREACH_STATUSES,
            actionable_email_statuses=("draft", "queued", "sent"),
            actionable_review_statuses=(
                "pending",
                "pending_slack_review",
                "approved",
                "auto_approved",
                "auto_sent",
            ),
        )

    if normalized_scope == "backlog_only":
        return _load_queued_companies(
            limit=queue_limit,
            where_clause="DATE(c.created_at, 'localtime') < DATE('now', 'localtime')",
            active_outreach_statuses=signal_gate.CONTACT_CAP_ACTIVE_OUTREACH_STATUSES,
            actionable_email_statuses=("draft", "queued", "sent"),
            actionable_review_statuses=(
                "pending",
                "pending_slack_review",
                "approved",
                "auto_approved",
                "auto_sent",
            ),
        )

    if current_run_preferred and queue_limit > 0:
        current_run_candidates = _load_queued_companies(
            limit=None,
            where_clause="DATE(c.created_at, 'localtime') = DATE('now', 'localtime')",
            active_outreach_statuses=signal_gate.CONTACT_CAP_ACTIVE_OUTREACH_STATUSES,
            actionable_email_statuses=("draft", "queued", "sent"),
            actionable_review_statuses=(
                "pending",
                "pending_slack_review",
                "approved",
                "auto_approved",
                "auto_sent",
            ),
        )
        current_run_count = len(current_run_candidates)
        remaining_slots = max(0, queue_limit)
        selected_current_run = current_run_candidates[:remaining_slots]
        remaining_slots -= len(selected_current_run)
        backlog_candidates = _load_queued_companies(
            limit=None,
            where_clause="DATE(c.created_at, 'localtime') < DATE('now', 'localtime')",
            active_outreach_statuses=signal_gate.CONTACT_CAP_ACTIVE_OUTREACH_STATUSES,
            actionable_email_statuses=("draft", "queued", "sent"),
            actionable_review_statuses=(
                "pending",
                "pending_slack_review",
                "approved",
                "auto_approved",
                "auto_sent",
            ),
        )
        backlog_count = len(backlog_candidates)
        selected_backlog = backlog_candidates[:remaining_slots] if remaining_slots > 0 else []
        print(
            "contact_intake_priority "
            f"mode=current_run_preferred reason=below_target "
            f"current_run_candidates={current_run_count} backlog_candidates={backlog_count} "
            f"max_companies={queue_limit}"
        )
        for company in current_run_candidates[len(selected_current_run):]:
            print(
                "contact_intake "
                f"company={company.name} source=current_run decision=skipped reason=selection_cap"
            )
        backlog_skipped = max(0, backlog_count - len(selected_backlog))
        if backlog_skipped > 0:
            print(
                "contact_intake "
                "company=__backlog__ source=backlog "
                "decision=skipped reason=backlog_current_run_priority "
                f"count={backlog_skipped}"
            )
        return [*selected_current_run, *selected_backlog]

    return _load_queued_companies(
        limit=queue_limit,
        where_clause="1=1",
        active_outreach_statuses=signal_gate.CONTACT_CAP_ACTIVE_OUTREACH_STATUSES,
        actionable_email_statuses=("draft", "queued", "sent"),
        actionable_review_statuses=(
            "pending",
            "pending_slack_review",
            "approved",
            "auto_approved",
            "auto_sent",
        ),
    )


def evaluate_stop_condition(
    *,
    resource_checker: Callable[[], ResourceDecision],
    resource_summary_getter: Callable[[], dict],
) -> QueueStopDecision:
    """Evaluate stop conditions before processing the next company."""
    decision = resource_checker()
    if not decision.allowed:
        summary = resource_summary_getter()
        provider = decision.provider
        provider_snapshot = summary.get("providers", {}).get(provider, {})
        remaining = provider_snapshot.get("remaining_total", "n/a")
        return QueueStopDecision(
            should_stop=True,
            skip_reason=decision.reason,
            message=(
                f"⛔ Resource limit reached ({decision.reason}) — "
                f"stopping contact discovery stage={decision.stage} operation={decision.operation} "
                f"remaining_total={remaining}"
            ),
        )

    return QueueStopDecision(should_stop=False)


def evaluate_company_run_guard(
    company_id: int,
    *,
    active_outreach_statuses: Iterable[str],
    actionable_email_statuses: Iterable[str],
    actionable_review_statuses: Iterable[str],
    contact_limit: int,
    company_name: str = "",
) -> CompanyRunGuardDecision:
    """Resolve per-company run guards before contact selection."""
    signal_id = signal_linking.get_primary_signal_id(company_id)

    contact_work_state = lead_reuse.get_company_contact_work_state(
        company_id,
        active_outreach_statuses=active_outreach_statuses,
        actionable_email_statuses=actionable_email_statuses,
        actionable_review_statuses=actionable_review_statuses,
    )
    if contact_work_state.already_in_active_sequence:
        return CompanyRunGuardDecision(
            should_process=False,
            signal_id=signal_id,
            skip_reason="already_in_active_sequence",
            message=f"  ⏭️  Skipping {company_name} — active sequence already running",
        )

    if contact_work_state.existing_draft_flow:
        return CompanyRunGuardDecision(
            should_process=False,
            signal_id=signal_id,
            skip_reason="existing_draft_flow",
            message=f"  ⏭️  Skipping {company_name} — existing draft flow already in progress",
        )

    if not lead_reuse.check_contact_limit(
        company_id,
        active_outreach_statuses=active_outreach_statuses,
        contact_limit=contact_limit,
    ):
        return CompanyRunGuardDecision(
            should_process=False,
            signal_id=signal_id,
            skip_reason="contact_limit_reached",
        )

    return CompanyRunGuardDecision(
        should_process=True,
        signal_id=signal_id,
        activation_mode="signal_based" if signal_id else "no_signal_fallback",
        signal_source="signal" if signal_id else "none",
        queued_for_contact_discovery=True,
    )
