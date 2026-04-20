from __future__ import annotations

from typing import Optional

from app.pipeline_v2.prospecting.field_extractors import (
    extract_company_candidate_id,
    normalize_company_domain,
)


def cheap_shortlist_score(
    raw_candidate: dict,
    profile: dict,
    theme_match_score: float = 0.0,
    theme_match_keywords: Optional[list[str]] = None,
) -> tuple[int, int]:
    del profile
    match_count = len(theme_match_keywords or [])
    score = int(round(theme_match_score * 100))
    if extract_company_candidate_id(
        raw_candidate.get("companyId"),
        raw_candidate.get("id"),
        (raw_candidate.get("company") or {}).get("companyId"),
        (raw_candidate.get("company") or {}).get("id"),
    ):
        score += 3
    if normalize_company_domain(
        raw_candidate.get("fqdn")
        or raw_candidate.get("domain")
        or raw_candidate.get("website")
        or raw_candidate.get("companyWebsite")
        or ""
    ):
        score += 2
    if raw_candidate.get("companyDescription") or raw_candidate.get("description"):
        score += 2
    if raw_candidate.get("companyName") or raw_candidate.get("name"):
        score += 1
    return score, match_count


def shortlist_candidates_for_enrich(profile_candidates: list[dict], profile: dict) -> list[dict]:
    enrichable: list[tuple[tuple[int, int, str], dict]] = []
    for item in profile_candidates:
        raw = item["raw_search"]
        company_id = extract_company_candidate_id(
            raw.get("companyId"),
            raw.get("id"),
            (raw.get("company") or {}).get("companyId"),
            (raw.get("company") or {}).get("id"),
        )
        if not company_id:
            continue
        score, match_count = cheap_shortlist_score(
            raw,
            profile,
            theme_match_score=float(item.get("theme_match_score") or 0.0),
            theme_match_keywords=list(item.get("theme_match_keywords") or []),
        )
        tie_breaker = (
            raw.get("companyName")
            or raw.get("name")
            or raw.get("fqdn")
            or raw.get("domain")
            or ""
        ).lower()
        enrichable.append(((score, match_count, tie_breaker), item))

    enrichable.sort(key=lambda item: (-item[0][0], -item[0][1], item[0][2]))
    limit = int(profile.get("max_enrich_candidates") or 0)
    if limit <= 0:
        return []
    return [item for _rank, item in enrichable[:limit]]
