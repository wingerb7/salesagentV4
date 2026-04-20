from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Iterable, Optional

from app.domain.icp import policy as icp_policy


@dataclass(frozen=True, slots=True)
class LeadPriorityComponents:
    icp_component: int
    signal_component: int
    timing_component: float
    final_priority_score: int


def build_icp_industry_keywords(icp_industries: Iterable[str]) -> list[str]:
    return icp_policy.build_icp_industry_keywords(icp_industries)


def stored_icp_component(company_data: dict) -> Optional[int]:
    """
    Return the stored upstream ICP score when it is explicitly populated.

    For compatibility with older data, empty/zero-like values still fall back
    to downstream ranking heuristics instead of being treated as canonical.
    """
    stored_score = company_data.get("icp_score")
    if stored_score in (None, ""):
        return None
    if isinstance(stored_score, str):
        stored_score = stored_score.strip()
        if not stored_score:
            return None
        if not stored_score.isdigit():
            return None
        stored_score = int(stored_score)
    if isinstance(stored_score, (int, float)) and stored_score > 0:
        return int(stored_score)
    return None


def calculate_rank_support_icp_fallback(
    company_data: dict,
    *,
    icp_countries: set[str],
    icp_industry_keywords: Iterable[str],
) -> int:
    """
    Legacy ranking fallback when upstream `icp_score` is missing.
    """
    score = 0

    employees = company_data.get("employee_count")
    if employees:
        if employees >= 2000:
            score += 25
        elif employees >= 500:
            score += 20
        elif employees >= 250:
            score += 15

    if icp_policy.industry_matches_icp_keywords(company_data.get("industry"), icp_industry_keywords):
        score += 25
    else:
        score += 10

    country = (company_data.get("country") or "").upper()
    if country in icp_countries:
        if country == "NL":
            score += 15
        else:
            score += 12
    else:
        score += 3

    return min(score, 100)


def resolve_icp_component(
    company_data: dict,
    *,
    icp_countries: set[str],
    icp_industry_keywords: Iterable[str],
) -> int:
    """
    Resolve the ICP ranking component, preferring upstream truth first.

    This must not re-decide whether the company should have entered the
    pipeline at all. It only provides a ranking input for qualification.
    """
    stored_score = stored_icp_component(company_data)
    if stored_score is not None:
        return stored_score

    return calculate_rank_support_icp_fallback(
        company_data,
        icp_countries=icp_countries,
        icp_industry_keywords=icp_industry_keywords,
    )


def calculate_icp_score(
    company_data: dict,
    *,
    icp_countries: set[str],
    icp_industry_keywords: Iterable[str],
) -> int:
    """Backward-compatible wrapper for the ICP ranking component."""
    return resolve_icp_component(
        company_data,
        icp_countries=icp_countries,
        icp_industry_keywords=icp_industry_keywords,
    )


def calculate_timing_score(signal_date: str) -> float:
    """
    Calculate timing decay: 100 * e^(-0.05 * days_old).
    """
    try:
        signal_datetime = parse_datetime(signal_date)
        if signal_datetime is None:
            return 100.0

        days_old = (datetime.now() - signal_datetime).days
        timing_score = 100 * math.exp(-0.05 * days_old)
        return round(timing_score, 2)
    except Exception as exc:
        print(f"Error calculating timing score: {exc}")
        return 100.0


def parse_datetime(value) -> Optional[datetime]:
    """
    Parse supported datetime formats from signals.

    Supports:
    - ISO 8601 (with/without timezone)
    - RFC 2822 / RSS dates
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            dt = parsedate_to_datetime(raw)
    else:
        return None

    if dt.tzinfo is not None:
        return dt.astimezone().replace(tzinfo=None)
    return dt


def build_priority_components(
    company_data: dict,
    signal_data: dict,
    *,
    weights: dict[str, float],
    icp_countries: set[str],
    icp_industry_keywords: Iterable[str],
) -> LeadPriorityComponents:
    icp_component = resolve_icp_component(
        company_data,
        icp_countries=icp_countries,
        icp_industry_keywords=icp_industry_keywords,
    )
    signal_component = int(signal_data.get("signal_score") or 0)
    timing_component = calculate_timing_score(signal_data.get("event_date"))
    final_priority_score = round(
        (icp_component * weights["icp_score"])
        + (signal_component * weights["signal_score"])
        + (timing_component * weights["timing_score"])
    )
    return LeadPriorityComponents(
        icp_component=icp_component,
        signal_component=signal_component,
        timing_component=timing_component,
        final_priority_score=final_priority_score,
    )
