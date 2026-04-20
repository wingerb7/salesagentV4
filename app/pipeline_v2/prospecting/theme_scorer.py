from __future__ import annotations

import re
from typing import Optional

from config import (
    PROSPECTING_END_CLIENT_OVERRIDE_TERMS,
    PROSPECTING_SERVICE_FIRM_CLIENT_DELIVERY_PHRASES,
    PROSPECTING_SERVICE_FIRM_DELIVERY_TERMS,
    PROSPECTING_SERVICE_FIRM_EXCLUSION_KEYWORDS,
    PROSPECTING_SERVICE_FIRM_SOFT_CONSULTING_TERMS,
)

from app.pipeline_v2.prospecting.config_icp_rules import (
    GENERIC_THEME_TOKENS,
    SEARCH_PROFILE_STOPWORDS,
)


def contains_text_term(haystack: str, term: str) -> bool:
    normalized_term = (term or "").strip().lower()
    if not haystack or not normalized_term:
        return False
    escaped = re.escape(normalized_term).replace(r"\ ", r"\s+")
    return re.search(rf"\b{escaped}\b", haystack) is not None


def matching_text_terms(haystack: str, terms: list[str]) -> list[str]:
    matches: list[str] = []
    for term in terms:
        if contains_text_term(haystack, term) and term not in matches:
            matches.append(term)
    return matches


def dedupe_terms(values: list[str]) -> list[str]:
    deduped: list[str] = []
    for value in values:
        if value and value not in deduped:
            deduped.append(value)
    return deduped


def normalized_theme_text(*values: str) -> str:
    normalized = " ".join(str(value or "").strip().lower() for value in values if value)
    normalized = re.sub(r"[^a-z0-9]+", " ", normalized)
    return re.sub(r"\s+", " ", normalized).strip()


def service_firm_exclusion(candidate_like: dict) -> tuple[bool, list[str], bool]:
    name_haystack = normalized_theme_text(
        candidate_like.get("companyName"),
        candidate_like.get("company_name"),
        candidate_like.get("name"),
    )
    description_haystack = normalized_theme_text(
        candidate_like.get("companyDescription"),
        candidate_like.get("description"),
        candidate_like.get("companyMainIndustry"),
        candidate_like.get("industry"),
    )
    haystack = normalized_theme_text(name_haystack, description_haystack)
    if not haystack:
        return False, [], False

    hard_matches = dedupe_terms(
        matching_text_terms(name_haystack, PROSPECTING_SERVICE_FIRM_EXCLUSION_KEYWORDS)
        + matching_text_terms(description_haystack, PROSPECTING_SERVICE_FIRM_EXCLUSION_KEYWORDS)
    )
    if hard_matches:
        return True, hard_matches[:6], False

    consulting_hits = matching_text_terms(haystack, PROSPECTING_SERVICE_FIRM_SOFT_CONSULTING_TERMS)
    client_delivery_hits = matching_text_terms(haystack, PROSPECTING_SERVICE_FIRM_CLIENT_DELIVERY_PHRASES)
    delivery_hits = matching_text_terms(haystack, PROSPECTING_SERVICE_FIRM_DELIVERY_TERMS)
    end_client_hits = matching_text_terms(haystack, PROSPECTING_END_CLIENT_OVERRIDE_TERMS)
    soft_matches = dedupe_terms(consulting_hits + client_delivery_hits + delivery_hits)

    consulting_score = 2 if consulting_hits else 0
    client_delivery_score = 1 if client_delivery_hits else 0
    delivery_score = 1 if delivery_hits else 0
    soft_reject = (consulting_score + client_delivery_score + delivery_score) >= 3
    if end_client_hits and soft_reject:
        return False, soft_matches[:6], True
    return soft_reject, soft_matches[:6], False


def search_profile_tokens(profile: dict) -> tuple[str, ...]:
    values = list(profile.get("search_text_ideas") or [])
    if profile.get("theme"):
        values.append(profile["theme"])
    tokens: list[str] = []
    for value in values:
        for token in re.findall(r"[a-z]{3,}", (value or "").lower()):
            if token in SEARCH_PROFILE_STOPWORDS:
                continue
            if token not in tokens:
                tokens.append(token)
    return tuple(tokens)


def search_profile_phrases(profile: dict) -> tuple[str, ...]:
    phrases: list[str] = []
    seen: set[str] = set()
    values = list(profile.get("search_text_ideas") or [])
    if profile.get("theme"):
        values.append(profile["theme"])
    for value in values:
        tokens = [
            token
            for token in re.findall(r"[a-z]{3,}", (value or "").lower())
            if token not in SEARCH_PROFILE_STOPWORDS
        ]
        if len(tokens) < 2:
            continue
        for index in range(len(tokens) - 1):
            phrase = f"{tokens[index]} {tokens[index + 1]}"
            if phrase not in seen:
                seen.add(phrase)
                phrases.append(phrase)
    return tuple(phrases)


def evaluate_theme_match(candidate_like: dict, profile: dict) -> tuple[float, list[str], bool]:
    haystack_text = normalized_theme_text(
        candidate_like.get("companyDescription"),
        candidate_like.get("description"),
        candidate_like.get("companyName"),
        candidate_like.get("company_name"),
        candidate_like.get("name"),
    )
    if not haystack_text:
        return 0.0, [], False

    haystack_tokens = set(re.findall(r"[a-z]{3,}", haystack_text))
    token_hits = [token for token in search_profile_tokens(profile) if token in haystack_tokens]
    phrase_hits = [phrase for phrase in search_profile_phrases(profile) if phrase in haystack_text]
    strong_token_hits = [token for token in token_hits if token not in GENERIC_THEME_TOKENS]
    generic_token_hits = [token for token in token_hits if token in GENERIC_THEME_TOKENS]

    matched_terms: list[str] = []
    for term in list(phrase_hits) + strong_token_hits + generic_token_hits:
        if term not in matched_terms:
            matched_terms.append(term)

    score = min(
        1.0,
        (len(phrase_hits) * 0.32)
        + (len(strong_token_hits) * 0.18)
        + (len(generic_token_hits) * 0.06),
    )
    word_count = len(re.findall(r"[a-z0-9]+", haystack_text))
    filtered = word_count >= 18 and not phrase_hits and not strong_token_hits and score == 0.0
    return score, matched_terms[:6], filtered


def search_profile_match_count(raw_candidate: dict, profile: dict) -> int:
    _score, matches, _filtered = evaluate_theme_match(raw_candidate, profile)
    return len(matches)
