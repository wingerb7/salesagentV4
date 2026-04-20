#!/usr/bin/env python3
"""
Probe the documented Lusha company-filter endpoints and print resolved fragments.

The script fetches the sizes and industries catalogs from the live API contract,
resolves a location lookup via the POST endpoint, and prints the exact structured
payload fragments for the active NL company-search profiles.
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
    resolve_company_main_industry,
    resolve_company_size_range,
)
from config import LUSHA_API_KEY  # noqa: E402


def _active_nl_profiles() -> list[dict]:
    return [profile for profile in search_profiles_module.load_search_profiles(None) if str(profile.get("name", "")).startswith("nl_")]


def _active_nl_location_texts() -> list[str]:
    texts: list[str] = []
    for profile in _active_nl_profiles():
        for country_code in profile.get("countries") or ():
            country = ISO_TO_COUNTRY_NAME.get(str(country_code).upper())
            if country:
                texts.append(country)
    return sorted(set(texts))


def _print_json(label: str, value: object) -> None:
    print(f"{label}:")
    print(json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True))


def _configured_filters_summary(profile: dict) -> str:
    parts: list[str] = []
    filters = profile.get("search_filters") or {}
    locations = []
    for country_code in profile.get("countries") or ():
        country = ISO_TO_COUNTRY_NAME.get(str(country_code).upper())
        if country:
            locations.append(country)
    if locations:
        parts.append("locations=" + "|".join(locations))
    size_ranges = []
    for size_range in filters.get("company_size_ranges") or []:
        if isinstance(size_range, dict):
            size_ranges.append(f"{size_range.get('min', '')}-{size_range.get('max', '')}")
    if size_ranges:
        parts.append("sizes=" + "|".join(size_ranges))
    industries = [str(label).strip() for label in filters.get("industries") or [] if str(label).strip()]
    if industries:
        parts.append("industries=" + "|".join(industries))
    return "none" if not parts else " ".join(parts)


def _resolve_profile_fragment(
    profile: dict,
    *,
    api_key: str,
    sizes_catalog: Iterable[dict],
    industries_catalog: Iterable[dict],
) -> dict:
    location_texts = []
    for country_code in profile.get("countries") or ():
        country = ISO_TO_COUNTRY_NAME.get(str(country_code).upper())
        if country:
            location_texts.append(country)

    size_ranges = []
    for size_range in (profile.get("search_filters") or {}).get("company_size_ranges") or ():
        resolution = resolve_company_size_range(size_range, sizes_catalog=sizes_catalog)
        if resolution.resolved and resolution.emitted:
            size_ranges.append(resolution.emitted)

    industry_ids = []
    industry_resolutions = []
    for label in (profile.get("search_filters") or {}).get("industries") or ():
        resolution = resolve_company_main_industry(label, industries_catalog=industries_catalog)
        industry_resolutions.append(resolution)
        if resolution.resolved and resolution.main_industry_id is not None:
            industry_ids.append(resolution.main_industry_id)

    resolved_locations = []
    location_resolutions = []
    for location_text in location_texts:
        resolution = resolve_company_location_query(location_text, api_key=api_key)
        location_resolutions.append(
            {
                "input": resolution.input_text,
                "resolved": resolution.resolved,
                "matched": resolution.matched,
                "emitted": resolution.emitted,
                "reason": resolution.reason,
            }
        )
        if resolution.resolved and resolution.emitted:
            resolved_locations.append(resolution.emitted)

    fragment = {
        "locations": resolved_locations,
        "sizes": size_ranges,
        "mainIndustriesIds": industry_ids,
    }
    return {
        "profile": profile.get("name", ""),
        "search_mode": profile.get("search_mode", ""),
        "filters": _configured_filters_summary(profile),
        "location_resolutions": location_resolutions,
        "industry_resolutions": [
            {
                "configured": resolution.configured_label,
                "matched_main_industry": resolution.matched_main_industry,
                "main_industry_id": resolution.main_industry_id,
                "resolved": resolution.resolved,
                "reason": resolution.reason,
            }
            for resolution in industry_resolutions
        ],
        "emitted_fields": [field for field, value in fragment.items() if value],
        "fragment": fragment,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Probe Lusha company-filter endpoints.")
    parser.add_argument("--api-key", default=LUSHA_API_KEY or "", help="Lusha API key. Defaults to config.LUSHA_API_KEY.")
    parser.add_argument(
        "--profile-name",
        action="append",
        default=[],
        help="Limit output to one or more profile names. Defaults to the active NL profiles.",
    )
    parser.add_argument(
        "--location-text",
        action="append",
        default=[],
        help="Override location text(s) to resolve. May be repeated.",
    )
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if not args.api_key:
        raise SystemExit("No API key configured. Pass --api-key or set LUSHA_API_KEY.")

    sizes_catalog = fetch_company_sizes_catalog(api_key=args.api_key)
    industries_catalog = fetch_company_industries_catalog(api_key=args.api_key)

    location_texts = list(args.location_text or _active_nl_location_texts() or ["Netherlands"])
    resolved_locations = []
    for location_text in location_texts:
        resolution = resolve_company_location_query(location_text, api_key=args.api_key)
        resolved_locations.append(
            {
                "input": resolution.input_text,
                "resolved": resolution.resolved,
                "matched": resolution.matched,
                "emitted": resolution.emitted,
                "reason": resolution.reason,
            }
        )

    profiles = _active_nl_profiles()
    if args.profile_name:
        requested = set(args.profile_name)
        profiles = [profile for profile in profiles if profile.get("name") in requested]

    profile_fragments = [
        _resolve_profile_fragment(
            profile,
            api_key=args.api_key,
            sizes_catalog=sizes_catalog,
            industries_catalog=industries_catalog,
        )
        for profile in profiles
    ]

    _print_json("sizes_catalog", sizes_catalog)
    _print_json("resolved_locations", resolved_locations)
    _print_json("industries_catalog", industries_catalog)
    _print_json("profile_fragments", profile_fragments)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
