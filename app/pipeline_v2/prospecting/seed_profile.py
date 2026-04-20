"""
Seed/example company parsing and lookalike-profile helpers for prospecting_v2.

The sample CSV is treated as an example set for ranking, not as the source of
truth for hard ICP constraints such as country or industry.
"""
from __future__ import annotations

import csv
import os
import re
from collections import Counter
from typing import Dict, Iterable, Optional

from config import (
    SEED_PROFILE_MAX_KEYWORDS,
    SEED_PROFILE_MIN_KEYWORD_FREQUENCY,
    SEED_PROFILE_STOPWORDS,
)
from app.pipeline_v2.prospecting.field_extractors import normalize_country_iso, parse_employee_count

_ROW_ALIASES = {
    "name": ("name", "Company Name", "\ufeffCompany Name"),
    "domain": ("domain", "Company Domain"),
    "description": ("description", "Company Description"),
    "industry": ("industry", "Company Main Industry"),
    "country": ("country", "Company Country ISO", "Company Country"),
    "employee_count": ("employees", "employee_count", "Company Number of Employees"),
}

_COUNTRY_NAME_TO_ISO = {
    "netherlands": "NL",
    "germany": "DE",
    "austria": "AT",
    "switzerland": "CH",
    "norway": "NO",
    "denmark": "DK",
    "sweden": "SE",
}

_DEFAULT_STOPWORDS = {
    # Dutch
    "de", "het", "een", "en", "van", "voor", "met", "over", "zijn", "onze", "wij",
    "in", "op", "bij", "door", "naar", "ook", "als", "dan", "tot", "uit", "die",
    "dit", "deze", "hun", "haar", "ons", "nederland", "nederlandse", "dat",
    "aan", "maar", "niet", "elke", "dag", "gaat", "ruim", "altijd",
    "klanten", "medewerkers", "werken", "te", "je", "om", "waar", "wat",
    "kunnen", "heeft", "hebben", "samen", "daarnaast", "onder", "organisatie",
    "mensen", "beste", "meer", "jaar", "bieden", "maken", "doen", "uitgegroeid",
    "mogelijk", "klant", "partner", "duurzame",
    "want", "via", "staan", "veel", "eigen", "zowel", "worden", "alleen",
    "alle", "informatie", "binnen", "nieuwe", "jij", "staat", "maakt", "rond",
    "ieder", "iedere", "steeds", "blijven", "juist", "onlangs", "eerst",
    # English
    "the", "and", "for", "with", "our", "are", "is", "of", "to", "in", "on", "by",
    "from", "into", "that", "this", "these", "their", "your", "its", "within",
    "across", "about", "through", "around", "over", "more", "most", "than",
    "one", "have", "has", "can", "you", "we", "them", "they", "best",
    "all", "new", "part", "years", "work", "together", "other", "also", "countries",
    "well", "future", "only", "inside", "every", "many", "own", "both",
    "across", "being", "become", "becomes", "becoming", "still", "often",
    # Generic business fluff
    "company", "companies", "organization", "business", "services",
    "solutions", "provider", "leading", "global", "helping",
    "founded", "team", "based", "including", "group", "international",
    "clients", "customer", "customers", "experience", "support", "quality",
    "reliable", "modern", "development", "management", "products", "product",
    "systems", "operations", "people", "portfolio", "technology", "worldwide",
    "industry", "network", "dedicated", "delivering", "focus", "operate", "operates",
    "highest", "position", "standards", "close", "commits", "advanced",
    "netherlands", "world", "service", "grootste", "www", "expertise",
    "online", "largest", "amsterdam", "europe",
    "top", "future", "information", "digital", "change", "value", "values",
    "better", "strong", "trusted", "insights", "insight", "journey", "vision",
    "mission", "story", "stories", "growth", "driven", "enable", "enables",
    "enabled", "building", "built", "wellbeing", "careers",
}
_KEYWORD_STOPWORDS = _DEFAULT_STOPWORDS | {word.lower() for word in SEED_PROFILE_STOPWORDS}
_DOMAIN_PRIORITY_KEYWORDS = {
    "data", "analytics", "reporting", "governance", "ownership", "automation",
    "integration", "compliance", "forecasting", "planning", "inventory",
    "procurement", "pricing", "supply", "finance", "financial", "warehouse",
    "pipeline", "platform", "reliability", "standardization", "traceability",
    "orchestration", "manufacturing", "retail", "healthcare", "insurance",
    "banking", "logistics", "telecommunications", "pharmaceuticals",
    "operations", "master", "metrics", "governed",
}
_GENERIC_ACROSS_SEED_ALLOWLIST = {
    "data", "analytics", "reporting", "governance", "finance", "platform",
    "compliance", "automation", "integration", "forecasting", "planning",
    "inventory", "procurement", "pricing", "supply", "warehouse", "pipeline",
    "reliability", "standardization", "traceability",
}
_NEGATIVE_KEYWORD_CANDIDATES = (
    "travel",
    "tourism",
    "resort",
    "resorts",
    "hotel",
    "hotels",
    "casino",
    "gambling",
    "betting",
    "restaurant",
    "restaurants",
    "menu",
    "menus",
    "entertainment",
    "gaming",
    "leisure",
)
_MIN_PHRASE_FREQUENCY = 2


def _first_value(row: Dict, aliases: Iterable[str]) -> str:
    for key in aliases:
        value = row.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return ""


def normalize_domain(value: str) -> str:
    domain = re.sub(r"^(https?://|www\.)", "", (value or "").strip(), flags=re.IGNORECASE)
    return domain.rstrip("/").lower()


def normalize_seed_company_row(row: Dict) -> Optional[Dict]:
    """Normalize a seed/example CSV row."""
    name = _first_value(row, _ROW_ALIASES["name"])
    domain = normalize_domain(_first_value(row, _ROW_ALIASES["domain"]))
    if not name or not domain:
        return None

    return {
        "name": name,
        "domain": domain,
        "description": _first_value(row, _ROW_ALIASES["description"]),
        "industry": _first_value(row, _ROW_ALIASES["industry"]),
        "country": normalize_country_iso(_first_value(row, _ROW_ALIASES["country"])),
        "employee_count": parse_employee_count(_first_value(row, _ROW_ALIASES["employee_count"])),
    }


def load_seed_companies(csv_path: str) -> list[Dict]:
    """Load normalized seed/example companies from CSV."""
    if not csv_path or not os.path.exists(csv_path):
        return []

    seeds: list[Dict] = []
    seen_domains: set[str] = set()

    with open(csv_path, "r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            normalized = normalize_seed_company_row(row)
            if not normalized:
                continue
            if normalized["domain"] in seen_domains:
                continue
            seen_domains.add(normalized["domain"])
            seeds.append(normalized)

    return seeds


def _raw_description_tokens(text: str) -> list[str]:
    lowered = (text or "").lower()
    lowered = re.sub(r"https?://\S+|www\.\S+", " ", lowered)
    lowered = re.sub(r"\b\S+\.(?:com|nl|de|at|ch|no|dk|se)\b", " ", lowered)
    return re.findall(r"[a-z0-9][a-z0-9\-]*", lowered)


def _token_rejection_reason(token: str) -> Optional[str]:
    normalized = token.strip("-")
    if len(normalized) < 3:
        return "too_short"
    if normalized.isnumeric():
        return "numeric"
    if normalized in _KEYWORD_STOPWORDS:
        return "stopword_or_noise"
    return None


def _tokenize_description_with_rejections(text: str) -> tuple[set[str], Counter[str]]:
    tokens: set[str] = set()
    rejected: Counter[str] = Counter()
    for token in _raw_description_tokens(text):
        normalized = token.strip("-")
        rejection_reason = _token_rejection_reason(normalized)
        if rejection_reason:
            if rejection_reason == "stopword_or_noise":
                rejected[normalized] += 1
            continue
        tokens.add(normalized)
    return tokens, rejected


def _tokenize_description_sequence_with_rejections(text: str) -> tuple[list[str], Counter[str]]:
    tokens: list[str] = []
    rejected: Counter[str] = Counter()
    for token in _raw_description_tokens(text):
        normalized = token.strip("-")
        rejection_reason = _token_rejection_reason(normalized)
        if rejection_reason:
            if rejection_reason == "stopword_or_noise":
                rejected[normalized] += 1
            continue
        tokens.append(normalized)
    return tokens, rejected


def _tokenize_description(text: str) -> set[str]:
    tokens, _rejected = _tokenize_description_with_rejections(text)
    return tokens


def _second_pass_keyword_rejection_reason(token: str, doc_count: int, seed_count: int) -> Optional[str]:
    if token in _DOMAIN_PRIORITY_KEYWORDS:
        return None
    if seed_count >= 4:
        doc_ratio = doc_count / max(seed_count, 1)
        if doc_ratio >= 0.75 and token not in _GENERIC_ACROSS_SEED_ALLOWLIST:
            return "too_generic_across_seed_set"
    return None


def extract_description_keywords(text: str) -> set[str]:
    """Public helper for deterministic keyword extraction from company descriptions."""
    return _tokenize_description(text)


def _extract_industry_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for token in _raw_description_tokens(text):
        normalized = token.strip("-")
        rejection_reason = _token_rejection_reason(normalized)
        if rejection_reason:
            continue
        tokens.append(normalized)
    return tokens


def _phrase_rejection_reason(left: str, right: str, allowed_terms: set[str]) -> Optional[str]:
    if not left or not right:
        return "empty"
    if left == right:
        return "duplicate_token"
    if left not in allowed_terms and right not in allowed_terms:
        return "low_signal_phrase"
    return None


def _extract_description_phrases(text: str, allowed_terms: set[str]) -> set[str]:
    sequence, _rejected = _tokenize_description_sequence_with_rejections(text)
    phrases: set[str] = set()
    for idx in range(len(sequence) - 1):
        left = sequence[idx]
        right = sequence[idx + 1]
        if _phrase_rejection_reason(left, right, allowed_terms):
            continue
        phrases.add(f"{left} {right}")
    return phrases


def _dedupe_keep_order(values: Iterable[str]) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = str(value).strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        deduped.append(normalized)
    return deduped


def _percentile(values: list[int], percentile: float) -> int:
    if not values:
        return 0
    if len(values) == 1:
        return values[0]
    index = round((len(values) - 1) * percentile)
    return values[min(len(values) - 1, max(0, index))]


def build_seed_profile(seed_companies: list[Dict]) -> Dict:
    """Build a soft lookalike profile from seed/example companies."""
    employee_values = sorted(
        company["employee_count"]
        for company in seed_companies
        if isinstance(company.get("employee_count"), int) and company["employee_count"] > 0
    )

    keyword_counts: Counter[str] = Counter()
    phrase_counts: Counter[str] = Counter()
    industry_token_counts: Counter[str] = Counter()
    raw_token_counts: Counter[str] = Counter()
    excluded_noisy_counts: Counter[str] = Counter()
    for company in seed_companies:
        industry_token_counts.update(_extract_industry_tokens(company.get("industry", "")))

    seed_industry_keywords = _dedupe_keep_order(
        token
        for token, count in industry_token_counts.most_common(SEED_PROFILE_MAX_KEYWORDS)
        if count >= 1
    )[:8]
    phrase_allowed_terms = set(_DOMAIN_PRIORITY_KEYWORDS) | set(seed_industry_keywords)
    for company in seed_companies:
        description = company.get("description", "")
        raw_token_counts.update(_raw_description_tokens(description))
        tokens, rejected = _tokenize_description_with_rejections(description)
        keyword_counts.update(tokens)
        phrase_counts.update(_extract_description_phrases(description, phrase_allowed_terms))
        excluded_noisy_counts.update(rejected)

    keyword_items: list[tuple[str, int]] = []
    phrase_items: list[tuple[str, int]] = []
    second_pass_excluded_counts: Counter[str] = Counter()
    for keyword, count in keyword_counts.most_common():
        if count < SEED_PROFILE_MIN_KEYWORD_FREQUENCY:
            continue
        rejection_reason = _second_pass_keyword_rejection_reason(
            keyword,
            count,
            len(seed_companies),
        )
        if rejection_reason:
            second_pass_excluded_counts[keyword] += count
            continue
        keyword_items.append((keyword, count))
        if len(keyword_items) >= SEED_PROFILE_MAX_KEYWORDS:
            break

    for phrase, count in phrase_counts.most_common():
        if count < _MIN_PHRASE_FREQUENCY:
            continue
        phrase_items.append((phrase, count))
        if len(phrase_items) >= max(6, SEED_PROFILE_MAX_KEYWORDS // 2):
            break

    keywords = [keyword for keyword, _count in keyword_items]
    phrases = [phrase for phrase, _count in phrase_items]
    strong_keywords = [
        keyword
        for keyword in keywords
        if keyword in _DOMAIN_PRIORITY_KEYWORDS or keyword in seed_industry_keywords
    ]
    description_patterns = _dedupe_keep_order([*phrases, *strong_keywords])[:8]
    positive_vocabulary = set(keywords) | set(phrases) | set(seed_industry_keywords)
    negative_keywords = [
        token for token in _NEGATIVE_KEYWORD_CANDIDATES if token not in positive_vocabulary
    ][:8]
    description_lengths = [
        len(re.findall(r"\b\w+\b", company.get("description", "")))
        for company in seed_companies
        if company.get("description")
    ]
    raw_top_tokens = raw_token_counts.most_common(20)
    excluded_noisy_top_tokens = (excluded_noisy_counts + second_pass_excluded_counts).most_common(20)

    return {
        "seed_count": len(seed_companies),
        "employee_preferred_min": _percentile(employee_values, 0.25) if employee_values else 0,
        "employee_preferred_max": _percentile(employee_values, 0.75) if employee_values else 0,
        "employee_median": _percentile(employee_values, 0.50) if employee_values else 0,
        "employee_values": employee_values,
        "keywords": keywords,
        "keyword_items": keyword_items,
        "phrases": phrases,
        "raw_top_tokens": raw_top_tokens,
        "excluded_noisy_top_tokens": excluded_noisy_top_tokens,
        "negative_keywords": negative_keywords,
        "seed_industry_keywords": seed_industry_keywords,
        "description_patterns": description_patterns,
        "description_word_median": _percentile(sorted(description_lengths), 0.50) if description_lengths else 0,
    }
