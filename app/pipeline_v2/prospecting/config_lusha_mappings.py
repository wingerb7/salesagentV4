from __future__ import annotations

from config import ICP_ALLOWED_COUNTRIES, ICP_ALLOWED_INDUSTRIES, ICP_SEGMENTS

COUNTRY_NAME_TO_ISO = {
    "netherlands": "NL",
    "germany": "DE",
    "austria": "AT",
    "switzerland": "CH",
    "norway": "NO",
    "denmark": "DK",
    "sweden": "SE",
}

ICP_TO_DISPLAY_LABELS = {
    "manufacturing": ["Manufacturing"],
    "retail/e-commerce": ["Retail", "E-commerce"],
    "healthcare": ["Healthcare", "Health Care", "Hospital & Health Care"],
    "financial_services": ["Financial Services", "Finance", "Insurance", "Banking"],
    "insurance": ["Insurance"],
    "logistics": ["Logistics"],
    "transportation": ["Transportation"],
    "consumer_goods": ["Consumer Goods"],
    "wholesale": ["Wholesale"],
    "energy": ["Energy"],
    "utilities": ["Utilities"],
    "technology": ["Technology", "Tech"],
    "software": ["Software"],
    "telecommunications": ["Telecommunications", "Telecom"],
    "media": ["Media"],
    "pharmaceuticals": ["Pharmaceuticals", "Pharma"],
    "life_sciences": ["Life Sciences"],
}

ICP_TO_LUSHA_INDUSTRIES = {
    "manufacturing": ["Manufacturing"],
    "retail/e-commerce": ["Retail", "E-Commerce"],
    "healthcare": ["Health Care", "Hospital & Health Care"],
    "financial_services": ["Financial Services", "Banking", "Insurance"],
    "insurance": ["Insurance"],
    "logistics": ["Logistics", "Transportation & Logistics"],
    "transportation": ["Transportation", "Transportation & Logistics"],
    "consumer_goods": ["Consumer Goods"],
    "wholesale": ["Wholesale"],
    "energy": ["Energy"],
    "utilities": ["Utilities"],
    "technology": ["Technology"],
    "software": ["Software"],
    "telecommunications": ["Telecommunications", "Telecom"],
    "media": ["Media"],
    "pharmaceuticals": ["Pharmaceuticals", "Pharma"],
    "life_sciences": ["Life Sciences"],
}

TARGET_INDUSTRY_LABELS: list[str] = []
for _category in ICP_ALLOWED_INDUSTRIES:
    TARGET_INDUSTRY_LABELS.extend(
        ICP_TO_DISPLAY_LABELS.get(_category, [_category.replace("_", " ").title()])
    )

ISO_TO_COUNTRY_NAME = {
    "NL": "Netherlands",
    "DE": "Germany",
    "AT": "Austria",
    "CH": "Switzerland",
    "NO": "Norway",
    "DK": "Denmark",
    "SE": "Sweden",
}

LUSHA_COUNTRIES = [
    {"country": ISO_TO_COUNTRY_NAME[iso]}
    for iso in ICP_ALLOWED_COUNTRIES
    if iso in ISO_TO_COUNTRY_NAME
]

LUSHA_INDUSTRIES: list[str] = []
for _category in ICP_ALLOWED_INDUSTRIES:
    LUSHA_INDUSTRIES.extend(
        ICP_TO_LUSHA_INDUSTRIES.get(_category, [_category.replace("_", " ").title()])
    )

LUSHA_COMPANY_SIZES = [
    {"min": segment["employee_min"], "max": segment["employee_max"] or 99999}
    for segment in ICP_SEGMENTS.values()
]

