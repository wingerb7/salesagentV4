from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, Optional

from app.core.database import add_lead
from app.domain.leads import reuse as lead_reuse
from app.domain.signals import linking as signal_linking


@dataclass(frozen=True, slots=True)
class ContactApplicationResult:
    status: str
    lead_id: Optional[int] = None
    error_message: str = ""


def apply_contact(
    *,
    company_id: int,
    company_domain: str,
    signal_id: int | None,
    contact: Dict,
    actionable_email_statuses: Iterable[str],
    actionable_review_statuses: Iterable[str],
) -> ContactApplicationResult:
    """Apply a discovered contact to leads and signal state."""
    email_value = (contact.get("email") or "").strip().lower()
    if not email_value:
        return ContactApplicationResult(status="no_email_from_enrich")

    duplicate_outcome = lead_reuse.resolve_duplicate_email_outcome(
        email_value,
        company_id=company_id,
        signal_id=signal_id,
        contact=contact,
        actionable_email_statuses=actionable_email_statuses,
        actionable_review_statuses=actionable_review_statuses,
    )
    if duplicate_outcome.is_reused:
        signal_linking.mark_signal_linked(signal_id)
        return ContactApplicationResult(
            status="reused",
            lead_id=duplicate_outcome.existing_lead_id,
        )

    if duplicate_outcome.is_duplicate:
        return ContactApplicationResult(
            status=duplicate_outcome.status,
            lead_id=duplicate_outcome.existing_lead_id,
        )

    try:
        lead_id = add_lead(
            company_id=company_id,
            company_domain=company_domain,
            first_name=contact.get("first_name", ""),
            last_name=contact.get("last_name", ""),
            email=email_value,
            job_title=contact.get("job_title", ""),
            signal_id=signal_id,
            seniority=lead_reuse.determine_seniority(contact.get("job_title", "")),
            linkedin_url=contact.get("linkedin_url"),
        )
        lead_reuse.update_lead_lusha_info(lead_id, contact.get("lusha_id", ""))
        signal_linking.mark_signal_linked(signal_id)
        return ContactApplicationResult(status="created", lead_id=lead_id)
    except Exception as exc:
        print(f"Error adding lead: {exc}")
        return ContactApplicationResult(
            status="error",
            error_message=str(exc),
        )
