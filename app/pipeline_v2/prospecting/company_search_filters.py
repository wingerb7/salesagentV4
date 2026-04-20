from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from config import ICP_SEGMENTS

from app.pipeline_v2.prospecting.config_lusha_mappings import ISO_TO_COUNTRY_NAME
from app.pipeline_v2.prospecting.lusha_company_filter_resolver import (
    IndustryResolution,
    LocationResolution,
    SizeRangeResolution,
    fetch_company_industries_catalog,
    fetch_company_sizes_catalog,
    load_company_filter_catalog as load_company_filter_catalog_from_sources,
    load_company_industries_catalog,
    load_company_sizes_catalog,
    resolve_company_location_query,
    resolve_company_main_industries,
    resolve_company_size_ranges,
)
_VALID_SEARCH_MODES = {"legacy_text_only", "hybrid_filter_text", "filter_first", "filter_only_structured"}
_FILTER_ONLY_VARIANT_SUFFIX = "__structured"
_LARGE_EMPLOYEE_MAX = 999999
_LARGE_REVENUE_MAX = 999999999999


@dataclass(frozen=True, slots=True)
class NormalizedCompanySearchFilters:
    include: dict[str, Any] = field(default_factory=dict)
    configured_location_texts: tuple[str, ...] = ()
    configured_size_values: tuple[Any, ...] = ()
    configured_main_industry_values: tuple[Any, ...] = ()
    unresolved_location_texts: tuple[str, ...] = ()
    unresolved_size_values: tuple[str, ...] = ()
    size_resolution_summary: tuple[str, ...] = ()
    location_resolution_summary: tuple[str, ...] = ()
    industry_resolution_summary: tuple[str, ...] = ()
    unresolved_main_industry_labels: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CompanySearchRequestPlan:
    search_mode: str
    filters_summary: str
    emitted_fields: tuple[str, ...]
    include: dict[str, Any] = field(default_factory=dict)
    payload: dict[str, Any] | None = None
    industry_resolution_succeeded: bool = True
    skip_reason: str = ""
    size_resolution_summary: str = ""
    location_resolution_summary: str = ""
    industry_resolution_summary: str = ""


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower()).strip("_")
    return slug or "profile"


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [item for item in value]
    return [value]


def _stable_key(value: Any) -> str:
    if isinstance(value, (dict, list, tuple)):
        try:
            return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
        except TypeError:
            return str(value)
    return str(value)


def _dedupe_preserve_order(values: Iterable[Any]) -> list[Any]:
    seen: set[str] = set()
    deduped: list[Any] = []
    for value in values:
        if value is None:
            continue
        key = _stable_key(value)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(value)
    return deduped


def _collect_profile_values(profile: dict, *keys: str) -> list[Any]:
    values: list[Any] = []
    for source in (
        profile,
        profile.get("search_filters") if isinstance(profile.get("search_filters"), dict) else {},
        profile.get("company_search_filters") if isinstance(profile.get("company_search_filters"), dict) else {},
    ):
        if not isinstance(source, dict):
            continue
        for key in keys:
            values.extend(_as_list(source.get(key)))
    return _dedupe_preserve_order(values)


def _normalize_country_name(value: str) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        return ""
    upper = cleaned.upper()
    if upper in ISO_TO_COUNTRY_NAME:
        return ISO_TO_COUNTRY_NAME[upper]
    return cleaned


def _normalize_location_entry(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        location: dict[str, Any] = {}
        country = value.get("country") or value.get("countryIso") or value.get("countryIso2")
        if country:
            normalized_country = _normalize_country_name(str(country))
            if normalized_country:
                location["country"] = normalized_country
        for key in ("city", "state", "region", "postalCode"):
            entry_value = value.get(key)
            if entry_value is not None and str(entry_value).strip():
                location[key] = str(entry_value).strip()
        return location or None

    cleaned = str(value or "").strip()
    if not cleaned:
        return None
    return {"country": _normalize_country_name(cleaned)}


def _normalize_locations(profile: dict) -> list[dict[str, Any]]:
    locations: list[dict[str, Any]] = []
    raw_values = _collect_profile_values(profile, "countries", "country_codes", "country_scope", "locations")
    for value in raw_values:
        location = _normalize_location_entry(value)
        if location:
            locations.append(location)
    return _dedupe_preserve_order(locations)


def _normalize_size_bucket(value: Any) -> dict[str, int] | None:
    if isinstance(value, dict):
        bucket: dict[str, int] = {}
        for key in ("min", "max", "employee_min", "employee_max"):
            entry_value = value.get(key)
            if entry_value is None:
                continue
            try:
                bucket["min" if key in {"min", "employee_min"} else "max"] = int(entry_value)
            except (TypeError, ValueError):
                continue
        return bucket or None

    if isinstance(value, str):
        bucket_name = value.strip()
        if bucket_name in ICP_SEGMENTS:
            segment = ICP_SEGMENTS[bucket_name]
            return {
                "min": int(segment["employee_min"]),
                "max": int(segment["employee_max"] or _LARGE_EMPLOYEE_MAX),
            }
        if "-" in bucket_name:
            left, right = bucket_name.split("-", 1)
            try:
                return {"min": int(left.strip()), "max": int(right.strip())}
            except (TypeError, ValueError):
                return None
    if isinstance(value, (list, tuple)) and len(value) == 2:
        try:
            return {"min": int(value[0]), "max": int(value[1])}
        except (TypeError, ValueError):
            return None
    return None


def _normalize_range_list(profile: dict, *keys: str, default_max: int | None = None) -> list[dict[str, int]]:
    normalized: list[dict[str, int]] = []
    for value in _collect_profile_values(profile, *keys):
        bucket = _normalize_size_bucket(value)
        if bucket is None:
            if isinstance(value, dict):
                bucket = {}
                for key in ("min", "max"):
                    entry_value = value.get(key)
                    if entry_value is None:
                        continue
                    try:
                        bucket[key] = int(entry_value)
                    except (TypeError, ValueError):
                        continue
                if default_max is not None and "max" not in bucket and "min" in bucket:
                    bucket["max"] = default_max
                if not bucket:
                    continue
            else:
                continue
        if "min" not in bucket and "max" not in bucket:
            continue
        if "max" not in bucket and default_max is not None:
            bucket["max"] = default_max
        normalized.append(bucket)
    return _dedupe_preserve_order(normalized)


def _normalize_code_list(profile: dict, *keys: str) -> list[int | str]:
    normalized: list[int | str] = []
    for value in _collect_profile_values(profile, *keys):
        if value is None:
            continue
        if isinstance(value, int):
            normalized.append(value)
            continue
        if isinstance(value, str):
            cleaned = value.strip()
            if not cleaned:
                continue
            try:
                normalized.append(int(cleaned))
            except ValueError:
                normalized.append(cleaned)
            continue
        normalized.append(value)
    return _dedupe_preserve_order(normalized)


def _normalize_text_terms(profile: dict, *keys: str) -> list[str]:
    normalized: list[str] = []
    for value in _collect_profile_values(profile, *keys):
        cleaned = str(value or "").strip()
        if cleaned:
            normalized.append(cleaned)
    return _dedupe_preserve_order(normalized)


def _configured_location_values(profile: dict) -> tuple[Any, ...]:
    return tuple(_collect_profile_values(profile, "countries", "country_codes", "country_scope", "locations"))


def _configured_size_values(profile: dict) -> tuple[Any, ...]:
    return tuple(
        _collect_profile_values(
            profile,
            "company_size_ranges",
            "company_sizes",
            "size_ranges",
            "sizes",
        )
    )


def _configured_main_industry_values(profile: dict) -> tuple[Any, ...]:
    return tuple(
        _collect_profile_values(
            profile,
            "industries",
            "industry_ids",
            "main_industry_ids",
            "main_industries_ids",
            "industry_labels",
        )
    )


def load_company_filter_catalog(path: str | None = None) -> dict[str, Any]:
    return load_company_filter_catalog_from_sources(path)


def _normalize_configured_location_texts(profile: dict) -> tuple[str, ...]:
    texts: list[str] = []
    for value in _configured_location_values(profile):
        cleaned = str(value or "").strip()
        if cleaned:
            texts.append(cleaned)
    return tuple(_dedupe_preserve_order(texts))


def _normalize_configured_size_values(profile: dict) -> tuple[Any, ...]:
    return tuple(_dedupe_preserve_order(_configured_size_values(profile)))


def _normalize_configured_industry_values(profile: dict) -> tuple[Any, ...]:
    return tuple(_dedupe_preserve_order(_configured_main_industry_values(profile)))


def _load_or_fetch_company_sizes_catalog(
    *,
    api_key: str | None = None,
    requests_module=None,
) -> tuple[dict[str, int], ...]:
    catalog = load_company_sizes_catalog()
    if catalog:
        return catalog
    if requests_module is None:
        import requests as requests_module  # local import to keep the module testable
    try:
        return fetch_company_sizes_catalog(api_key=api_key, requests_module=requests_module)
    except Exception:
        return ()


def _load_or_fetch_company_industries_catalog(
    *,
    api_key: str | None = None,
    requests_module=None,
) -> tuple[dict[str, Any], ...]:
    catalog = load_company_industries_catalog()
    if catalog:
        return catalog
    if requests_module is None:
        import requests as requests_module  # local import to keep the module testable
    try:
        return fetch_company_industries_catalog(api_key=api_key, requests_module=requests_module)
    except Exception:
        return ()


def normalize_company_search_filters(
    profile: dict,
    *,
    api_key: str | None = None,
    requests_module=None,
) -> NormalizedCompanySearchFilters:
    if requests_module is None:
        import requests as requests_module  # local import to keep the module testable

    include: dict[str, Any] = {}
    configured_locations = _normalize_configured_location_texts(profile)
    location_resolutions = []
    for value in configured_locations:
        resolution = resolve_company_location_query(
            value,
            api_key=api_key,
            requests_module=requests_module,
        )
        location_resolutions.append(resolution)
    resolved_locations = [resolution.emitted for resolution in location_resolutions if resolution.resolved and resolution.emitted]
    if resolved_locations:
        include["locations"] = resolved_locations
    unresolved_locations = tuple(
        resolution.input_text for resolution in location_resolutions if not resolution.resolved and resolution.input_text
    )

    configured_sizes = _normalize_configured_size_values(profile)
    size_catalog = _load_or_fetch_company_sizes_catalog(api_key=api_key, requests_module=requests_module)
    size_resolutions = resolve_company_size_ranges(configured_sizes, sizes_catalog=size_catalog)
    resolved_sizes = [resolution.emitted for resolution in size_resolutions if resolution.resolved and resolution.emitted]
    if resolved_sizes:
        include["sizes"] = resolved_sizes
    unresolved_sizes = tuple(
        f"{resolution.configured.get('min', '')}-{resolution.configured.get('max', '')}"
        for resolution in size_resolutions
        if not resolution.resolved and resolution.configured
    )

    revenue_ranges = _normalize_range_list(
        profile,
        "revenue_ranges",
        "revenues",
        default_max=_LARGE_REVENUE_MAX,
    )
    if revenue_ranges:
        include["revenues"] = revenue_ranges

    configured_industries = _normalize_configured_industry_values(profile)
    industries_catalog = _load_or_fetch_company_industries_catalog(api_key=api_key, requests_module=requests_module)
    industry_resolutions = resolve_company_main_industries(configured_industries, industries_catalog=industries_catalog)
    resolved_main_industry_ids = [
        resolution.main_industry_id
        for resolution in industry_resolutions
        if resolution.resolved and resolution.main_industry_id is not None
    ]
    if resolved_main_industry_ids:
        include["mainIndustriesIds"] = resolved_main_industry_ids

    unresolved_main = tuple(
        resolution.configured_label
        for resolution in industry_resolutions
        if not resolution.resolved and resolution.configured_label
    )

    return NormalizedCompanySearchFilters(
        include=include,
        configured_location_texts=configured_locations,
        configured_size_values=configured_sizes,
        configured_main_industry_values=configured_industries,
        unresolved_location_texts=tuple(_dedupe_preserve_order(unresolved_locations)),
        unresolved_size_values=tuple(_dedupe_preserve_order(unresolved_sizes)),
        size_resolution_summary=tuple(
            f"configured={resolution.configured.get('min', '')}-{resolution.configured.get('max', '')} "
            f"matched={resolution.matched.get('min', '')}-{resolution.matched.get('max', '')}"
            if resolution.resolved and resolution.matched
            else f"configured={resolution.configured.get('min', '')}-{resolution.configured.get('max', '')} unresolved"
            for resolution in size_resolutions
            if resolution.configured
        ),
        location_resolution_summary=tuple(
            f"input={resolution.input_text} matched={json.dumps(resolution.matched, ensure_ascii=False, sort_keys=True)}"
            if resolution.resolved and resolution.matched
            else f"input={resolution.input_text} unresolved"
            for resolution in location_resolutions
            if resolution.input_text
        ),
        industry_resolution_summary=tuple(
            f"configured={resolution.configured_label} matched_main_industry={resolution.matched_main_industry} "
            f"resolved_main_industry_id={resolution.main_industry_id}"
            if resolution.resolved and resolution.main_industry_id is not None
            else f"configured={resolution.configured_label} unresolved"
            for resolution in industry_resolutions
            if resolution.configured_label
        ),
        unresolved_main_industry_labels=tuple(_dedupe_preserve_order(unresolved_main)),
    )


def profile_has_structured_company_filters(profile: dict) -> bool:
    return bool(
        _configured_location_values(profile)
        or _configured_size_values(profile)
        or _configured_main_industry_values(profile)
        or _collect_profile_values(profile, "revenue_ranges", "revenues")
    )


def profile_search_mode(profile: dict) -> str:
    explicit_mode = str(profile.get("search_mode") or profile.get("search_strategy") or "").strip().lower()
    if explicit_mode in _VALID_SEARCH_MODES:
        return explicit_mode

    has_structured = profile_has_structured_company_filters(profile)
    has_text = any(
        str(variant.get("search_text") or "").strip()
        for variant in (profile.get("query_variants") or [])
        if isinstance(variant, dict)
    )
    if has_structured and has_text:
        return "hybrid_filter_text"
    if has_structured:
        return "filter_first"
    return "legacy_text_only"


def profile_query_variants(profile: dict) -> list[dict[str, str]]:
    if profile_search_mode(profile) == "filter_only_structured":
        if not profile_has_structured_company_filters(profile):
            return []
        profile_name = _slugify(profile.get("name", "profile"))
        return [
            {
                "label": f"{profile_name}{_FILTER_ONLY_VARIANT_SUFFIX}",
                "family": "structured_filters",
                "search_text": "",
            }
        ]

    variants = [dict(variant) for variant in (profile.get("query_variants") or []) if isinstance(variant, dict)]
    if variants:
        return variants

    if not profile_has_structured_company_filters(profile):
        return []

    profile_name = _slugify(profile.get("name", "profile"))
    return [
        {
            "label": f"{profile_name}{_FILTER_ONLY_VARIANT_SUFFIX}",
            "family": "structured_filters",
            "search_text": "",
        }
    ]


def profile_search_skip_reason(
    profile: dict,
    *,
    api_key: str | None = None,
    requests_module=None,
    normalized: NormalizedCompanySearchFilters | None = None,
) -> str:
    if profile_search_mode(profile) != "filter_only_structured":
        return ""

    normalized = normalized or normalize_company_search_filters(
        profile,
        api_key=api_key,
        requests_module=requests_module,
    )
    if _configured_location_values(profile) and normalized.unresolved_location_texts:
        return "location_resolution_required_for_filter_only"
    if _configured_size_values(profile) and normalized.unresolved_size_values:
        return "size_resolution_required_for_filter_only"
    if _configured_main_industry_values(profile) and normalized.unresolved_main_industry_labels:
        return "industry_resolution_required_for_filter_only"
    return ""


def profile_variant_labels(profile: dict) -> list[str]:
    return [
        str(variant.get("label", "")).strip()
        for variant in profile_query_variants(profile)
        if str(variant.get("label", "")).strip()
    ]


def summarize_applied_filters(
    profile: dict,
    *,
    normalized: NormalizedCompanySearchFilters | None = None,
) -> str:
    parts: list[str] = []

    location_texts = _configured_location_values(profile)
    if location_texts:
        location_bits = [str(value).strip() for value in location_texts if str(value).strip()]
        if location_bits:
            parts.append(f"locations={'|'.join(location_bits)}")

    size_values = _configured_size_values(profile)
    if size_values:
        size_bits: list[str] = []
        for value in size_values:
            if isinstance(value, dict):
                min_value = value.get("min", value.get("employee_min", ""))
                max_value = value.get("max", value.get("employee_max", ""))
                size_bits.append(f"{min_value}-{max_value}")
            else:
                cleaned = str(value).strip()
                if cleaned:
                    size_bits.append(cleaned)
        if size_bits:
            parts.append(f"sizes={'|'.join(size_bits)}")

    revenue_ranges = _collect_profile_values(profile, "revenue_ranges", "revenues")
    if revenue_ranges:
        revenue_bits = [
            f"{bucket.get('min', '')}-{bucket.get('max', '')}"
            for bucket in revenue_ranges
            if isinstance(bucket, dict)
        ]
        if revenue_bits:
            parts.append(f"revenues={'|'.join(revenue_bits)}")

    main_industries = _configured_main_industry_values(profile)
    if main_industries:
        parts.append("industries=" + "|".join(str(value) for value in main_industries))

    normalized = normalized or normalize_company_search_filters(profile)
    if normalized.unresolved_location_texts:
        parts.append("locations_configured_but_omitted=" + "|".join(normalized.unresolved_location_texts))
    if normalized.unresolved_size_values:
        parts.append("sizes_configured_but_omitted=" + "|".join(normalized.unresolved_size_values))
    if normalized.unresolved_main_industry_labels:
        parts.append(
            "industries_configured_but_omitted="
            + "|".join(normalized.unresolved_main_industry_labels)
        )

    return "none" if not parts else " ".join(parts)


def summarize_emitted_company_search_fields(include: dict[str, Any]) -> str:
    emitted_fields = [
        field
        for field in ("locations", "sizes", "revenues", "mainIndustriesIds", "searchText")
        if include.get(field)
    ]
    return "none" if not emitted_fields else ",".join(emitted_fields)


def plan_company_search_request(
    profile: dict,
    variant: dict,
    page: int,
    *,
    api_key: str | None = None,
    requests_module=None,
) -> CompanySearchRequestPlan:
    normalized = normalize_company_search_filters(profile, api_key=api_key, requests_module=requests_module)
    include = dict(normalized.include)
    search_mode = profile_search_mode(profile)
    filters_summary = summarize_applied_filters(profile, normalized=normalized)
    skip_reason = profile_search_skip_reason(profile, normalized=normalized)
    industry_resolution_succeeded = not bool(normalized.unresolved_main_industry_labels)

    if skip_reason:
        return CompanySearchRequestPlan(
            search_mode=search_mode,
            filters_summary=filters_summary,
            emitted_fields=(),
            include=include,
            payload=None,
            industry_resolution_succeeded=not bool(normalized.unresolved_main_industry_labels),
            skip_reason=skip_reason,
            size_resolution_summary="|".join(normalized.size_resolution_summary) if normalized.size_resolution_summary else "",
            location_resolution_summary="|".join(normalized.location_resolution_summary) if normalized.location_resolution_summary else "",
            industry_resolution_summary="|".join(normalized.industry_resolution_summary) if normalized.industry_resolution_summary else "",
        )

    search_text = str(variant.get("search_text") or "").strip()
    if search_text and search_mode != "filter_only_structured":
        include["searchText"] = search_text

    payload = {
        "pages": {
            "page": max(0, int(page)),
            "size": max(10, int(profile.get("max_search_results", 10) or 10)),
        },
        "filters": {
            "companies": {
                "include": include,
            }
        },
    }
    emitted_fields = tuple(
        field
        for field in ("locations", "sizes", "revenues", "mainIndustriesIds", "searchText")
        if include.get(field)
    )
    return CompanySearchRequestPlan(
        search_mode=search_mode,
        filters_summary=filters_summary,
        emitted_fields=emitted_fields,
        include=include,
        payload=payload,
        industry_resolution_succeeded=industry_resolution_succeeded,
        size_resolution_summary="|".join(normalized.size_resolution_summary) if normalized.size_resolution_summary else "",
        location_resolution_summary="|".join(normalized.location_resolution_summary) if normalized.location_resolution_summary else "",
        industry_resolution_summary="|".join(normalized.industry_resolution_summary) if normalized.industry_resolution_summary else "",
    )


class CompanySearchPlanningError(RuntimeError):
    def __init__(self, skip_reason: str, *, plan: CompanySearchRequestPlan):
        super().__init__(skip_reason)
        self.skip_reason = skip_reason
        self.plan = plan


def build_company_search_payload(
    profile: dict,
    variant: dict,
    page: int,
    *,
    api_key: str | None = None,
    requests_module=None,
) -> dict[str, Any]:
    plan = plan_company_search_request(
        profile,
        variant,
        page,
        api_key=api_key,
        requests_module=requests_module,
    )
    if plan.skip_reason:
        raise CompanySearchPlanningError(plan.skip_reason, plan=plan)
    if plan.payload is None:
        raise CompanySearchPlanningError("company_search_payload_unavailable", plan=plan)
    return plan.payload
