from __future__ import annotations

from typing import Iterable

from app.domain.icp.industry_mapping import normalize_industry_bucket


_ICP_INDUSTRY_KEYWORDS = {
    "manufacturing": ["manufacturing"],
    "retail/e-commerce": ["retail", "e-commerce", "ecommerce"],
    "healthcare": ["healthcare", "health care", "hospital"],
    "financial_services": ["financial", "finance", "banking", "insurance", "fintech"],
}


def build_icp_industry_keywords(icp_industries: Iterable[str]) -> list[str]:
    """Expand configured ICP industry categories into searchable keywords."""
    keywords: list[str] = []
    for category in icp_industries:
        normalized_category = (category or "").strip().lower()
        if not normalized_category:
            continue

        mapped_keywords = _ICP_INDUSTRY_KEYWORDS.get(normalized_category)
        if mapped_keywords:
            keywords.extend(mapped_keywords)
            continue

        keywords.append(normalized_category.replace("_", " "))

    return list(dict.fromkeys(keywords))


def industry_matches_icp_keywords(industry: str | None, icp_industry_keywords: Iterable[str]) -> bool:
    """Return True when an industry string matches any configured ICP keyword."""
    resolution = normalize_industry_bucket(industry or "")
    if not resolution.bucket:
        return False

    bucket_text = resolution.bucket.replace("_", " ").replace("/", " ").strip().lower()
    normalized_industry = (industry or "").strip().lower()

    for keyword in icp_industry_keywords:
        normalized_keyword = (keyword or "").strip().lower()
        if not normalized_keyword:
            continue
        normalized_keyword_text = normalized_keyword.replace("_", " ").replace("/", " ").strip()
        if (
            normalized_keyword_text in bucket_text
            or bucket_text in normalized_keyword_text
            or normalized_keyword in normalized_industry
            or normalized_industry in normalized_keyword
        ):
            return True

    return False
