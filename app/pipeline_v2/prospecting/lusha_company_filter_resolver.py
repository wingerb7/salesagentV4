from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Iterable

import requests

from app.pipeline_v2.prospecting.config_lusha_mappings import ISO_TO_COUNTRY_NAME

LUSHA_COMPANY_FILTER_SIZES_URL = "https://api.lusha.com/prospecting/filters/companies/sizes"
LUSHA_COMPANY_FILTER_LOCATIONS_URL = "https://api.lusha.com/prospecting/filters/companies/locations"
LUSHA_COMPANY_FILTER_INDUSTRIES_URL = "https://api.lusha.com/prospecting/filters/companies/industries_labels"

_DEFAULT_SIZES_CATALOG_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "../../../data/lusha_company_sizes_catalog.json")
)
_DEFAULT_INDUSTRIES_CATALOG_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "../../../data/lusha_company_industries_catalog.json")
)
_DEFAULT_LOCATION_CACHE_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "../../../data/lusha_company_locations_cache.json")
)


@dataclass(frozen=True, slots=True)
class SizeRangeResolution:
    configured: dict[str, int] = field(default_factory=dict)
    matched: dict[str, int] | None = None
    emitted: dict[str, int] | None = None
    resolved: bool = False
    reason: str = ""


@dataclass(frozen=True, slots=True)
class LocationResolution:
    input_text: str = ""
    candidates: tuple[dict[str, Any], ...] = ()
    matched: dict[str, Any] | None = None
    emitted: dict[str, Any] | None = None
    resolved: bool = False
    reason: str = ""


@dataclass(frozen=True, slots=True)
class IndustryResolution:
    configured_label: str = ""
    matched_main_industry: str = ""
    main_industry_id: int | None = None
    resolved: bool = False
    reason: str = ""


def _json_file(path: str) -> Any:
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:
        return None


def _write_json_file(path: str, data: Any) -> None:
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)


def _headers(api_key: str | None) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["api_key"] = api_key
    return headers


def _normalize_country_name(value: str) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        return ""
    upper = cleaned.upper()
    if upper in ISO_TO_COUNTRY_NAME:
        return ISO_TO_COUNTRY_NAME[upper]
    return cleaned


def _normalize_size_entry(entry: Any) -> dict[str, int] | None:
    if not isinstance(entry, dict):
        return None
    try:
        min_value = int(entry["min"])
        max_value = int(entry["max"])
    except (KeyError, TypeError, ValueError):
        return None
    return {"min": min_value, "max": max_value}


def _normalize_industry_entry(entry: Any) -> dict[str, Any] | None:
    if not isinstance(entry, dict):
        return None
    main_industry = str(entry.get("main_industry") or entry.get("label") or "").strip()
    raw_id = entry.get("main_industry_id") or entry.get("id")
    try:
        main_industry_id = int(raw_id)
    except (TypeError, ValueError):
        return None
    return {
        "main_industry": main_industry,
        "main_industry_id": main_industry_id,
    }


def _lookup_catalog_entries(catalog: Iterable[dict[str, Any]], *labels: str) -> dict[str, dict[str, Any]]:
    lookup: dict[str, dict[str, Any]] = {}
    for entry in catalog:
        if not isinstance(entry, dict):
            continue
        main_industry = str(entry.get("main_industry") or entry.get("label") or "").strip()
        if not main_industry:
            continue
        normalized = main_industry.lower()
        if normalized not in lookup:
            lookup[normalized] = entry
        for label in labels:
            alt = str(entry.get(label) or "").strip().lower()
            if alt and alt not in lookup:
                lookup[alt] = entry
    return lookup


@lru_cache(maxsize=1)
def load_company_sizes_catalog(path: str | None = None) -> tuple[dict[str, int], ...]:
    catalog_path = os.path.abspath(path or _DEFAULT_SIZES_CATALOG_PATH)
    data = _json_file(catalog_path)
    if not isinstance(data, list):
        return ()
    entries = []
    for entry in data:
        normalized = _normalize_size_entry(entry)
        if normalized is not None:
            entries.append(normalized)
    return tuple(entries)


@lru_cache(maxsize=1)
def load_company_industries_catalog(path: str | None = None) -> tuple[dict[str, Any], ...]:
    catalog_path = os.path.abspath(path or _DEFAULT_INDUSTRIES_CATALOG_PATH)
    data = _json_file(catalog_path)
    if not isinstance(data, list):
        return ()
    entries = []
    for entry in data:
        normalized = _normalize_industry_entry(entry)
        if normalized is not None:
            entries.append(normalized)
    return tuple(entries)


def load_company_filter_catalog(path: str | None = None) -> dict[str, Any]:
    industries = list(load_company_industries_catalog(path))
    if not industries:
        return {}
    return {"main_industries": industries}


def load_company_location_cache(path: str | None = None) -> dict[str, list[dict[str, Any]]]:
    cache_path = os.path.abspath(path or _DEFAULT_LOCATION_CACHE_PATH)
    data = _json_file(cache_path)
    if not isinstance(data, dict):
        return {}
    normalized: dict[str, list[dict[str, Any]]] = {}
    for key, value in data.items():
        if not isinstance(value, list):
            continue
        entries = [item for item in value if isinstance(item, dict)]
        if entries:
            normalized[str(key).strip().lower()] = entries
    return normalized


def save_company_location_cache(cache: dict[str, list[dict[str, Any]]], path: str | None = None) -> None:
    cache_path = os.path.abspath(path or _DEFAULT_LOCATION_CACHE_PATH)
    _write_json_file(cache_path, cache)


def fetch_company_sizes_catalog(*, api_key: str | None = None, requests_module=requests, timeout: int = 20) -> tuple[dict[str, int], ...]:
    response = requests_module.get(
        LUSHA_COMPANY_FILTER_SIZES_URL,
        headers=_headers(api_key),
        timeout=timeout,
    )
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, list):
        return ()
    return tuple(filter(None, (_normalize_size_entry(entry) for entry in data)))


def fetch_company_industries_catalog(*, api_key: str | None = None, requests_module=requests, timeout: int = 20) -> tuple[dict[str, Any], ...]:
    response = requests_module.get(
        LUSHA_COMPANY_FILTER_INDUSTRIES_URL,
        headers=_headers(api_key),
        timeout=timeout,
    )
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, list):
        return ()
    return tuple(filter(None, (_normalize_industry_entry(entry) for entry in data)))


def save_company_sizes_catalog(entries: Iterable[dict[str, int]], path: str | None = None) -> None:
    catalog_path = os.path.abspath(path or _DEFAULT_SIZES_CATALOG_PATH)
    _write_json_file(catalog_path, [dict(entry) for entry in entries if isinstance(entry, dict)])


def save_company_industries_catalog(entries: Iterable[dict[str, Any]], path: str | None = None) -> None:
    catalog_path = os.path.abspath(path or _DEFAULT_INDUSTRIES_CATALOG_PATH)
    _write_json_file(catalog_path, [dict(entry) for entry in entries if isinstance(entry, dict)])


def _normalize_size_range(value: Any) -> dict[str, int] | None:
    if isinstance(value, dict):
        try:
            return {"min": int(value["min"]), "max": int(value["max"])}
        except (KeyError, TypeError, ValueError):
            return None
    if isinstance(value, (list, tuple)) and len(value) == 2:
        try:
            return {"min": int(value[0]), "max": int(value[1])}
        except (TypeError, ValueError):
            return None
    if isinstance(value, str) and "-" in value:
        left, right = value.split("-", 1)
        try:
            return {"min": int(left.strip()), "max": int(right.strip())}
        except (TypeError, ValueError):
            return None
    return None


def resolve_company_size_range(value: Any, *, sizes_catalog: Iterable[dict[str, int]] | None = None) -> SizeRangeResolution:
    configured = _normalize_size_range(value)
    if configured is None:
        return SizeRangeResolution(reason="invalid_size_range_configuration")

    catalog = list(sizes_catalog if sizes_catalog is not None else load_company_sizes_catalog())
    for entry in catalog:
        if int(entry.get("min", -1)) == configured["min"] and int(entry.get("max", -1)) == configured["max"]:
            return SizeRangeResolution(
                configured=configured,
                matched=dict(entry),
                emitted=dict(entry),
                resolved=True,
            )

    return SizeRangeResolution(configured=configured, reason="size_range_not_in_catalog")


def resolve_company_size_ranges(
    values: Iterable[Any],
    *,
    sizes_catalog: Iterable[dict[str, int]] | None = None,
) -> list[SizeRangeResolution]:
    resolved: list[SizeRangeResolution] = []
    for value in values:
        resolution = resolve_company_size_range(value, sizes_catalog=sizes_catalog)
        if resolution.configured:
            resolved.append(resolution)
    return resolved


def _normalize_location_text(value: Any) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        return ""
    return _normalize_country_name(cleaned)


def _select_location_candidate(input_text: str, candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not candidates:
        return None
    normalized_input = _normalize_location_text(input_text).lower()
    if normalized_input:
        for candidate in candidates:
            country = str(candidate.get("country") or "").strip().lower()
            if country and country == normalized_input:
                return candidate
    return candidates[0]


def resolve_company_location_query(
    value: Any,
    *,
    api_key: str | None = None,
    requests_module=requests,
    timeout: int = 20,
    cache_path: str | None = None,
) -> LocationResolution:
    input_text = _normalize_location_text(value)
    if not input_text:
        return LocationResolution(reason="invalid_location_configuration")

    cache = load_company_location_cache(cache_path)
    cache_key = input_text.lower()
    cached = cache.get(cache_key) or []
    if cached:
        matched = _select_location_candidate(input_text, cached)
        if matched:
            return LocationResolution(
                input_text=input_text,
                candidates=tuple(cached),
                matched=dict(matched),
                emitted=dict(matched),
                resolved=True,
            )

    try:
        response = requests_module.post(
            LUSHA_COMPANY_FILTER_LOCATIONS_URL,
            json={"text": input_text},
            headers=_headers(api_key),
            timeout=timeout,
        )
        response.raise_for_status()
        data = response.json()
    except Exception:
        return LocationResolution(input_text=input_text, reason="location_resolution_failed")

    candidates = [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []
    matched = _select_location_candidate(input_text, candidates)
    if matched is None:
        return LocationResolution(input_text=input_text, candidates=tuple(candidates), reason="location_not_in_catalog")

    if cache_path is not None:
        cache[cache_key] = [dict(item) for item in candidates]
        save_company_location_cache(cache, cache_path)

    return LocationResolution(
        input_text=input_text,
        candidates=tuple(candidates),
        matched=dict(matched),
        emitted=dict(matched),
        resolved=True,
    )


def resolve_company_location_queries(
    values: Iterable[Any],
    *,
    api_key: str | None = None,
    requests_module=requests,
    timeout: int = 20,
    cache_path: str | None = None,
) -> list[LocationResolution]:
    resolved: list[LocationResolution] = []
    for value in values:
        resolution = resolve_company_location_query(
            value,
            api_key=api_key,
            requests_module=requests_module,
            timeout=timeout,
            cache_path=cache_path,
        )
        if resolution.input_text:
            resolved.append(resolution)
    return resolved


def resolve_company_main_industry(
    value: Any,
    *,
    industries_catalog: Iterable[dict[str, Any]] | None = None,
) -> IndustryResolution:
    if value is None:
        return IndustryResolution(reason="invalid_industry_configuration")

    catalog = list(industries_catalog if industries_catalog is not None else load_company_industries_catalog())
    lookup = _lookup_catalog_entries(catalog)

    configured_label = str(value).strip()
    if not configured_label:
        return IndustryResolution(reason="invalid_industry_configuration")

    try:
        configured_id = int(configured_label)
    except ValueError:
        configured_id = None

    if configured_id is not None:
        for entry in catalog:
            if int(entry.get("main_industry_id", -1)) == configured_id:
                return IndustryResolution(
                    configured_label=configured_label,
                    matched_main_industry=str(entry.get("main_industry") or ""),
                    main_industry_id=configured_id,
                    resolved=True,
                )
        return IndustryResolution(configured_label=configured_label, reason="industry_id_not_in_catalog")

    matched = lookup.get(configured_label.lower())
    if matched is None:
        return IndustryResolution(configured_label=configured_label, reason="industry_label_not_in_catalog")

    main_industry = str(matched.get("main_industry") or "").strip()
    main_industry_id = int(matched.get("main_industry_id"))
    return IndustryResolution(
        configured_label=configured_label,
        matched_main_industry=main_industry,
        main_industry_id=main_industry_id,
        resolved=True,
    )


def resolve_company_main_industries(
    values: Iterable[Any],
    *,
    industries_catalog: Iterable[dict[str, Any]] | None = None,
) -> list[IndustryResolution]:
    resolved: list[IndustryResolution] = []
    for value in values:
        resolution = resolve_company_main_industry(value, industries_catalog=industries_catalog)
        if resolution.configured_label:
            resolved.append(resolution)
    return resolved
