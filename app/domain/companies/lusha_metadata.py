"""
Helpers for persisting company metadata returned by Lusha contact payloads.
"""

import re
from datetime import datetime
from typing import Dict, Optional

from app.core.database import get_connection


def _clean_text(value) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _first_text(*values) -> str:
    for value in values:
        text = _clean_text(value)
        if text:
            return text
    return ""


def _normalize_website(raw_value) -> str:
    value = _clean_text(raw_value)
    if not value:
        return ""

    value = re.sub(r"^https?://", "", value, flags=re.IGNORECASE).strip().strip("/")
    if value.startswith("www."):
        value = value[4:]
    value = value.split("/", 1)[0].lower()

    if not value or "." not in value or " " in value:
        return ""

    return f"https://{value}"


def _normalize_employee_count(raw_value) -> Optional[int]:
    if raw_value in (None, "", 0, "0"):
        return None

    if isinstance(raw_value, (int, float)):
        value = int(raw_value)
        return value if value > 0 else None

    matches = re.findall(r"\d[\d,\.]*", str(raw_value))
    if not matches:
        return None

    try:
        value = int(matches[0].replace(",", "").replace(".", ""))
    except ValueError:
        return None
    return value if value > 0 else None


def _build_industry(search_candidate: Dict, company_data: Dict) -> str:
    industry_details = company_data.get("industryPrimaryGroupDetails") or {}
    main = _first_text(
        company_data.get("mainIndustry"),
        company_data.get("industry"),
        search_candidate.get("companyMainIndustry"),
        search_candidate.get("mainIndustry"),
        search_candidate.get("companyIndustry"),
        search_candidate.get("industry"),
        _first_industry_group_description(industry_details),
    )
    sub = _first_text(
        company_data.get("subIndustry"),
        search_candidate.get("companySubIndustry"),
        search_candidate.get("subIndustry"),
    )

    if main and sub and sub.lower() not in main.lower():
        return f"{main} / {sub}"
    return main or sub


def _first_industry_group_description(raw_value) -> str:
    if not isinstance(raw_value, dict):
        return ""
    for key in ("naics", "sics"):
        items = raw_value.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            description = _first_text(item.get("description"))
            if description:
                return description
    return ""


def _company_size_value(raw_value, *keys) -> str:
    if not isinstance(raw_value, dict):
        return ""
    return _first_text(*(raw_value.get(key) for key in keys))


def _build_tags_description(raw_value) -> str:
    if not raw_value:
        return ""

    items = raw_value if isinstance(raw_value, list) else [raw_value]
    tags = []
    seen = set()

    for item in items:
        if isinstance(item, dict):
            candidate = _first_text(
                item.get("name"),
                item.get("label"),
                item.get("technology"),
                item.get("value"),
            )
        else:
            candidate = _clean_text(item)

        if not candidate:
            continue
        lowered = candidate.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        tags.append(candidate)

    if not tags:
        return ""

    return "Relevant technologies: " + ", ".join(tags[:5])


def extract_company_metadata_from_lusha(search_candidate: Dict, enriched_contact: Dict) -> Dict:
    """Extract normalized company fields from Lusha search + enrich payloads."""
    search_candidate = search_candidate or {}
    data = (enriched_contact or {}).get("data") or {}
    company_data = data.get("company") or {}
    company_size = company_data.get("companySize") or {}

    description = _first_text(
        search_candidate.get("companyDescription"),
        company_data.get("description"),
        company_data.get("summary"),
        company_data.get("about"),
        search_candidate.get("description"),
        search_candidate.get("about"),
    )
    if not description:
        description = _build_tags_description(
            company_data.get("technologies")
            or company_data.get("tags")
            or search_candidate.get("tags")
        )

    return {
        "industry": _build_industry(search_candidate, company_data),
        "employee_count": _normalize_employee_count(
            company_data.get("employeesCount")
            or company_data.get("employeeCount")
            or company_data.get("employeesInLinkedIn")
            or company_data.get("employeesInLinkedin")
            or company_data.get("employeeCountInLinkedin")
            or _company_size_value(company_size, "employeesInLinkedIn", "employeesInLinkedin", "employeeCountInLinkedin")
            or company_data.get("employees")
            or _company_size_value(company_size, "min", "max")
            or search_candidate.get("companyEmployeesCount")
            or search_candidate.get("employeesCount")
            or search_candidate.get("employeeCount")
            or search_candidate.get("companySize")
            or search_candidate.get("size")
        ),
        "website": _normalize_website(
            company_data.get("website")
            or company_data.get("fqdn")
            or company_data.get("domain")
            or search_candidate.get("fqdn")
            or search_candidate.get("website")
            or search_candidate.get("companyWebsite")
        ),
        "description": description,
    }


def enrich_company_from_lusha(
    company_id: int,
    company_name: str,
    search_candidate: Dict,
    enriched_contact: Dict,
) -> Dict[str, object]:
    """
    Persist useful company metadata from Lusha when it is empty or clearly better.
    """
    extracted = extract_company_metadata_from_lusha(search_candidate, enriched_contact)

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT industry, employee_count, website, description FROM companies WHERE id = ?",
        (company_id,),
    )
    row = cursor.fetchone()
    if not row:
        conn.close()
        return {}

    current_industry, current_employee_count, current_website, current_description = row
    updates = {}
    changes = []

    industry = extracted["industry"]
    current_industry_text = _clean_text(current_industry)
    if industry and (
        not current_industry_text
        or (
            current_industry_text.lower() in industry.lower()
            and len(industry) > len(current_industry_text)
        )
    ):
        updates["industry"] = industry
        changes.append(f"industry={industry}")

    employee_count = extracted["employee_count"]
    if employee_count and (not current_employee_count or int(current_employee_count) <= 0):
        updates["employee_count"] = employee_count
        changes.append(f"employee_count={employee_count}")

    website = extracted["website"]
    current_website_text = _clean_text(current_website)
    current_website_normalized = _normalize_website(current_website_text)
    if website and (
        not current_website_normalized
        or (
            current_website_normalized == website
            and current_website_text
            and current_website_text != website
        )
    ):
        updates["website"] = website
        changes.append(f"website={website}")

    description = extracted["description"]
    current_description_text = _clean_text(current_description)
    if description and (
        not current_description_text
        or (
            current_description_text.lower().startswith("relevant technologies:")
            and not description.lower().startswith("relevant technologies:")
        )
        or len(description) >= len(current_description_text) + 20
    ):
        updates["description"] = description
        preview = description if len(description) <= 70 else f"{description[:67]}..."
        changes.append(f"description={preview}")

    if not updates:
        conn.close()
        return {}

    updates["updated_at"] = datetime.now().isoformat()
    assignments = ", ".join(f"{column} = ?" for column in updates.keys())
    cursor.execute(
        f"UPDATE companies SET {assignments} WHERE id = ?",
        (*updates.values(), company_id),
    )
    conn.commit()
    conn.close()

    label = company_name or f"company {company_id}"
    print(f"  ℹ️  Enriched company {label} with {', '.join(changes)}")
    return updates
