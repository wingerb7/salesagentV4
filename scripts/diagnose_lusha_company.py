#!/usr/bin/env python3
"""
Temporary diagnostic helper for Lusha company/contact requests.

Examples:
  python3 scripts/diagnose_lusha_company.py company-search --country NL --search-text "enterprise"
  python3 scripts/diagnose_lusha_company.py company-enrich --request-id req-123 --company-ids c-1 c-2
  python3 scripts/diagnose_lusha_company.py contact-search --company-domain example.com --job-title "Head Analytics"
  python3 scripts/diagnose_lusha_company.py contact-enrich --request-id req-123 --contact-ids c-1
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone

import requests

import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.integrations.lusha.contact_prospecting import (  # noqa: E402
    LUSHA_CONTACT_ENRICH_URL,
    LUSHA_CONTACT_SEARCH_URL,
    LushaContactProspectingClient,
)
from app.pipeline_v2.prospecting.client import (  # noqa: E402
    LUSHA_COMPANY_ENRICH_URL,
    LUSHA_COMPANY_SEARCH_URL,
    LushaCompanyClient,
    _build_search_payload,
)
from app.pipeline_v2.prospecting.config_lusha_mappings import ISO_TO_COUNTRY_NAME  # noqa: E402
from config import LUSHA_API_KEY  # noqa: E402


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _print_payload_result(*, endpoint: str, payload: dict, response: requests.Response):
    print(f"timestamp_utc: {_utc_timestamp()}")
    print(f"endpoint: {endpoint}")
    print("payload:")
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    print(f"response_status: {response.status_code}")
    print("response_body:")
    body = response.text or ""
    print(body)
    try:
        response_json = response.json()
    except Exception:
        response_json = None
    if isinstance(response_json, dict):
        request_id = response_json.get("requestId") or response_json.get("request_id")
        if request_id:
            print(f"request_id: {request_id}")
        shape_keys = sorted(response_json.keys())
        print(f"response_json_top_level_keys: {shape_keys}")


def _post(endpoint: str, payload: dict, headers: dict, timeout: int) -> requests.Response:
    return requests.post(endpoint, json=payload, headers=headers, timeout=timeout)


def run_company_search(args: argparse.Namespace) -> int:
    client = LushaCompanyClient(args.api_key)
    if args.profile_name and args.variant_label:
        from app.pipeline_v2.prospecting.search_profiles import load_search_profiles  # noqa: E402

        profile = next(
            (profile for profile in load_search_profiles() if profile.get("name") == args.profile_name),
            None,
        )
        if profile is None:
            raise SystemExit(f"Unknown profile: {args.profile_name}")

        variant = next(
            (
                variant
                for variant in profile.get("query_variants", [])
                if variant.get("label") == args.variant_label
            ),
            None,
        )
        if variant is None:
            raise SystemExit(f"Unknown variant for profile {args.profile_name}: {args.variant_label}")

        payload = _build_search_payload(profile, variant, args.page, api_key=args.api_key)
    else:
        include: dict[str, object] = {}
        if args.country:
            country = args.country.upper()
            country_name = ISO_TO_COUNTRY_NAME.get(country)
            if country_name:
                include["locations"] = [{"country": country_name}]
        if args.search_text:
            include["searchText"] = args.search_text.strip()
        payload = {
            "pages": {"page": max(0, args.page), "size": max(10, args.page_size)},
            "filters": {"companies": {"include": include}},
        }

    response = _post(
        LUSHA_COMPANY_SEARCH_URL,
        payload,
        client.headers(),
        timeout=20,
    )
    _print_payload_result(endpoint=LUSHA_COMPANY_SEARCH_URL, payload=payload, response=response)
    return 0


def run_company_enrich(args: argparse.Namespace) -> int:
    client = LushaCompanyClient(args.api_key)
    payload = {
        "requestId": args.request_id,
        "companiesIds": [company_id for company_id in args.company_ids if company_id.strip()][:100],
    }
    response = _post(
        LUSHA_COMPANY_ENRICH_URL,
        payload,
        client.headers(),
        timeout=20,
    )
    _print_payload_result(endpoint=LUSHA_COMPANY_ENRICH_URL, payload=payload, response=response)
    return 0


def run_contact_search(args: argparse.Namespace) -> int:
    client = LushaContactProspectingClient(args.api_key)
    payload = {
        "pages": {"page": 0, "size": 10},
        "filters": {
            "contacts": {"include": {"jobTitles": [args.job_title]}},
            "companies": {"include": {"domains": [args.company_domain]}},
        },
    }
    response = _post(
        LUSHA_CONTACT_SEARCH_URL,
        payload,
        client.build_headers(args.api_key),
        timeout=15,
    )
    _print_payload_result(endpoint=LUSHA_CONTACT_SEARCH_URL, payload=payload, response=response)
    return 0


def run_contact_enrich(args: argparse.Namespace) -> int:
    client = LushaContactProspectingClient(args.api_key)
    payload = {"requestId": args.request_id, "contactIds": args.contact_ids[:100]}
    response = _post(
        LUSHA_CONTACT_ENRICH_URL,
        payload,
        client.build_headers(args.api_key),
        timeout=20,
    )
    _print_payload_result(endpoint=LUSHA_CONTACT_ENRICH_URL, payload=payload, response=response)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Temporary Lusha diagnostic helper.")
    parser.add_argument("--api-key", default=LUSHA_API_KEY or "", help="Lusha API key. Defaults to config.LUSHA_API_KEY.")

    subparsers = parser.add_subparsers(dest="mode", required=True)

    company_search = subparsers.add_parser("company-search", help="Run a single company search request.")
    company_search.add_argument("--country", default="NL", help="ISO country code for the minimal payload.")
    company_search.add_argument("--search-text", default="enterprise", help="Search text for the minimal payload.")
    company_search.add_argument("--page", type=int, default=0)
    company_search.add_argument("--page-size", type=int, default=10)
    company_search.add_argument("--profile-name", default="", help="Optional production profile name.")
    company_search.add_argument("--variant-label", default="", help="Optional production variant label.")
    company_search.set_defaults(func=run_company_search)

    company_enrich = subparsers.add_parser("company-enrich", help="Run a single company enrich request.")
    company_enrich.add_argument("--request-id", required=True)
    company_enrich.add_argument("--company-ids", nargs="+", required=True)
    company_enrich.set_defaults(func=run_company_enrich)

    contact_search = subparsers.add_parser("contact-search", help="Run a single contact search request.")
    contact_search.add_argument("--company-domain", required=True)
    contact_search.add_argument("--job-title", required=True)
    contact_search.set_defaults(func=run_contact_search)

    contact_enrich = subparsers.add_parser("contact-enrich", help="Run a single contact enrich request.")
    contact_enrich.add_argument("--request-id", required=True)
    contact_enrich.add_argument("--contact-ids", nargs="+", required=True)
    contact_enrich.set_defaults(func=run_contact_enrich)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if not args.api_key:
        raise SystemExit("No API key configured. Pass --api-key or set LUSHA_API_KEY.")
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
