"""
Pure business logic for prospecting_v2.

All functions take a Candidate and return a result - no I/O, no side effects.
The concrete policy lives in v2-local modules; this file is the Candidate-facing
facade used by the flow and tests.
"""
from __future__ import annotations

from app.pipeline_v2.prospecting.prefilters import (
    evaluate_theme_match,
    novelty_reject_reason,
    passes_hard_icp,
)
from app.pipeline_v2.common.models import Candidate
from app.pipeline_v2.prospecting import rules, segment_mix


# ── helpers ──────────────────────────────────────────────────────────────────

def as_dict(c: Candidate) -> dict:
    """Convert a Candidate to the dict shape expected by the policy helpers.

    The helpers use both Lusha-style keys (companyName, companyDescription) and
    normalized keys (company_name, description) — we include both to be safe.
    """
    return {
        "company_id": c.company_id,
        "company_name": c.company_name,
        "company_domain": c.company_domain,
        "raw_company_domain": c.raw_company_domain,
        "canonical_company_domain": c.canonical_company_domain,
        # Lusha-style aliases used by service_firm_exclusion / strong_icp_override_matches
        "companyName": c.company_name,
        "name": c.company_name,
        "companyDescription": c.description,
        "description": c.description,
        "companyMainIndustry": c.industry,
        "mainIndustry": c.industry,
        "industry": c.industry,
        "industry_raw": c.industry_raw,
        "normalized_industry_bucket": c.normalized_industry_bucket,
        "employee_count": c.employee_count,
        "country": c.country,
        "website": c.website,
        # State set during earlier pipeline steps
        "icp_segment": c.icp_segment,
        "icp_segment_source": c.icp_segment_source,
        "theme_match_score": c.theme_match_score,
        "theme_match_keywords": c.theme_match_keywords,
        "lookalike_score": c.lookalike_score,
        "matched_seed_keywords": c.matched_seed_keywords,
        "strong_icp_override_matches": c.strong_icp_override_matches,
        "lookalike_component_scores": c.component_scores,
        "service_firm_exclusion_matches": c.service_firm_exclusion_matches,
        "end_client_override_applied": c.end_client_override_applied,
        "weak_description_signal": c.weak_description_signal,
    }


# ── prefilter checks ──────────────────────────────────────────────────────────

def check_novelty(c: Candidate, known_domains: set[str], known_names: set[str]) -> str:
    """Return a rejection reason if this candidate is a known duplicate, else ''."""
    return novelty_reject_reason(
        {
            "company_domain": c.company_domain,
            "company_name": c.company_name,
        },
        known_domains,
        known_names,
    )


def score_theme_match(c: Candidate, profile: dict) -> tuple[float, list[str], bool]:
    """Return (score 0-1, matched_terms, filtered_by_theme_mismatch).

    filtered=True means the candidate has enough text to evaluate but matched
    nothing — a clear mismatch we should reject before enriching.
    """
    return evaluate_theme_match(as_dict(c), profile)


def check_hard_icp(c: Candidate) -> tuple[bool, str]:
    """Run hard ICP checks (country, industry, employee count, service-firm exclusion).

    Mutates c.icp_segment, c.icp_segment_source, c.service_firm_exclusion_matches,
    and c.end_client_override_applied as a side effect of the prefilter helper.

    Returns (passes, reject_reason).
    """
    d = as_dict(c)
    # passes_hard_icp checks `"icp_segment" not in candidate` to decide whether to
    # classify the segment. If the key is present but empty, it skips classification
    # and then rejects on the empty value. Remove the key when not yet set so the
    # helper will classify it properly.
    if not c.icp_segment:
        d.pop("icp_segment", None)
        d.pop("icp_segment_source", None)
    result = passes_hard_icp(d)
    # Propagate mutations from the helper back onto Candidate
    c.icp_segment = d.get("icp_segment") or c.icp_segment
    c.icp_segment_source = d.get("icp_segment_source") or c.icp_segment_source
    c.service_firm_exclusion_matches = list(d.get("service_firm_exclusion_matches") or [])
    c.end_client_override_applied = bool(d.get("end_client_override_applied"))
    return result.accepted, result.reason


# ── lookalike scoring ─────────────────────────────────────────────────────────

def compute_lookalike(
    c: Candidate,
    seed_profile: dict,
    threshold_ratio: float,
) -> tuple[bool, int, list[str], dict[str, float]]:
    """Score candidate against the seed profile and decide accept/reject.

    Mutates c.strong_icp_override_matches as a side effect.

    Returns (accepted, score 0-100, matched_keywords, component_scores).
    """
    d = as_dict(c)
    overrides = rules.strong_icp_override_matches(d)
    c.strong_icp_override_matches = overrides
    d["strong_icp_override_matches"] = overrides

    score, matches, components = rules.score_lookalike(d, seed_profile)
    threshold = rules.lookalike_threshold_ratio_for_candidate(d, threshold_ratio)
    threshold_points = int(round(threshold * 100))
    accepted = bool(overrides) or score >= threshold_points
    return accepted, score, matches, components


def build_lookalike_reason(c: Candidate) -> str:
    """Build a human-readable lookalike acceptance reason string."""
    return rules.build_lookalike_reason(as_dict(c))


def build_reason(c: Candidate) -> str:
    """Backward-compatible alias for build_lookalike_reason()."""
    return build_lookalike_reason(c)


# ── shortlist / backlog ranking ───────────────────────────────────────────────

def shortlist_score(c: Candidate) -> int:
    """Cheap pre-enrich ranking score. Higher = better candidate to spend a credit on."""
    score = int(round(c.theme_match_score * 100))
    if c.weak_description_signal:
        score -= 8
    if c.company_id:
        score += 3
    if c.company_domain:
        score += 2
    if c.description:
        score += 2
    if c.company_name:
        score += 1
    return score


def backlog_priority(c: Candidate) -> float:
    """Compute a priority score (0-100) for ordering the backlog queue."""
    return rules.compute_backlog_priority(as_dict(c))


# ── segment mix (global, applied after all profiles) ─────────────────────────

def apply_segment_mix(
    accepted: list[Candidate],
    slot_limit: int,
    accepted_by_segment: dict[str, int],
) -> list[Candidate]:
    """Return the subset of accepted candidates that fit the segment mix budget.

    Candidates not in the returned list should be deferred to backlog.
    Uses the same segment-mix algorithm, ported locally into v2.
    """
    dicts = [as_dict(c) for c in accepted]
    # score_lookalike already ran, so lookalike_score is set on the dict via as_dict()
    for d, c in zip(dicts, accepted):
        d["lookalike_score"] = c.lookalike_score or 0

    selected_dicts = segment_mix.prioritize_candidates_by_segment_mix(
        dicts,
        slot_limit=slot_limit,
        accepted_by_segment=accepted_by_segment,
    )
    selected_domains = {d.get("company_domain") for d in selected_dicts}
    return [c for c in accepted if c.company_domain in selected_domains]


def get_threshold_ratio() -> float:
    """Load the lookalike threshold ratio (respects env override)."""
    ratio, _ = rules.resolve_lookalike_threshold_ratio()
    return ratio
