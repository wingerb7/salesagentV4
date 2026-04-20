from __future__ import annotations

import os
import re

from config import (
    ICP_MIN_EMPLOYEES,
    LOOKALIKE_ENABLED,
    LOOKALIKE_SCORE_THRESHOLD,
    LOOKALIKE_SCORE_THRESHOLD_MULTINATIONAL,
    LOOKALIKE_SCORE_WEIGHTS,
    PROSPECTING_STRONG_ICP_OVERRIDE_TERMS,
)
from app.pipeline_v2.prospecting.prefilters import matching_text_terms, normalized_theme_text
from app.pipeline_v2.prospecting.seed_profile import extract_description_keywords


def resolve_lookalike_threshold_ratio() -> tuple[float, str]:
    raw_override = (os.getenv("LOOKALIKE_SCORE_THRESHOLD_OVERRIDE") or "").strip()
    if not raw_override:
        return float(LOOKALIKE_SCORE_THRESHOLD), "default"

    try:
        value = float(raw_override)
    except ValueError:
        print(
            "  ⚠️  Invalid LOOKALIKE_SCORE_THRESHOLD_OVERRIDE="
            f"{raw_override!r}; using default {LOOKALIKE_SCORE_THRESHOLD:.2f}"
        )
        return float(LOOKALIKE_SCORE_THRESHOLD), "default_invalid_override"

    if value > 1.0 and value <= 100.0:
        value = value / 100.0
    if not 0.0 <= value <= 1.0:
        print(
            "  ⚠️  Out-of-range LOOKALIKE_SCORE_THRESHOLD_OVERRIDE="
            f"{raw_override!r}; using default {LOOKALIKE_SCORE_THRESHOLD:.2f}"
        )
        return float(LOOKALIKE_SCORE_THRESHOLD), "default_invalid_override"
    return value, "env_override"


def employee_similarity_score(seed_profile: dict, employee_count: int | None) -> float:
    if not seed_profile.get("seed_count"):
        return 1.0
    if not employee_count:
        return 0.0

    preferred_min = seed_profile.get("employee_preferred_min") or 0
    preferred_max = seed_profile.get("employee_preferred_max") or 0
    median = seed_profile.get("employee_median") or 0

    if preferred_min and preferred_max and preferred_min <= employee_count <= preferred_max:
        return 1.0
    if median:
        ratio = abs(employee_count - median) / max(median, 1)
        if ratio <= 0.25:
            return 0.8
        if ratio <= 0.50:
            return 0.5
    if employee_count >= ICP_MIN_EMPLOYEES:
        return 0.3
    return 0.0


def description_keyword_score(seed_profile: dict, description: str) -> tuple[float, list[str]]:
    if not seed_profile.get("seed_count"):
        return 1.0, []

    tokens = extract_description_keywords(description)
    if not tokens:
        return 0.0, []

    target_keywords = set(seed_profile.get("keywords", [])[:12])
    matches = sorted(tokens.intersection(target_keywords))
    return min(1.0, len(matches) / 4), matches[:5]


def description_relevance_score(description: str, matches: list[str]) -> float:
    if not description:
        return 0.0

    word_count = len(re.findall(r"\b\w+\b", description))
    if word_count >= 20 and len(matches) >= 2:
        return 1.0
    if word_count >= 10 and matches:
        return 0.8
    if word_count >= 10:
        return 0.6
    if word_count >= 5:
        return 0.3
    return 0.0


def score_lookalike(candidate: dict, seed_profile: dict) -> tuple[int, list[str], dict[str, float]]:
    if not LOOKALIKE_ENABLED:
        return 100, [], {}

    keyword_ratio, matches = description_keyword_score(seed_profile, candidate.get("description", ""))
    employee_ratio = employee_similarity_score(seed_profile, candidate.get("employee_count"))
    description_ratio = description_relevance_score(candidate.get("description", ""), matches)
    weights = dict(LOOKALIKE_SCORE_WEIGHTS)
    if not candidate.get("employee_count"):
        weights["employee_similarity"] = 0.0
        remaining_weight = weights["keyword_similarity"] + weights["description_relevance"]
        if remaining_weight > 0:
            weights["keyword_similarity"] = weights["keyword_similarity"] / remaining_weight
            weights["description_relevance"] = weights["description_relevance"] / remaining_weight
    component_scores = {
        "employee_similarity": employee_ratio * weights["employee_similarity"],
        "keyword_similarity": keyword_ratio * weights["keyword_similarity"],
        "description_relevance": description_ratio * weights["description_relevance"],
    }
    total_ratio = sum(component_scores.values())
    return min(100, round(total_ratio * 100)), matches, component_scores


def strong_icp_override_matches(candidate_like: dict) -> list[str]:
    haystack = normalized_theme_text(
        candidate_like.get("companyName"),
        candidate_like.get("company_name"),
        candidate_like.get("name"),
        candidate_like.get("companyDescription"),
        candidate_like.get("description"),
        candidate_like.get("companyMainIndustry"),
        candidate_like.get("mainIndustry"),
        candidate_like.get("industry"),
    )
    if not haystack:
        return []
    return matching_text_terms(haystack, PROSPECTING_STRONG_ICP_OVERRIDE_TERMS)[:6]


def lookalike_threshold_ratio_for_candidate(candidate: dict, default_ratio: float) -> float:
    if candidate.get("strong_icp_override_matches"):
        return 0.0
    theme_match_score = float(candidate.get("theme_match_score") or 0.0)
    if theme_match_score <= 0.0:
        return max(default_ratio, 0.45)
    if candidate.get("icp_segment") == "multinational":
        return min(default_ratio, float(LOOKALIKE_SCORE_THRESHOLD_MULTINATIONAL))
    return default_ratio


def build_lookalike_reason(candidate: dict) -> str:
    matches = candidate.get("matched_seed_keywords") or []
    override_matches = candidate.get("strong_icp_override_matches") or []
    components = candidate.get("lookalike_component_scores") or {}
    if not components:
        for key in ("employee_similarity", "keyword_similarity", "description_relevance"):
            value = candidate.get(key)
            if value in (None, ""):
                continue
            try:
                components[key] = float(value)
            except (TypeError, ValueError):
                continue

    parts = ["Seed similarity accepted"]
    if override_matches:
        parts.append("ICP override: " + ", ".join(override_matches))
    if matches:
        parts.append("matched keywords: " + ", ".join(matches))

    if components:
        formatted_components = []
        for key, label in (
            ("employee_similarity", "employee"),
            ("keyword_similarity", "keyword"),
            ("description_relevance", "description"),
        ):
            value = components.get(key)
            if value is None:
                continue
            try:
                formatted_components.append(f"{label}={float(value):.2f}")
            except (TypeError, ValueError):
                continue
        if formatted_components:
            parts.append("components: " + ", ".join(formatted_components))

    return "; ".join(parts)


def compute_backlog_priority(candidate: dict) -> float:
    score = 40.0
    segment = candidate.get("icp_segment") or ""
    if segment == "mid_market":
        score += 15
    elif segment == "multinational":
        score += 10
    theme = float(candidate.get("theme_match_score") or 0.0)
    score += theme * 20
    if candidate.get("employee_count") is not None:
        score += 8
    if candidate.get("company_id"):
        score += 7
    if candidate.get("company_domain"):
        score += 5
    if candidate.get("industry"):
        score += 3
    if candidate.get("description"):
        score += 2
    if candidate.get("weak_description_signal"):
        score -= 5
    return min(score, 100.0)
