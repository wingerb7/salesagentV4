#!/usr/bin/env python3
"""
Build local Lusha company-filter caches from the live API contract.

This script fetches the documented sizes and industries catalogs and can warm
the deliberate location cache for known company-search inputs.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Iterable

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.pipeline_v2.prospecting import search_profiles as search_profiles_module  # noqa: E402
from app.pipeline_v2.prospecting.config_lusha_mappings import ISO_TO_COUNTRY_NAME  # noqa: E402
from app.pipeline_v2.prospecting.lusha_company_filter_resolver import (  # noqa: E402
    fetch_company_industries_catalog,
    fetch_company_sizes_catalog,
    resolve_company_location_query,
    save_company_industries_catalog,
    save_company_location_cache,
    save_company_sizes_catalog,
)
from config import LUSHA_API_KEY  # noqa: E402


def _active_nl_location_texts() -> list[str]:
    texts: list[str] = []
    for profile in search_profiles_module.load_search_profiles(None):
        if str(profile.get("name", "")).startswith("nl_"):
            for country_code in profile.get("countries") or ():
                country = ISO_TO_COUNTRY_NAME.get(str(country_code).upper())
                if country:
                    texts.append(country)
    return sorted(set(texts))


def _active_nl_industry_labels() -> list[str]:
    labels: list[str] = []
    for profile in search_profiles_module.load_search_profiles(None):
        if str(profile.get("name", "")).startswith("nl_"):
            for label in (profile.get("search_filters") or {}).get("industries") or ():
                cleaned = str(label or "").strip()
                if cleaned:
                    labels.append(cleaned)
    return sorted(set(labels))


def _active_nl_size_ranges() -> list[str]:
    ranges: list[str] = []
    for profile in search_profiles_module.load_search_profiles(None):
        if str(profile.get("name", "")).startswith("nl_"):
            for raw_range in (profile.get("search_filters") or {}).get("company_size_ranges") or ():
                if isinstance(raw_range, dict):
                    ranges.append(f"{raw_range.get('min', '')}-{raw_range.get('max', '')}")
    return sorted(set(ranges))


def _print_json(label: str, value: object) -> None:
    print(f"{label}:")
    print(json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Build Lusha company-filter catalogs and caches.")
    parser.add_argument("--api-key", default=LUSHA_API_KEY or "", help="Lusha API key. Defaults to config.LUSHA_API_KEY.")
    parser.add_argument(
        "--location-text",
        action="append",
        default=[],
        help="Location text to resolve and cache. May be repeated. Defaults to active NL country names.",
    )
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if not args.api_key:
        raise SystemExit("No API key configured. Pass --api-key or set LUSHA_API_KEY.")

    sizes = fetch_company_sizes_catalog(api_key=args.api_key)
    industries = fetch_company_industries_catalog(api_key=args.api_key)
    save_company_sizes_catalog(sizes)
    save_company_industries_catalog(industries)

    location_texts = list(args.location_text or _active_nl_location_texts() or ["Netherlands"])
    location_cache: dict[str, list[dict[str, object]]] = {}
    resolved_locations = []
    for location_text in location_texts:
        resolution = resolve_company_location_query(location_text, api_key=args.api_key)
        if resolution.input_text and resolution.candidates:
            location_cache[resolution.input_text.lower()] = [dict(item) for item in resolution.candidates]
        if resolution.resolved and resolution.emitted:
            resolved_locations.append({"input": resolution.input_text, "emitted": resolution.emitted})
        else:
            resolved_locations.append({"input": resolution.input_text, "skip_reason": resolution.reason or "location_resolution_failed"})
    if location_cache:
        save_company_location_cache(location_cache)

    _print_json("sizes_catalog", sizes)
    _print_json("industries_catalog", industries)
    _print_json("resolved_locations", resolved_locations)
    _print_json("active_nl_size_ranges", _active_nl_size_ranges())
    _print_json("active_nl_industry_labels", _active_nl_industry_labels())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
