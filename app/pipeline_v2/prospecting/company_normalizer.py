from __future__ import annotations

from typing import Optional

from config import ICP_SEGMENTS
from app.pipeline_v2.common.models import Candidate
from app.pipeline_v2.prospecting.field_extractors import (
    extract_company_candidate_id,
    extract_company_size_value,
    extract_industry_group_description,
    first_nonempty,
    normalize_country_iso,
    parse_employee_count,
)
from app.domain.companies.domain_resolution import resolve_company_domain
from app.domain.icp.industry_mapping import normalize_industry_bucket


def resolve_company_segment(company: dict, default_segment: str = "") -> str:
    """Infer an ICP segment for downstream messaging when explicit data is missing."""
    explicit = (company.get("icp_segment") or "").strip()
    if explicit in ICP_SEGMENTS:
        return explicit

    from app.pipeline_v2.prospecting.prefilters import classify_candidate_segment

    employee_count = parse_employee_count(company.get("employee_count"))
    segment, _source = classify_candidate_segment(
        employee_count,
        company.get("description") or company.get("companyDescription") or "",
        company.get("name") or company.get("company_name") or company.get("companyName") or "",
        company.get("industry") or company.get("companyMainIndustry") or "",
        company.get("notes") or "",
    )
    if segment in ICP_SEGMENTS:
        return segment
    if default_segment in ICP_SEGMENTS:
        return default_segment
    return segment or default_segment or "unknown"


def _extract_company_id(raw_search: dict, raw_enrich: dict, search_company: dict, enrich_company: dict) -> str:
    return extract_company_candidate_id(
        raw_enrich.get("companyId"),
        raw_enrich.get("id"),
        enrich_company.get("companyId"),
        enrich_company.get("id"),
        raw_search.get("companyId"),
        raw_search.get("id"),
        search_company.get("companyId"),
        search_company.get("id"),
    )


def _extract_company_name(raw_search: dict, raw_enrich: dict, search_company: dict, enrich_company: dict) -> str:
    return first_nonempty(
        raw_enrich.get("name"),
        enrich_company.get("name"),
        raw_search.get("companyName"),
        raw_search.get("name"),
        search_company.get("name"),
    )


def _extract_company_domain_resolution(
    raw_search: dict,
    raw_enrich: dict,
    search_company: dict,
    enrich_company: dict,
    company_name: str,
):
    return resolve_company_domain(
        first_nonempty(
            raw_enrich.get("fqdn"),
            raw_enrich.get("domain"),
            raw_enrich.get("website"),
            enrich_company.get("fqdn"),
            enrich_company.get("domain"),
            enrich_company.get("website"),
            raw_search.get("fqdn"),
            raw_search.get("domain"),
            raw_search.get("website"),
            raw_search.get("companyWebsite"),
            search_company.get("fqdn"),
            search_company.get("domain"),
            search_company.get("website"),
        ),
        company_name=company_name,
    )


def _extract_country(raw_search: dict, raw_enrich: dict, search_company: dict, enrich_company: dict) -> str:
    return normalize_country_iso(
        first_nonempty(
            raw_enrich.get("countryIso"),
            raw_enrich.get("countryIso2"),
            raw_enrich.get("country"),
            raw_enrich.get("hqCountry"),
            raw_enrich.get("hqCountryIso"),
            enrich_company.get("countryIso"),
            enrich_company.get("countryIso2"),
            enrich_company.get("country"),
            enrich_company.get("hqCountry"),
            raw_search.get("companyCountryIso"),
            raw_search.get("countryIso"),
            raw_search.get("companyCountry"),
            raw_search.get("country"),
            raw_search.get("location"),
            raw_search.get("companyLocation"),
            enrich_company.get("location"),
            enrich_company.get("companyLocation"),
            search_company.get("location"),
            (enrich_company.get("companyLocations") or [{}])[0].get("countryIso2"),
            (enrich_company.get("companyLocations") or [{}])[0].get("country"),
        )
    )


def _extract_employee_count(
    raw_search: dict,
    raw_enrich: dict,
    search_company: dict,
    enrich_company: dict,
    search_company_size: dict,
    enrich_company_size: dict,
) -> Optional[int]:
    return parse_employee_count(
        first_nonempty(
            raw_enrich.get("employeesCount"),
            raw_enrich.get("employeeCount"),
            raw_enrich.get("companyEmployeesCount"),
            raw_enrich.get("employeesInLinkedIn"),
            raw_enrich.get("employeesInLinkedin"),
            raw_enrich.get("employeeCountInLinkedin"),
            raw_enrich.get("employeesOnLinkedin"),
            extract_company_size_value(enrich_company_size, "employeesInLinkedIn"),
            extract_company_size_value(enrich_company_size, "employeesInLinkedin"),
            extract_company_size_value(enrich_company_size, "employeeCountInLinkedin"),
            enrich_company.get("employeesCount"),
            enrich_company.get("employeeCount"),
            enrich_company.get("employeesInLinkedIn"),
            enrich_company.get("employeesInLinkedin"),
            enrich_company.get("employeeCountInLinkedin"),
            raw_search.get("companyEmployeesCount"),
            raw_search.get("employeesCount"),
            raw_search.get("employeeCount"),
            raw_search.get("employeesInLinkedIn"),
            raw_search.get("employeesInLinkedin"),
            raw_search.get("employeeCountInLinkedin"),
            raw_search.get("employeesOnLinkedin"),
            extract_company_size_value(search_company_size, "employeesInLinkedIn"),
            extract_company_size_value(search_company_size, "employeesInLinkedin"),
            extract_company_size_value(search_company_size, "employeeCountInLinkedin"),
            search_company.get("employeesCount"),
            search_company.get("employeeCount"),
            search_company.get("employeesInLinkedIn"),
            search_company.get("employeesInLinkedin"),
            search_company.get("employeeCountInLinkedin"),
        )
    )


def _extract_description(raw_search: dict, raw_enrich: dict, search_company: dict, enrich_company: dict) -> str:
    return first_nonempty(
        raw_enrich.get("description"),
        raw_enrich.get("summary"),
        raw_enrich.get("about"),
        enrich_company.get("description"),
        enrich_company.get("summary"),
        enrich_company.get("about"),
        raw_search.get("companyDescription"),
        raw_search.get("description"),
        search_company.get("description"),
    )


def _extract_website(raw_search: dict, raw_enrich: dict, enrich_company: dict) -> str:
    return first_nonempty(
        raw_enrich.get("website"),
        enrich_company.get("website"),
        raw_search.get("website"),
        raw_search.get("companyWebsite"),
    )


def normalize_company_candidate(raw_search: dict, raw_enrich: Optional[dict] = None) -> dict:
    """Normalize sparse search payloads and richer enrich payloads into one company shape."""
    raw_search = raw_search or {}
    raw_enrich = raw_enrich or {}
    search_company = raw_search.get("company") or {}
    enrich_data = raw_enrich.get("data") or {}
    enrich_company = raw_enrich.get("company") or enrich_data.get("company") or {}
    enrich_company_size = (
        raw_enrich.get("companySize")
        or raw_enrich.get("company_size")
        or enrich_company.get("companySize")
        or enrich_company.get("company_size")
        or {}
    )
    search_company_size = (
        raw_search.get("companySize")
        or raw_search.get("company_size")
        or search_company.get("companySize")
        or search_company.get("company_size")
        or {}
    )
    enrich_industry_details = (
        raw_enrich.get("industryPrimaryGroupDetails")
        or enrich_company.get("industryPrimaryGroupDetails")
        or {}
    )
    company_name = _extract_company_name(raw_search, raw_enrich, search_company, enrich_company)
    domain_resolution = _extract_company_domain_resolution(
        raw_search,
        raw_enrich,
        search_company,
        enrich_company,
        company_name,
    )
    industry_raw = first_nonempty(
        raw_enrich.get("mainIndustry"),
        raw_enrich.get("industry"),
        raw_enrich.get("subIndustry"),
        enrich_company.get("mainIndustry"),
        enrich_company.get("industry"),
        enrich_company.get("subIndustry"),
        extract_industry_group_description(enrich_industry_details),
        raw_search.get("companyMainIndustry"),
        raw_search.get("mainIndustry"),
        raw_search.get("companyIndustry"),
        raw_search.get("industry"),
        raw_search.get("companySubIndustry"),
        search_company.get("mainIndustry"),
        search_company.get("industry"),
        search_company.get("subIndustry"),
    )
    industry_resolution = normalize_industry_bucket(industry_raw)

    return {
        "company_id": _extract_company_id(raw_search, raw_enrich, search_company, enrich_company),
        "company_name": company_name,
        "company_domain": domain_resolution.lookup_domain,
        "raw_company_domain": domain_resolution.raw_domain,
        "canonical_company_domain": domain_resolution.canonical_domain,
        "domain_resolution_reason": domain_resolution.reason,
        "suspicious_domain": domain_resolution.suspicious_domain,
        "industry": industry_resolution.bucket or industry_raw,
        "industry_raw": industry_raw,
        "normalized_industry_bucket": industry_resolution.bucket or industry_raw,
        "employee_count": _extract_employee_count(
            raw_search,
            raw_enrich,
            search_company,
            enrich_company,
            search_company_size,
            enrich_company_size,
        ),
        "country": _extract_country(raw_search, raw_enrich, search_company, enrich_company),
        "description": _extract_description(raw_search, raw_enrich, search_company, enrich_company),
        "website": _extract_website(raw_search, raw_enrich, enrich_company),
    }


def candidate_from_raw(raw_search: dict, raw_enrich: Optional[dict] = None) -> Optional[Candidate]:
    """Build a Candidate from raw Lusha search/enrich payloads."""
    normalized = normalize_company_candidate(raw_search, raw_enrich)
    if not normalized.get("company_name") and not normalized.get("company_domain"):
        return None
    return Candidate(
        company_id=normalized.get("company_id") or "",
        company_name=normalized.get("company_name") or "",
        company_domain=normalized.get("company_domain") or "",
        raw_company_domain=normalized.get("raw_company_domain") or "",
        canonical_company_domain=normalized.get("canonical_company_domain") or "",
        domain_resolution_reason=normalized.get("domain_resolution_reason") or "",
        suspicious_domain=bool(normalized.get("suspicious_domain")),
        industry=normalized.get("industry") or "",
        industry_raw=normalized.get("industry_raw") or "",
        normalized_industry_bucket=normalized.get("normalized_industry_bucket") or "",
        employee_count=normalized.get("employee_count"),
        country=normalized.get("country") or "",
        description=normalized.get("description") or "",
        website=normalized.get("website") or "",
    )


def update_candidate_from_enrich(c: Candidate, raw_search: dict, raw_enrich: dict) -> None:
    """Merge enrich payload data into an existing Candidate in-place."""
    normalized = normalize_company_candidate(raw_search, raw_enrich)
    if normalized.get("company_name"):
        c.company_name = normalized["company_name"]
    if normalized.get("company_domain"):
        c.company_domain = normalized["company_domain"]
        c.canonical_company_domain = normalized.get("canonical_company_domain") or normalized["company_domain"]
    if normalized.get("raw_company_domain"):
        c.raw_company_domain = normalized["raw_company_domain"]
    if normalized.get("domain_resolution_reason"):
        c.domain_resolution_reason = normalized["domain_resolution_reason"]
    c.suspicious_domain = bool(normalized.get("suspicious_domain")) or c.suspicious_domain
    c.industry = normalized.get("industry") or c.industry
    if normalized.get("industry_raw"):
        c.industry_raw = normalized["industry_raw"]
    if normalized.get("normalized_industry_bucket"):
        c.normalized_industry_bucket = normalized["normalized_industry_bucket"]
    if normalized.get("employee_count") is not None:
        c.employee_count = normalized["employee_count"]
    c.country = normalized.get("country") or c.country
    c.description = normalized.get("description") or c.description
    c.website = normalized.get("website") or c.website


def company_candidate_dedupe_key(raw_candidate: dict) -> str:
    normalized = normalize_company_candidate(raw_candidate)
    if normalized.get("company_id"):
        return f"id:{normalized['company_id']}"
    if normalized.get("company_domain"):
        return f"domain:{normalized['company_domain']}"
    name = (normalized.get("company_name") or "").strip().lower()
    country = (normalized.get("country") or "").strip().upper()
    if name and country:
        return f"name-country:{name}|{country}"
    if name:
        return f"name:{name}"
    return ""
