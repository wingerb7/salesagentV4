"""
Company normalization helpers for prospecting_v2.

Compatibility facade for normalization exports used by the search client,
store, flow, and scoring layers.
"""
from __future__ import annotations

from app.pipeline_v2.prospecting.company_normalizer import (
    candidate_from_raw,
    company_candidate_dedupe_key,
    normalize_company_candidate,
    resolve_company_segment,
    update_candidate_from_enrich,
)
from app.pipeline_v2.prospecting.config_lusha_mappings import (
    ICP_TO_LUSHA_INDUSTRIES,
    ISO_TO_COUNTRY_NAME,
    LUSHA_COMPANY_SIZES,
    LUSHA_COUNTRIES,
    LUSHA_INDUSTRIES,
    TARGET_INDUSTRY_LABELS,
)
from app.pipeline_v2.prospecting.field_extractors import (
    extract_company_candidate_id,
    extract_company_size_value,
    extract_industry_group_description,
    first_nonempty,
    normalize_company_domain,
    normalize_company_name,
    normalize_country_iso,
    parse_employee_count,
)

__all__ = [
    "ICP_TO_LUSHA_INDUSTRIES",
    "ISO_TO_COUNTRY_NAME",
    "LUSHA_COMPANY_SIZES",
    "LUSHA_COUNTRIES",
    "LUSHA_INDUSTRIES",
    "TARGET_INDUSTRY_LABELS",
    "candidate_from_raw",
    "company_candidate_dedupe_key",
    "extract_company_candidate_id",
    "extract_company_size_value",
    "extract_industry_group_description",
    "first_nonempty",
    "normalize_company_candidate",
    "normalize_company_domain",
    "normalize_company_name",
    "normalize_country_iso",
    "parse_employee_count",
    "resolve_company_segment",
    "update_candidate_from_enrich",
]
