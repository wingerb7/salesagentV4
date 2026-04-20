from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, Iterable, List, Tuple

from app.core.database import get_connection
from app.domain.icp import policy as icp_policy
from app.domain.icp.exclusions import (
    ExcludeKeywordMatch,
    find_exclude_keyword_matches,
)
from app.domain.state_machine import (
    LEAD_ACTIVE_OUTREACH_STATUSES,
    reject_signal as transition_reject_signal,
)

CONTACT_CAP_ACTIVE_OUTREACH_STATUSES = LEAD_ACTIVE_OUTREACH_STATUSES


@dataclass(frozen=True, slots=True)
class SignalCompanyGateDecision:
    should_pass: bool
    rejection_reasons: tuple[str, ...] = field(default_factory=tuple)
    validation_mode: str = "legacy_validation"
    skipped_gates: tuple[str, ...] = field(default_factory=tuple)
    revalidated_gates: tuple[str, ...] = field(default_factory=tuple)
    exclude_keyword_matches: tuple[ExcludeKeywordMatch, ...] = field(default_factory=tuple)
    diagnostic_notes: tuple[str, ...] = field(default_factory=tuple)


def build_target_industry_keywords(icp_industries: list[str]) -> list[str]:
    """Expand config ICP industry categories into string-matching keywords."""
    return icp_policy.build_icp_industry_keywords(icp_industries)


def has_upstream_company_admission(company: Dict) -> bool:
    """Return True when upstream pipeline stages already admitted the company."""
    if company.get("icp_qualified") == 1:
        return True
    return (company.get("status") or "").strip().lower() == "qualified"


def has_reliable_upstream_metadata(company: Dict, *, icp_config: dict) -> bool:
    """Return True when upstream admission exists and the same gate inputs are present."""
    if not has_upstream_company_admission(company):
        return False

    target_countries = icp_config.get("target_countries")
    country = (company.get("country") or "").strip().upper()
    industry = (company.get("industry") or "").strip()
    employee_count = company.get("employee_count")
    if not industry or not employee_count:
        return False

    if target_countries is not None and (not country or country not in target_countries):
        return False
    if not icp_policy.industry_matches_icp_keywords(industry, icp_config["target_industries"]):
        return False
    if employee_count < icp_config["min_employees"]:
        return False
    return True


def _evaluate_legacy_gate(
    company: Dict,
    *,
    icp_config: dict,
) -> Tuple[bool, List[str], List[ExcludeKeywordMatch], List[str]]:
    rejection_reasons = []
    exclude_matches = find_exclude_keyword_matches(company.get("name", ""), company.get("industry", ""), company.get("website", ""))
    diagnostic_notes: list[str] = []
    target_countries = icp_config.get("target_countries")

    country = (company.get("country") or "").strip().upper()
    if not country:
        diagnostic_notes.append("country_unknown")
    elif target_countries is not None and country not in target_countries:
        rejection_reasons.append(f"country={country}")
        diagnostic_notes.append("country_rejected")
        return False, rejection_reasons, tuple(exclude_matches), diagnostic_notes

    industry = company.get("industry", "").strip()
    if not icp_policy.industry_matches_icp_keywords(industry, icp_config["target_industries"]):
        rejection_reasons.append(f"industry={industry}")
        return False, rejection_reasons, tuple(exclude_matches), diagnostic_notes

    employee_count = company.get("employee_count")
    if not employee_count or employee_count < icp_config["min_employees"]:
        rejection_reasons.append(f"employee_count={employee_count}")
        return False, rejection_reasons, tuple(exclude_matches), diagnostic_notes

    for match in exclude_matches:
        if match.severity == "hard":
            rejection_reasons.append(match.reason_id)
            return False, rejection_reasons, tuple(exclude_matches), diagnostic_notes

    return True, [], tuple(exclude_matches), diagnostic_notes


def evaluate_signal_company_gate(company: Dict, *, icp_config: dict) -> Tuple[bool, List[str]]:
    """
    Evaluate whether the linked company should stay eligible for the signal.

    Normal path: trust upstream admission.
    Compatibility path: use the older broad ICP heuristics only when the
    company is not yet explicitly marked as admitted upstream.
    """
    if has_upstream_company_admission(company):
        if has_reliable_upstream_metadata(company, icp_config=icp_config):
            return True, []

    return legacy_company_admission_fallback(company, icp_config=icp_config)


def evaluate_signal_company_gate_with_diagnostics(company: Dict, *, icp_config: dict) -> SignalCompanyGateDecision:
    trusted_upstream = has_upstream_company_admission(company)
    reliable_upstream = has_reliable_upstream_metadata(company, icp_config=icp_config)

    if trusted_upstream and reliable_upstream:
        return SignalCompanyGateDecision(
            should_pass=True,
            validation_mode="skipped_due_to_upstream_acceptance",
            skipped_gates=("downstream_country_gate_skipped", "downstream_industry_gate_skipped"),
        )

    if trusted_upstream and not reliable_upstream:
        country = (company.get("country") or "").strip().upper()
        industry = (company.get("industry") or "").strip()
        employee_count = company.get("employee_count")
        reasons = []
        if not country or not industry or not employee_count:
            validation_mode = "revalidated_due_to_missing_upstream_metadata"
        else:
            validation_mode = "revalidated_due_to_new_evidence"
        passes, rejection_reasons, exclude_matches, diagnostic_notes = _evaluate_legacy_gate(
            company,
            icp_config=icp_config,
        )
        if not passes:
            reasons.extend(rejection_reasons)
        return SignalCompanyGateDecision(
            should_pass=passes,
            rejection_reasons=tuple(reasons),
            validation_mode=validation_mode,
            revalidated_gates=("downstream_country_gate_revalidated", "downstream_industry_gate_revalidated"),
            exclude_keyword_matches=tuple(exclude_matches),
            diagnostic_notes=tuple(diagnostic_notes),
        )

    passes, rejection_reasons, exclude_matches, diagnostic_notes = _evaluate_legacy_gate(company, icp_config=icp_config)
    return SignalCompanyGateDecision(
        should_pass=passes,
        rejection_reasons=tuple(rejection_reasons),
        validation_mode="legacy_validation",
        revalidated_gates=("downstream_country_gate_revalidated", "downstream_industry_gate_revalidated"),
        exclude_keyword_matches=tuple(exclude_matches),
        diagnostic_notes=tuple(diagnostic_notes),
    )


def legacy_company_admission_fallback(company: Dict, *, icp_config: dict) -> Tuple[bool, List[str]]:
    """
    Legacy compatibility fallback for older companies missing upstream
    admission markers.
    """
    passes, rejection_reasons, _exclude_matches, _diagnostic_notes = _evaluate_legacy_gate(
        company,
        icp_config=icp_config,
    )
    if passes:
        return True, []
    return False, [f"Legacy company admission rejected: {reason}" for reason in rejection_reasons]


def count_recent_company_contacts(
    company_id: int,
    *,
    active_outreach_statuses: Iterable[str] = CONTACT_CAP_ACTIVE_OUTREACH_STATUSES,
) -> int:
    """Count recent active outreach leads used by the company contact-cap policy."""
    conn = get_connection()
    cursor = conn.cursor()

    thirty_days_ago = (datetime.now() - timedelta(days=30)).isoformat()
    statuses = tuple(active_outreach_statuses)
    status_placeholders = ", ".join("?" for _ in statuses)
    cursor.execute(
        f"""
        SELECT COUNT(*) FROM leads
        WHERE company_id = ?
          AND status IN ({status_placeholders})
          AND found_via_lusha_at >= ?
        """,
        (company_id, *statuses, thirty_days_ago),
    )

    count = cursor.fetchone()[0]
    conn.close()
    return count


def check_contact_limit(
    company_id: int,
    *,
    max_contacts_per_30_days: int,
    active_outreach_statuses: Iterable[str] = CONTACT_CAP_ACTIVE_OUTREACH_STATUSES,
) -> bool:
    """Check the company contact cap against recent active outreach leads."""
    count = count_recent_company_contacts(
        company_id,
        active_outreach_statuses=active_outreach_statuses,
    )
    return count < max_contacts_per_30_days


def record_rejection(signal_id: int, reasons: List[str]):
    """Record why a signal/company combination was rejected."""
    conn = get_connection()
    cursor = conn.cursor()
    reason_text = " | ".join(reasons)
    transition_reject_signal(cursor, signal_id, reason=reason_text)
    conn.commit()
    conn.close()


def update_company_status(company_id: int, status: str):
    """Apply the downstream lifecycle status expected by later stages."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        UPDATE companies
        SET status = ?, updated_at = ?
        WHERE id = ?
        """,
        (status, datetime.now().isoformat(), company_id),
    )
    conn.commit()
    conn.close()
