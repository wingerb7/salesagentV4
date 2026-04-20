from __future__ import annotations

from dataclasses import dataclass
import re


@dataclass(frozen=True, slots=True)
class ExcludeKeywordMatch:
    reason_id: str
    keyword: str
    severity: str
    action: str


_RULES: tuple[tuple[str, tuple[str, ...], str, str], ...] = (
    (
        "exclude_keyword_government",
        ("government", "govt"),
        "soft",
        "manual_review",
    ),
    (
        "exclude_keyword_public_sector",
        ("public sector", "public-sector", "public service"),
        "soft",
        "manual_review",
    ),
    (
        "exclude_keyword_non_profit",
        ("non-profit", "nonprofit", "charity", "charitable"),
        "hard",
        "reject",
    ),
    (
        "exclude_keyword_staffing",
        ("staffing", "staffing agency", "recruitment agency", "recruitment", "headhunter"),
        "hard",
        "reject",
    ),
)


def _normalize_text(value: str) -> str:
    text = (value or "").strip().lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _contains_phrase(haystack: str, phrase: str) -> bool:
    normalized_haystack = _normalize_text(haystack)
    normalized_phrase = _normalize_text(phrase)
    if not normalized_haystack or not normalized_phrase:
        return False
    escaped = re.escape(normalized_phrase).replace(r"\ ", r"\s+")
    return re.search(rf"\b{escaped}\b", normalized_haystack) is not None


def find_exclude_keyword_matches(*texts: str) -> list[ExcludeKeywordMatch]:
    matches: list[ExcludeKeywordMatch] = []
    haystack = " ".join(text for text in texts if text)
    if not haystack:
        return matches

    for reason_id, keywords, severity, action in _RULES:
        for keyword in keywords:
            if _contains_phrase(haystack, keyword):
                matches.append(
                    ExcludeKeywordMatch(
                        reason_id=reason_id,
                        keyword=keyword,
                        severity=severity,
                        action=action,
                    )
                )
                break
    return matches


def normalize_exclude_keyword_reason(reason: str) -> str:
    reason = (reason or "").strip().lower()
    if reason.startswith("exclude_keyword="):
        value = reason.split("=", 1)[1].strip()
        value = _normalize_text(value).replace(" ", "_")
        if value:
            return f"exclude_keyword_{value}"
    return reason or "unknown"
