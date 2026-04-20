"""
Shared copy-side signal helpers for outreach generation and personalization.

These helpers only shape and validate signal text for email copy. They are not
the source of truth for company validity or broad signal validity upstream.
"""

import re


SIGNAL_MATCH_STOPWORDS = {
    "noticed", "signals", "active", "focus", "priorities", "likely",
    "include", "their", "about", "your", "this", "that", "from",
    "with", "team", "company", "given", "role", "imagine", "ongoing",
    "remain", "practical", "gezien", "rol", "vermoed", "blijvend",
}
SIGNAL_TYPE_KEYWORDS = {
    "hiring_spike": ("hiring", "hire", "vacancy", "recruit", "roles"),
    "data_analytics_vacancy": ("data", "analytics", "vacancy", "hiring", "role"),
    "leadership_change": ("leadership", "cto", "cdo", "executive", "appointed"),
    "acquisition_merge": ("acquisition", "acquired", "merger", "merge", "integration"),
}


def summary_mentions_company(signal_summary: str, company_name: str) -> bool:
    """Return True only when the summary clearly mentions the target company."""
    summary_lower = (signal_summary or "").lower()
    company_lower = (company_name or "").strip().lower()
    if not summary_lower or not company_lower:
        return False

    aliases = {company_lower}
    aliases.update(
        token
        for token in re.findall(r"[a-z0-9]{3,}", company_lower)
        if token not in {"group", "holding", "holdings", "company"}
    )

    for alias in aliases:
        if re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", summary_lower):
            return True
    return False


def has_signal_mention(signal_type: str, signal_summary: str, body_text: str) -> bool:
    """Allow explicit paraphrases of the outreach reason, not only exact substrings."""
    body_lower = (body_text or "").lower()
    summary_lower = (signal_summary or "").lower()

    summary_prefix = summary_lower[:30].strip()
    if summary_prefix and summary_prefix in body_lower:
        return True
    if signal_type and signal_type in body_lower:
        return True

    if any(keyword in body_lower for keyword in SIGNAL_TYPE_KEYWORDS.get(signal_type, ())):
        return True

    summary_tokens = {
        token
        for token in re.findall(r"[a-z]{4,}", summary_lower)
        if token not in SIGNAL_MATCH_STOPWORDS
    }
    if not summary_tokens:
        return False
    body_tokens = set(re.findall(r"[a-z]{4,}", body_lower))
    return len(summary_tokens & body_tokens) >= 2


def normalize_signal_summary(
    signal_type: str,
    signal_summary: str,
    company_name: str,
    job_title: str,
) -> str:
    """Build a short outreach reason without changing upstream validity semantics."""
    raw = re.sub(r"\s+", " ", (signal_summary or "")).strip()
    normalized_type = (signal_type or "").strip().lower()

    if normalized_type == "no_signal_fallback":
        return raw

    if raw:
        lowered = raw.lower()
        if lowered.startswith("icp match"):
            return (
                f"I noticed signals that {company_name} is actively focused on data, AI, "
                f"or platform architecture priorities."
            )
        if lowered.startswith("website observation"):
            return (
                f"I noticed signals from your website direction that point to active "
                f"data, AI, or platform priorities."
            )
        if lowered.startswith(("i noticed", "we noticed")):
            return raw
        return f"I noticed {raw.rstrip('.') }."

    role = (job_title or "your team").strip()
    if normalized_type == "icp_match":
        return (
            f"I noticed signals that your {role} priorities likely include data, AI, "
            f"or platform architecture focus."
        )
    if normalized_type == "website_observation":
        return (
            f"I noticed signals from your public direction that suggest active focus on "
            f"data, AI, or platform architecture priorities."
        )
    return "I noticed signals of active focus on data, AI, platform, or architecture priorities."


def resolve_signal_hook_summary(
    *,
    signal_summary: str,
    company_name: str,
    fallback_hook: str,
    website_summary: str = "",
    description: str = "",
) -> str:
    """Resolve the strongest safe hook text from already-prepared signal copy input."""
    cleaned_summary = re.sub(r"\s+", " ", (signal_summary or "")).strip()
    if cleaned_summary:
        if summary_mentions_company(cleaned_summary, company_name):
            return cleaned_summary
        return (fallback_hook or "").strip()

    website_context = (website_summary or description or "").strip()
    if website_context:
        return website_context[:220]

    return (fallback_hook or "").strip()


def prepare_signal_hook_summary(
    *,
    signal_type: str,
    signal_summary: str,
    company_name: str,
    job_title: str,
    fallback_hook: str,
    website_summary: str = "",
    description: str = "",
) -> str:
    """Prepare hook-ready signal text for outreach generation and copy validation."""
    return resolve_signal_hook_summary(
        signal_summary=normalize_signal_summary(
            signal_type=signal_type,
            signal_summary=signal_summary,
            company_name=company_name,
            job_title=job_title,
        ),
        company_name=company_name,
        fallback_hook=fallback_hook,
        website_summary=website_summary,
        description=description,
    )
