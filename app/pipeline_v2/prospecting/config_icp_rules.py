from __future__ import annotations


EXCLUDE_KEYWORDS = ("government", "non-profit", "charity", "public sector")

SEARCH_PROFILE_STOPWORDS = {
    "and",
    "the",
    "for",
    "with",
    "into",
    "from",
    "our",
    "your",
    "their",
    "this",
    "that",
}

GENERIC_THEME_TOKENS = {
    "data",
    "reporting",
    "analytics",
    "platform",
    "enterprise",
}

MULTINATIONAL_TEXT_HINTS = (
    "global",
    "worldwide",
    "multinational",
    "across europe",
    "across the world",
    "business units",
    "divisions",
    "brands",
    "international operations",
    "operates in",
    "countries",
)

ENTERPRISE_SECTOR_TERMS = (
    "banking",
    "bank",
    "insurance",
    "insurer",
    "financial services",
    "pension fund",
    "asset management",
    "investment management",
    "utilities",
    "utility",
    "telecommunications",
    "telecom",
    "energy provider",
    "pharmaceutical",
    "pharmaceuticals",
    "pharma",
    "life sciences",
)

MID_MARKET_TEXT_HINTS = (
    "regional",
    "niche",
    "specialized",
    "family-owned",
    "focused provider",
    "local",
    "independent",
)

DECISION_REJECTED_THEME_MATCH = "rejected_theme_match"
