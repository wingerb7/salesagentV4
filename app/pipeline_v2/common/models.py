"""
Canonical data models for pipeline_v2.

A Candidate is built once from raw search data, enriched in-place,
scored, decided, and persisted — without rebuilding a new shape at each step.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Candidate:
    """A company candidate flowing through the prospecting pipeline.

    Built from a raw Lusha search result, then enriched, scored, and decided
    in-place. The same object is passed from normalization through persistence.
    """
    # ── core firmographics ───────────────────────────────────────────────────
    company_id: str = ""
    company_name: str = ""
    company_domain: str = ""
    raw_company_domain: str = ""
    canonical_company_domain: str = ""
    domain_resolution_reason: str = ""
    suspicious_domain: bool = False
    industry: str = ""
    industry_raw: str = ""
    normalized_industry_bucket: str = ""
    employee_count: Optional[int] = None
    country: str = ""
    description: str = ""
    website: str = ""

    # ── segment classification (set during prefilter / hard-ICP check) ───────
    icp_segment: str = ""
    icp_segment_source: str = ""

    # ── theme match (set during prefilter) ───────────────────────────────────
    theme_match_score: float = 0.0
    theme_match_keywords: list[str] = field(default_factory=list)
    weak_description_signal: bool = False

    # ── service-firm check (set during hard-ICP) ────────────────────────────
    service_firm_exclusion_matches: list[str] = field(default_factory=list)
    end_client_override_applied: bool = False

    # ── lookalike scoring (set after enrich) ────────────────────────────────
    lookalike_score: Optional[int] = None
    lookalike_reason: str = ""
    matched_seed_keywords: list[str] = field(default_factory=list)
    strong_icp_override_matches: list[str] = field(default_factory=list)
    component_scores: dict[str, float] = field(default_factory=dict)

    # ── final decision (set after scoring) ──────────────────────────────────
    decision: str = ""        # "accepted" | "deferred" | "rejected"
    reject_reason: str = ""

    # ── search context (set at normalization time) ───────────────────────────
    profile_name: str = ""
    query_variant_label: str = ""
    dedup_key: str = ""
    enrich_source: str = "current_run"   # "current_run" | "backlog"
    adaptive_enrich_triggered: bool = False


@dataclass
class RunContext:
    """Immutable run configuration loaded before the pipeline starts."""
    run_id: str
    seed_profile: dict
    known_domains: set[str]
    known_names: set[str]
    weekly_prospect_count: int
    weekly_cap: int
    threshold_ratio: float
    # mutable: updated as candidates are accepted
    accepted_by_segment: dict[str, int] = field(default_factory=dict)


@dataclass
class RunSummary:
    """Lightweight statistics collected during a prospecting run."""
    run_id: str
    searched: int = 0
    normalized: int = 0
    prefiltered_out: int = 0
    shortlisted_for_enrich: int = 0
    enriched: int = 0
    accepted: int = 0
    deferred: int = 0
    rejected: int = 0
    errors: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        return (
            f"run={self.run_id} searched={self.searched} normalized={self.normalized} "
            f"prefiltered_out={self.prefiltered_out} shortlisted={self.shortlisted_for_enrich} "
            f"enriched={self.enriched} accepted={self.accepted} "
            f"deferred={self.deferred} rejected={self.rejected}"
        )
