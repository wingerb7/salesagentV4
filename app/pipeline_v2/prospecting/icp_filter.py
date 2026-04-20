from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from config import ICP_MIN_EMPLOYEES, get_active_countries
from app.pipeline_v2.common.decisions import (
    REJECT_KNOWN_DOMAIN,
    REJECT_KNOWN_NAME,
    REJECT_SERVICE_FIRM,
)
from app.pipeline_v2.prospecting.config_icp_rules import (
    ENTERPRISE_SECTOR_TERMS,
    MID_MARKET_TEXT_HINTS,
    MULTINATIONAL_TEXT_HINTS,
)
from app.pipeline_v2.prospecting.config_lusha_mappings import TARGET_INDUSTRY_LABELS
from app.pipeline_v2.prospecting.field_extractors import (
    normalize_company_domain,
    normalize_company_name,
)
from app.domain.icp.exclusions import find_exclude_keyword_matches
from app.domain.icp.industry_mapping import normalize_industry_bucket
from app.pipeline_v2.prospecting.theme_scorer import service_firm_exclusion


@dataclass(slots=True)
class PrefilterResult:
    accepted: bool
    reason: str = ""
    accept_decision: str = ""
    exclusion_matches: list[str] = field(default_factory=list)
    end_client_override_applied: bool = False
    theme_match_score: float = 0.0
    theme_match_keywords: list[str] = field(default_factory=list)
    filtered_by_theme_match: bool = False


def industry_allowed(industry: str) -> bool:
    resolution = normalize_industry_bucket(industry or "")
    if not resolution.bucket:
        return True
    def _normalize_label(value: str) -> str:
        normalized = (value or "").strip().lower()
        normalized = re.sub(r"[^a-z0-9]+", " ", normalized)
        return re.sub(r"\s+", " ", normalized).strip()

    allowed = {_normalize_label(label) for label in TARGET_INDUSTRY_LABELS}
    bucket_text = _normalize_label(resolution.bucket)
    raw_text = _normalize_label(resolution.normalized_industry)
    return bucket_text in allowed or raw_text in allowed


def has_strong_enterprise_evidence(*texts: str) -> tuple[bool, str]:
    """Return (True, matching_term) when name or industry signals enterprise scale."""
    haystack = " ".join((text or "").strip().lower() for text in texts if text)
    if not haystack:
        return False, ""
    for term in ENTERPRISE_SECTOR_TERMS:
        if re.search(rf"\b{re.escape(term)}\b", haystack):
            return True, term
    return False, ""


def infer_segment_from_text(*texts: str) -> Optional[str]:
    haystack = " ".join((text or "").strip().lower() for text in texts if text).strip()
    if not haystack:
        return None

    multinational_hits = sum(1 for hint in MULTINATIONAL_TEXT_HINTS if hint in haystack)
    mid_market_hits = sum(1 for hint in MID_MARKET_TEXT_HINTS if hint in haystack)

    if multinational_hits > mid_market_hits and multinational_hits > 0:
        return "multinational"
    if mid_market_hits > multinational_hits and mid_market_hits > 0:
        return "mid_market"
    return None


def classify_candidate_segment(
    employee_count: Optional[int],
    *texts: str,
) -> tuple[Optional[str], str]:
    if employee_count is not None:
        if employee_count < ICP_MIN_EMPLOYEES:
            return None, "employee_count"
        if employee_count <= 2000:
            return "mid_market", "employee_count"
        return "multinational", "employee_count"

    inferred = infer_segment_from_text(*texts)
    if inferred:
        return inferred, "text_inference"
    enterprise_hit, _ = has_strong_enterprise_evidence(*texts)
    if enterprise_hit:
        return "multinational", "enterprise_inferred"
    return "unknown", "unknown_missing_data"


def assign_icp_segment(employee_count: Optional[int]) -> Optional[str]:
    segment, _source = classify_candidate_segment(employee_count)
    return segment


def novelty_reject_reason(candidate: dict, known_domains: set[str], known_names: set[str]) -> str:
    domain = normalize_company_domain(candidate.get("company_domain", ""))
    if domain and domain in known_domains:
        return REJECT_KNOWN_DOMAIN
    name = normalize_company_name(candidate.get("company_name", ""))
    if name and name in known_names:
        return REJECT_KNOWN_NAME
    return ""


def passes_hard_icp(candidate: dict) -> PrefilterResult:
    company_name = (candidate.get("company_name") or "").lower()
    description = (candidate.get("description") or "").lower()
    exclude_matches = find_exclude_keyword_matches(company_name, description, candidate.get("industry") or "")
    candidate["exclude_keyword_matches"] = [match.reason_id for match in exclude_matches]
    candidate["exclude_keyword_soft_matches"] = [
        match.reason_id for match in exclude_matches if match.severity == "soft"
    ]
    hard_exclude_matches = [match for match in exclude_matches if match.severity == "hard"]
    if hard_exclude_matches:
        return PrefilterResult(
            accepted=False,
            reason=hard_exclude_matches[0].reason_id,
        )

    exclude_service_firm, exclusion_matches, end_client_override_applied = service_firm_exclusion(candidate)
    candidate["service_firm_exclusion_matches"] = exclusion_matches
    candidate["end_client_override_applied"] = end_client_override_applied
    if exclude_service_firm:
        return PrefilterResult(
            accepted=False,
            reason=REJECT_SERVICE_FIRM,
            exclusion_matches=exclusion_matches,
            end_client_override_applied=end_client_override_applied,
        )

    active_countries = get_active_countries()
    country = (candidate.get("country") or "").upper()
    if active_countries is not None and country and country not in active_countries:
        return PrefilterResult(accepted=False, reason=f"country={country}")

    industry_raw = (
        candidate.get("industry_raw")
        or candidate.get("industry")
        or candidate.get("companyMainIndustry")
        or candidate.get("mainIndustry")
        or ""
    )
    industry_resolution = normalize_industry_bucket(industry_raw)
    candidate["industry_raw"] = industry_raw
    candidate["normalized_industry_bucket"] = industry_resolution.bucket or industry_raw
    candidate["industry"] = industry_resolution.bucket or industry_raw
    if industry_raw and not industry_allowed(industry_raw):
        return PrefilterResult(accepted=False, reason=f"industry={industry_raw}")

    employee_count = candidate.get("employee_count")
    if employee_count and employee_count < ICP_MIN_EMPLOYEES:
        return PrefilterResult(accepted=False, reason=f"employee_count={employee_count}")

    if "icp_segment" not in candidate or "icp_segment_source" not in candidate:
        segment, source = classify_candidate_segment(employee_count)
        candidate["icp_segment"] = segment
        candidate["icp_segment_source"] = source
    if not candidate.get("icp_segment"):
        return PrefilterResult(accepted=False, reason=f"employee_count={employee_count}")

    return PrefilterResult(
        accepted=True,
        exclusion_matches=list(candidate.get("service_firm_exclusion_matches") or []),
        end_client_override_applied=bool(candidate.get("end_client_override_applied")),
    )
