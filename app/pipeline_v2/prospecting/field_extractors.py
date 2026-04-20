from __future__ import annotations

import re
from typing import Optional

from app.pipeline_v2.prospecting.config_lusha_mappings import COUNTRY_NAME_TO_ISO
from app.domain.companies.domain_resolution import resolve_company_domain


def first_nonempty(*values) -> str:
    for value in values:
        if value is None:
            continue
        if isinstance(value, dict):
            value = (
                value.get("countryIso")
                or value.get("country")
                or value.get("name")
                or value.get("value")
            )
        text = str(value).strip()
        if text:
            return text
    return ""


def normalize_company_name(value: str) -> str:
    lowered = (value or "").strip().lower()
    lowered = re.sub(r"[^a-z0-9]+", " ", lowered)
    return re.sub(r"\s+", " ", lowered).strip()


def normalize_company_domain(value: str, company_name: str = "") -> str:
    return resolve_company_domain(value, company_name=company_name).lookup_domain


def normalize_country_iso(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""

    upper = text.upper()
    if len(upper) == 2:
        return upper

    return COUNTRY_NAME_TO_ISO.get(text.lower(), "")


def parse_employee_count(value) -> Optional[int]:
    text = str(value or "").strip()
    if not text:
        return None

    if isinstance(value, (int, float)):
        parsed = int(value)
        return parsed if parsed > 0 else None

    range_match = re.match(r"^\s*(\d[\d,\.]*)\s*[-–]\s*(\d[\d,\.]*)\s*$", text)
    if range_match:
        return int(range_match.group(1).replace(",", "").replace(".", ""))

    plus_match = re.match(r"^\s*(\d[\d,\.]*)\s*\+\s*$", text)
    if plus_match:
        return int(plus_match.group(1).replace(",", "").replace(".", ""))

    numeric_match = re.search(r"\d[\d,\.]*", text)
    if not numeric_match:
        return None

    return int(numeric_match.group(0).replace(",", "").replace(".", ""))


def extract_company_candidate_id(*values) -> str:
    return first_nonempty(*values)


def extract_industry_group_description(raw_value) -> str:
    if not isinstance(raw_value, dict):
        return ""
    for key in ("naics", "sics"):
        items = raw_value.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            description = str(item.get("description") or "").strip()
            if description:
                return description
    return ""


def extract_company_size_value(raw_value, *keys) -> str:
    if not isinstance(raw_value, dict):
        return ""
    for key in keys:
        value = raw_value.get(key)
        if value in (None, ""):
            continue
        return str(value).strip()
    return ""
