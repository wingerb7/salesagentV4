"""
Decision constants for pipeline_v2.

candidate.decision is always one of ACCEPTED / DEFERRED / REJECTED.
candidate.reject_reason uses one of the REJECT_* or DEFER_* constants below.
"""

# ── final decisions ──────────────────────────────────────────────────────────
ACCEPTED = "accepted"
DEFERRED = "deferred"
REJECTED = "rejected"

# ── rejection reasons ────────────────────────────────────────────────────────
# Deduplication
REJECT_KNOWN_DOMAIN = "known_duplicate_domain"
REJECT_KNOWN_NAME = "known_duplicate_name"

# Missing data
REJECT_MISSING_DOMAIN = "missing_domain"

# Hard ICP filter
REJECT_SERVICE_FIRM = "exclude_service_firm"
REJECT_HARD_ICP = "rejected_hard_icp"

# Theme matching
REJECT_THEME_MISMATCH = "clear_theme_mismatch"

# Lookalike scoring
REJECT_LOOKALIKE = "rejected_lookalike"

# ── deferral reasons ─────────────────────────────────────────────────────────
DEFER_SEGMENT_MIX = "deferred_segment_mix"
DEFER_NOT_SHORTLISTED = "not_shortlisted_for_enrich"
