from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Dict, Iterable

from app.core.database import get_connection, get_lead_by_email
from app.domain.companies import signal_gate
from app.domain.state_machine import set_lead_status


@dataclass(frozen=True, slots=True)
class DuplicateLeadOutcome:
    """Structured result for duplicate-email handling in contact discovery."""

    status: str
    existing_lead_id: int | None = None

    @property
    def is_reused(self) -> bool:
        return self.status == "reused"

    @property
    def is_duplicate(self) -> bool:
        return self.status.startswith("duplicate_email_")


@dataclass(frozen=True, slots=True)
class CompanyContactWorkState:
    """Sequence and draft-flow state for a company."""

    already_in_active_sequence: bool = False
    existing_draft_flow: bool = False


def determine_seniority(job_title: str) -> str:
    """Determine seniority level from job title."""
    title_lower = (job_title or "").lower()

    if any(word in title_lower for word in ["chief", "cto", "cdo", "coo", "cfo"]):
        return "C-level"
    if any(word in title_lower for word in ["vp", "vice president", "head of"]):
        return "VP/Head"
    if any(word in title_lower for word in ["director", "manager", "lead"]):
        return "Director/Manager"
    return "Other"


def check_contact_limit(
    company_id: int,
    active_outreach_statuses: Iterable[str],
    contact_limit: int,
) -> bool:
    """Compatibility wrapper for the shared company contact-cap policy."""
    return signal_gate.check_contact_limit(
        company_id,
        max_contacts_per_30_days=contact_limit,
        active_outreach_statuses=active_outreach_statuses,
    )


def has_active_sequence(company_id: int, active_outreach_statuses: Iterable[str]) -> bool:
    """Check if company already has a lead with an active email sequence."""
    conn = get_connection()
    cursor = conn.cursor()
    statuses = tuple(active_outreach_statuses)
    status_placeholders = ", ".join("?" for _ in statuses)

    cursor.execute(
        f"""
        SELECT COUNT(*) FROM leads
        WHERE company_id = ?
          AND status IN ({status_placeholders})
        """,
        (company_id, *statuses),
    )

    count = cursor.fetchone()[0]
    conn.close()
    return count > 0


def has_existing_draft_flow(
    company_id: int,
    actionable_email_statuses: Iterable[str],
    actionable_review_statuses: Iterable[str],
) -> bool:
    """Check if a company already has an actionable draft/review flow."""
    conn = get_connection()
    cursor = conn.cursor()
    email_statuses = tuple(actionable_email_statuses)
    review_statuses = tuple(actionable_review_statuses)
    email_placeholders = ", ".join("?" for _ in email_statuses)
    review_placeholders = ", ".join("?" for _ in review_statuses)

    clauses = []
    params: list[object] = [company_id]
    if email_statuses:
        clauses.append(f"status IN ({email_placeholders})")
        params.extend(email_statuses)
    if review_statuses:
        clauses.append(f"review_status IN ({review_placeholders})")
        params.extend(review_statuses)
    if not clauses:
        conn.close()
        return False

    cursor.execute(
        f"""
        SELECT 1
        FROM emails
        WHERE company_id = ?
          AND ({' OR '.join(clauses)})
        LIMIT 1
        """,
        params,
    )
    row = cursor.fetchone()
    conn.close()
    return row is not None


def get_company_contact_work_state(
    company_id: int,
    *,
    active_outreach_statuses: Iterable[str],
    actionable_email_statuses: Iterable[str],
    actionable_review_statuses: Iterable[str],
) -> CompanyContactWorkState:
    """Return the company-level contact-work state used by contact discovery."""
    return CompanyContactWorkState(
        already_in_active_sequence=has_active_sequence(
            company_id,
            active_outreach_statuses=active_outreach_statuses,
        ),
        existing_draft_flow=has_existing_draft_flow(
            company_id,
            actionable_email_statuses=actionable_email_statuses,
            actionable_review_statuses=actionable_review_statuses,
        ),
    )


def repair_stale_signal_ready_leads(
    actionable_email_statuses: Iterable[str],
    actionable_review_statuses: Iterable[str],
) -> int:
    """
    Repair leads stuck in signal_ready with only terminal email history.

    A rejected or cancelled follow-up draft should not be treated as a dormant
    lifecycle event by itself. Only leads that still have sent email history
    and no actionable draft/review state are repaired here.
    """
    conn = get_connection()
    cursor = conn.cursor()
    email_statuses = tuple(actionable_email_statuses)
    review_statuses = tuple(actionable_review_statuses)
    actionable_email_placeholders = ", ".join("?" for _ in email_statuses)
    actionable_review_placeholders = ", ".join("?" for _ in review_statuses)

    cursor.execute(
        f"""
        SELECT id
        FROM leads
        WHERE status = 'signal_ready'
          AND EXISTS (
                SELECT 1
                FROM emails e
                WHERE e.lead_id = leads.id
            )
          AND EXISTS (
                SELECT 1
                FROM emails e
                WHERE e.lead_id = leads.id
                  AND e.status = 'sent'
            )
          AND NOT EXISTS (
                SELECT 1
                FROM emails e
                WHERE e.lead_id = leads.id
                  AND (
                        e.status IN ({actionable_email_placeholders})
                        OR e.review_status IN ({actionable_review_placeholders})
                    )
            )
        ORDER BY id
        """,
        (*email_statuses, *review_statuses),
    )
    lead_ids = [row[0] for row in cursor.fetchall()]
    for lead_id in lead_ids:
        set_lead_status(cursor, lead_id, "dormant")
    repaired = len(lead_ids)
    conn.commit()
    conn.close()
    return repaired


def lead_has_actionable_email(
    lead_id: int,
    actionable_email_statuses: Iterable[str],
    actionable_review_statuses: Iterable[str],
) -> bool:
    """Return True if a lead already has an open/actionable email sequence."""
    conn = get_connection()
    cursor = conn.cursor()
    email_statuses = tuple(actionable_email_statuses)
    review_statuses = tuple(actionable_review_statuses)
    email_placeholders = ", ".join("?" for _ in email_statuses)
    review_placeholders = ", ".join("?" for _ in review_statuses)
    cursor.execute(
        f"""
        SELECT 1
        FROM emails
        WHERE lead_id = ?
          AND (
                status IN ({email_placeholders})
                OR review_status IN ({review_placeholders})
            )
        LIMIT 1
        """,
        (lead_id, *email_statuses, *review_statuses),
    )
    row = cursor.fetchone()
    conn.close()
    return row is not None


def reuse_existing_lead(
    existing_lead: Dict,
    company_id: int,
    signal_id: int | None,
    contact: Dict,
    actionable_email_statuses: Iterable[str],
    actionable_review_statuses: Iterable[str],
) -> bool:
    """
    Reuse a known lead for the same company/contact when no open sequence exists.
    """
    if not existing_lead:
        return False

    existing_company_id = existing_lead.get("company_id")
    lead_id = existing_lead.get("id")
    if existing_company_id != company_id or not lead_id:
        return False

    if lead_has_actionable_email(
        lead_id,
        actionable_email_statuses=actionable_email_statuses,
        actionable_review_statuses=actionable_review_statuses,
    ):
        return False

    now = datetime.now().isoformat()
    conn = get_connection()
    cursor = conn.cursor()
    set_lead_status(
        cursor,
        lead_id,
        "contact_found",
        extra_updates={
            "first_name": contact.get("first_name", "") or existing_lead.get("first_name", ""),
            "last_name": contact.get("last_name", "") or existing_lead.get("last_name", ""),
            "job_title": contact.get("job_title", "") or existing_lead.get("job_title", ""),
            "seniority": determine_seniority(contact.get("job_title", "") or existing_lead.get("job_title", "")),
            "signal_id": signal_id,
            "priority_score": None,
            "linkedin_url": contact.get("linkedin_url") or existing_lead.get("linkedin_url"),
            "lusha_id": contact.get("lusha_id", "") or existing_lead.get("lusha_id"),
            "found_via_lusha_at": now,
        },
    )
    conn.commit()
    conn.close()
    return True


def resolve_duplicate_email_outcome(
    email: str,
    *,
    company_id: int,
    signal_id: int | None,
    contact: Dict,
    actionable_email_statuses: Iterable[str],
    actionable_review_statuses: Iterable[str],
) -> DuplicateLeadOutcome:
    """
    Resolve duplicate-email handling for contact discovery.

    The outcome is one of:
    - new
    - reused
    - duplicate_email_active_sequence
    - duplicate_email_other_company
    """
    existing_lead = get_lead_by_email(email)
    if not existing_lead:
        return DuplicateLeadOutcome(status="new")

    if reuse_existing_lead(
        existing_lead,
        company_id=company_id,
        signal_id=signal_id,
        contact=contact,
        actionable_email_statuses=actionable_email_statuses,
        actionable_review_statuses=actionable_review_statuses,
    ):
        return DuplicateLeadOutcome(
            status="reused",
            existing_lead_id=existing_lead.get("id"),
        )

    status = (
        "duplicate_email_active_sequence"
        if existing_lead.get("company_id") == company_id
        else "duplicate_email_other_company"
    )
    return DuplicateLeadOutcome(
        status=status,
        existing_lead_id=existing_lead.get("id"),
    )


def update_lead_lusha_info(lead_id: int, lusha_id: str):
    """Update lead with Lusha ID and timestamp."""
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute(
        """
        UPDATE leads
        SET lusha_id = ?, found_via_lusha_at = ?
        WHERE id = ?
        """,
        (lusha_id, datetime.now().isoformat(), lead_id),
    )

    conn.commit()
    conn.close()
