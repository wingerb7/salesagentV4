from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class IndustryResolution:
    raw_industry: str
    normalized_industry: str
    bucket: str
    reason: str


_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "financial_services",
        (
            "financial transactions processing",
            "reserve and clearinghouse",
            "financial services",
            "banking",
            "bank",
            "finance",
            "fintech",
            "insurance",
            "payments",
            "payment processing",
        ),
    ),
    (
        "energy",
        (
            "other electric power generation",
            "electric power generation",
            "power generation",
            "energy provider",
            "renewable energy",
            "energy",
        ),
    ),
    (
        "utilities",
        (
            "electric utilities",
            "transmission",
            "distribution",
            "utility",
            "utilities",
            "power utility",
        ),
    ),
    (
        "software",
        (
            "software publishers",
            "software publisher",
            "software",
            "application software",
            "packaged software",
        ),
    ),
    (
        "technology",
        (
            "custom computer programming services",
            "computing infrastructure providers",
            "data processing",
            "web hosting",
            "related services",
            "information technology",
            "it services",
            "technology",
            "technology consulting",
            "cloud services",
            "cloud computing",
            "software development",
        ),
    ),
    (
        "retail/e-commerce",
        (
            "catalog and mail-order houses",
            "catalog and mail order houses",
            "mail-order",
            "mail order",
            "department stores",
            "retail",
            "e-commerce",
            "ecommerce",
            "online retail",
            "catalog",
        ),
    ),
    (
        "logistics",
        (
            "logistics",
            "freight",
            "supply chain",
        ),
    ),
    (
        "transportation",
        (
            "transportation",
            "trucking",
            "railroad",
            "shipping",
        ),
    ),
    (
        "healthcare",
        (
            "health care",
            "healthcare",
            "hospital",
            "medical",
        ),
    ),
    (
        "pharmaceuticals",
        (
            "pharmaceutical",
            "pharma",
        ),
    ),
    (
        "life_sciences",
        (
            "life sciences",
            "biotech",
            "biotechnology",
        ),
    ),
    (
        "media",
        (
            "media",
            "publishing",
        ),
    ),
)


def _normalize_text(value: str) -> str:
    text = (value or "").strip().lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def normalize_industry_bucket(raw_industry: str) -> IndustryResolution:
    normalized = _normalize_text(raw_industry)
    if not normalized:
        return IndustryResolution(raw_industry="", normalized_industry="", bucket="", reason="missing_industry")

    for bucket, keywords in _RULES:
        for keyword in keywords:
            if keyword in normalized:
                return IndustryResolution(
                    raw_industry=raw_industry,
                    normalized_industry=normalized,
                    bucket=bucket,
                    reason=f"mapped:{bucket}",
                )

    bucket = normalized.replace(" ", "_")
    return IndustryResolution(
        raw_industry=raw_industry,
        normalized_industry=normalized,
        bucket=bucket,
        reason="passthrough",
    )
