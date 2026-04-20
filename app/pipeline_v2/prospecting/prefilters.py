from __future__ import annotations

from app.pipeline_v2.common.decisions import (
    REJECT_KNOWN_DOMAIN,
    REJECT_KNOWN_NAME,
    REJECT_THEME_MISMATCH,
)
from app.pipeline_v2.prospecting.config_icp_rules import (
    DECISION_REJECTED_THEME_MATCH,
)
from app.pipeline_v2.prospecting.icp_filter import (
    PrefilterResult,
    assign_icp_segment,
    classify_candidate_segment,
    has_strong_enterprise_evidence,
    industry_allowed,
    infer_segment_from_text,
    novelty_reject_reason,
    passes_hard_icp,
)
from app.pipeline_v2.prospecting.shortlister import (
    cheap_shortlist_score,
    shortlist_candidates_for_enrich,
)
from app.pipeline_v2.prospecting.theme_scorer import (
    contains_text_term,
    dedupe_terms,
    evaluate_theme_match,
    matching_text_terms,
    normalized_theme_text,
    search_profile_match_count,
    search_profile_phrases,
    search_profile_tokens,
    service_firm_exclusion,
)


def prefilter_theme_mismatch_result(theme_match_score: float, theme_match_keywords: list[str]) -> PrefilterResult:
    return PrefilterResult(
        accepted=False,
        reason=REJECT_THEME_MISMATCH,
        accept_decision=DECISION_REJECTED_THEME_MATCH,
        theme_match_score=theme_match_score,
        theme_match_keywords=theme_match_keywords,
        filtered_by_theme_match=True,
    )


__all__ = [
    "PrefilterResult",
    "REJECT_KNOWN_DOMAIN",
    "REJECT_KNOWN_NAME",
    "assign_icp_segment",
    "cheap_shortlist_score",
    "classify_candidate_segment",
    "contains_text_term",
    "dedupe_terms",
    "evaluate_theme_match",
    "has_strong_enterprise_evidence",
    "industry_allowed",
    "infer_segment_from_text",
    "matching_text_terms",
    "normalized_theme_text",
    "novelty_reject_reason",
    "passes_hard_icp",
    "prefilter_theme_mismatch_result",
    "search_profile_match_count",
    "search_profile_phrases",
    "search_profile_tokens",
    "service_firm_exclusion",
    "shortlist_candidates_for_enrich",
]
