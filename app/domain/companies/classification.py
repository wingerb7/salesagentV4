from __future__ import annotations

import re


def derive_icp_segment(employee_count):
    """Derive ICP segment from employee count."""
    if employee_count is None:
        return None
    try:
        employee_count = int(employee_count)
    except (TypeError, ValueError):
        return None
    if employee_count < 250:
        return None
    if employee_count <= 2000:
        return "mid_market"
    return "multinational"


def parse_structured_company_notes(notes: str) -> dict:
    """Extract legacy structured metadata from companies.notes."""
    text = (notes or "").strip()
    if not text:
        return {
            "icp_segment": None,
            "lookalike_score": None,
            "lookalike_reason": None,
            "clean_notes": "",
        }

    segment_match = re.search(r"\bicp_segment=([a-z_]+)\b", text, flags=re.IGNORECASE)
    score_match = re.search(r"\blookalike_score=([0-9]+(?:\.[0-9]+)?)\b", text, flags=re.IGNORECASE)
    keywords_match = re.search(r"\bseed_keywords=([^;|]+)", text, flags=re.IGNORECASE)

    clean_notes = text
    for pattern in (
        r"\bicp_segment=[^;|]+(?:[;|]\s*)?",
        r"\blookalike_score=[^;|]+(?:[;|]\s*)?",
        r"\bseed_keywords=[^;|]+(?:[;|]\s*)?",
    ):
        clean_notes = re.sub(pattern, "", clean_notes, flags=re.IGNORECASE)

    clean_notes = re.sub(r"\s*[;|]\s*", " | ", clean_notes).strip(" |;")
    clean_notes = re.sub(r"\s+", " ", clean_notes).strip()

    return {
        "icp_segment": segment_match.group(1).lower() if segment_match else None,
        "lookalike_score": float(score_match.group(1)) if score_match else None,
        "lookalike_reason": (
            f"Matched seed keywords: {keywords_match.group(1).strip()}"
            if keywords_match and keywords_match.group(1).strip()
            else None
        ),
        "clean_notes": clean_notes,
    }
