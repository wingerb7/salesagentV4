"""
Prospecting v2 flow: load → transform → decide → persist.

Read this file top-to-bottom to understand what a prospecting run does.
Each section maps to one named step in the pipeline.
"""
from __future__ import annotations

import hashlib
import uuid
from collections import Counter, defaultdict
from datetime import date
from typing import Optional

import config
from app.pipeline_v2.prospecting.normalization import (
    candidate_from_raw,
    company_candidate_dedupe_key,
    update_candidate_from_enrich,
)
from app.pipeline_v2.prospecting import company_search_filters
from app.pipeline_v2.prospecting.search_profiles import load_search_profiles
from app.pipeline_v2.prospecting.seed_profile import build_seed_profile, load_seed_companies
from app.pipeline_v2.common.decisions import (
    ACCEPTED,
    DEFER_NOT_SHORTLISTED,
    DEFER_SEGMENT_MIX,
    DEFERRED,
    REJECT_HARD_ICP,
    REJECT_KNOWN_DOMAIN,
    REJECT_KNOWN_NAME,
    REJECT_LOOKALIKE,
    REJECT_THEME_MISMATCH,
    REJECTED,
)
from app.pipeline_v2.common.models import Candidate, RunContext, RunSummary
from app.pipeline_v2.prospecting import client, diagnostics, scoring, store


def _rotation_seed() -> int:
    """Stable rotation seed based on the current ISO week, so each run within a
    week picks the same variant/page combination, but rotates week-over-week."""
    year, week, _ = date.today().isocalendar()
    digest = hashlib.md5(f"{year}-{week}".encode()).hexdigest()[:6]
    return int(digest, 16) % 1000


def _debug(message: str) -> None:
    print(f"[prospecting-v2:debug] {message}")


def _remaining_weekly_capacity(ctx: RunContext) -> int:
    return max(0, ctx.weekly_cap - ctx.weekly_prospect_count)


def _target_daily_emails() -> int:
    return max(0, int(getattr(config, "TARGET_DAILY_EMAILS", 20) or 0))


def _max_search_calls_per_run() -> int:
    return max(0, int(getattr(config, "PROSPECTING_MAX_SEARCH_CALLS_PER_RUN", 20) or 0))


def _is_duplicate_reason(reason: str) -> bool:
    return reason in {REJECT_KNOWN_DOMAIN, REJECT_KNOWN_NAME, "duplicate_same_run"}


_PAGE_BUCKETS: tuple[tuple[str, int, int], ...] = (
    ("0_2", 0, 2),
    ("3_5", 3, 5),
    ("6_12", 6, 12),
    ("13_25", 13, 25),
    ("26_60", 26, 60),
)
_DUPLICATE_HEAVY_THRESHOLD = 0.40
_STRONGLY_SATURATED_THRESHOLD = 0.55
_FORCED_DEEP_EXPLORATION_THRESHOLD = 0.80
_FORCED_DEEP_EXPLORATION_PAGES = (4, 5, 6, 7)


def _page_bucket_for(page: int) -> tuple[str, int, int]:
    page = max(0, int(page or 0))
    for label, start, end in _PAGE_BUCKETS:
        if start <= page <= end:
            return label, start, end
    return _PAGE_BUCKETS[-1]


def _page_seed_int(*parts: object) -> int:
    material = "|".join(str(part) for part in parts)
    digest = hashlib.sha256(material.encode()).hexdigest()[:16]
    return int(digest, 16)


def _page_history_page_keys(stats: dict[str, object] | None) -> set[int]:
    stats = stats or {}
    page_history = dict(stats.get("page_history") or {})
    pages = page_history.get("pages") or {}
    pages_seen = page_history.get("pages_seen") or []
    seen_pages: set[int] = set()
    for key in getattr(pages, "keys", lambda: [])():
        try:
            seen_pages.add(int(key))
        except (TypeError, ValueError):
            continue
    for value in pages_seen:
        try:
            seen_pages.add(int(value))
        except (TypeError, ValueError):
            continue
    return seen_pages


def _current_run_deep_jump_count(page_history_stats: dict[str, object] | None, run_id: str) -> int:
    page_history_stats = page_history_stats or {}
    pages = dict(page_history_stats.get("pages") or {})
    count = 0
    for entry in pages.values():
        if not isinstance(entry, dict):
            continue
        if str(entry.get("last_run_id", "") or "") != str(run_id or ""):
            continue
        if str(entry.get("last_page_decision", "") or "") == "deep_jump":
            count += 1
    return count


def _page_bucket_history(stats: dict[str, object] | None) -> dict[str, dict[str, object]]:
    stats = stats or {}
    bucket_history = dict(stats.get("bucket_history") or {})
    return {str(bucket): dict(entry or {}) for bucket, entry in bucket_history.items()}


def _bucket_pages(start: int, end: int, *, seen_pages: set[int], current_page: int) -> list[int]:
    return [
        page
        for page in range(max(start, current_page + 1), end + 1)
        if page not in seen_pages
    ]


def _deep_bucket_plan(
    *,
    current_page: int,
    duplicate_ratio: float,
    accepted_count: int,
    shortlisted_count: int,
    page_history_stats: dict[str, object] | None,
    bucket_history: dict[str, dict[str, object]] | None,
) -> list[str]:
    page_history_stats = page_history_stats or {}
    bucket_history = bucket_history or {}
    deep_no_result_streak = int(page_history_stats.get("deep_jump_no_result_streak", 0) or 0)
    weak_variant_runs = int(page_history_stats.get("weak_variant_runs", 0) or 0)
    current_bucket_label, _, _ = _page_bucket_for(current_page)
    current_bucket_stats = dict(bucket_history.get(current_bucket_label) or {})
    current_bucket_raw = int(current_bucket_stats.get("raw_results_total", 0) or 0)
    current_bucket_shortlisted = int(current_bucket_stats.get("shortlisted_total", 0) or 0)
    current_bucket_accepted = int(current_bucket_stats.get("accepted_total", 0) or 0)
    current_bucket_duplicate_ratio = (
        (int(current_bucket_stats.get("duplicates_total", 0) or 0) / current_bucket_raw)
        if current_bucket_raw
        else 0.0
    )
    current_bucket_saturated = (
        current_bucket_raw > 0
        and current_bucket_duplicate_ratio >= _STRONGLY_SATURATED_THRESHOLD
        and current_bucket_accepted <= 1
        and current_bucket_shortlisted <= 1
    )

    if duplicate_ratio >= _STRONGLY_SATURATED_THRESHOLD and accepted_count <= 1 and shortlisted_count <= 1:
        if current_page <= 2:
            return ["13_25", "26_60"] if not current_bucket_saturated else ["26_60", "13_25"]
        if current_page <= 5:
            return ["13_25", "26_60"]
        if current_page <= 12:
            return ["26_60"]
        return []

    if duplicate_ratio >= _DUPLICATE_HEAVY_THRESHOLD and accepted_count <= 1 and shortlisted_count <= 1:
        if current_page <= 2:
            if current_bucket_saturated or deep_no_result_streak >= 1 or weak_variant_runs >= 1:
                return ["13_25", "26_60"]
            return ["6_12", "13_25"]
        if current_page <= 5:
            return ["13_25", "26_60"]
        if current_page <= 12:
            return ["26_60"]
        return []

    if current_bucket_saturated and accepted_count <= 1 and shortlisted_count <= 1:
        if current_page <= 5:
            return ["13_25", "26_60"]
        return ["26_60"]

    return []


def _forced_deep_exploration_target(
    *,
    run_id: str,
    profile_name: str,
    query_variant: str,
    current_page: int,
    duplicate_ratio: float,
    raw_results: int,
    accepted_count: int,
    shortlisted_count: int,
    page_history_stats: dict[str, object] | None,
    bucket_history: dict[str, dict[str, object]] | None,
) -> int | None:
    page_history_stats = page_history_stats or {}
    bucket_history = bucket_history or {}
    seen_pages = _page_history_page_keys({"page_history": page_history_stats})
    if _current_run_deep_jump_count(page_history_stats, run_id) >= 2:
        return None
    if current_page < 2 or not {0, 1, 2}.issubset(seen_pages):
        return None

    current_bucket_label, _, _ = _page_bucket_for(current_page)
    current_bucket_stats = dict(bucket_history.get(current_bucket_label) or {})
    current_bucket_raw = int(current_bucket_stats.get("raw_results_total", 0) or 0)
    if current_bucket_raw <= 0:
        return None

    current_bucket_duplicate_ratio = (
        (int(current_bucket_stats.get("duplicates_total", 0) or 0) / current_bucket_raw)
        if current_bucket_raw
        else 0.0
    )
    if current_bucket_duplicate_ratio < _FORCED_DEEP_EXPLORATION_THRESHOLD:
        return None

    pages = dict(page_history_stats.get("pages") or {})
    prior_pages = [
        dict(pages.get(str(page_index)) or {})
        for page_index in (0, 1, 2)
        if isinstance(pages.get(str(page_index)), dict)
    ]
    prior_max_accepted = max((int(entry.get("accepted_total", 0) or 0) for entry in prior_pages), default=0)
    prior_max_shortlisted = max((int(entry.get("shortlisted_total", 0) or 0) for entry in prior_pages), default=0)
    plateau_or_drop = accepted_count <= prior_max_accepted and shortlisted_count <= prior_max_shortlisted
    no_results_or_high_duplicates = raw_results <= 0 or duplicate_ratio >= _FORCED_DEEP_EXPLORATION_THRESHOLD
    if not plateau_or_drop and not no_results_or_high_duplicates:
        return None

    candidates = [
        page
        for page in _FORCED_DEEP_EXPLORATION_PAGES
        if page > current_page and page not in seen_pages
    ]
    if not candidates:
        return None

    seed = _page_seed_int(
        run_id,
        profile_name,
        query_variant,
        current_page,
        duplicate_ratio,
        raw_results,
        accepted_count,
        shortlisted_count,
        current_bucket_duplicate_ratio,
    )
    return candidates[seed % len(candidates)]


def _select_next_page(
    *,
    run_id: str,
    profile_name: str,
    query_variant: str,
    current_page: int,
    duplicate_ratio: float,
    raw_results: int,
    accepted_count: int,
    shortlisted_count: int,
    variant_history: dict[str, object] | None,
) -> dict[str, object]:
    variant_history = variant_history or {}
    page_history = dict(variant_history.get("page_history") or {})
    bucket_history = _page_bucket_history(variant_history)
    seen_pages = _page_history_page_keys(variant_history)
    seen_pages.add(int(current_page))
    current_bucket_label, _, _ = _page_bucket_for(current_page)
    current_bucket_stats = dict(bucket_history.get(current_bucket_label) or {})
    current_bucket_raw = int(current_bucket_stats.get("raw_results_total", 0) or 0)
    current_bucket_duplicate_ratio = (
        (int(current_bucket_stats.get("duplicates_total", 0) or 0) / current_bucket_raw)
        if current_bucket_raw
        else 0.0
    )
    strong_history_saturation = (
        current_bucket_raw > 0
        and current_bucket_duplicate_ratio >= _STRONGLY_SATURATED_THRESHOLD
        and int(current_bucket_stats.get("accepted_total", 0) or 0) == 0
        and int(current_bucket_stats.get("shortlisted_total", 0) or 0) <= 1
    )
    deep_no_result_streak = int(page_history.get("deep_jump_no_result_streak", 0) or 0)
    weak_variant_runs = int(page_history.get("weak_variant_runs", 0) or 0)

    forced_target_page = _forced_deep_exploration_target(
        run_id=run_id,
        profile_name=profile_name,
        query_variant=query_variant,
        current_page=current_page,
        duplicate_ratio=duplicate_ratio,
        raw_results=raw_results,
        accepted_count=accepted_count,
        shortlisted_count=shortlisted_count,
        page_history_stats=page_history,
        bucket_history=bucket_history,
    )
    if forced_target_page is not None:
        return {
            "profile_name": profile_name,
            "query_variant": query_variant,
            "current_page": current_page,
            "decision": "deep_jump",
            "target_page": forced_target_page,
            "bucket": _page_bucket_for(forced_target_page)[0],
            "reason": "forced_deep_exploration",
            "duplicate_ratio": duplicate_ratio,
            "raw_results": raw_results,
            "accepted_count": accepted_count,
            "shortlisted_count": shortlisted_count,
            "pages_seen": sorted(seen_pages),
            "current_page_was_deep_jump": bool(
                int((page_history.get("last_page_plan") or {}).get("target_page", -1) or -1) == int(current_page)
                and str((page_history.get("last_page_plan") or {}).get("decision", "")) == "deep_jump"
            ),
            "deep_exploration_triggered": True,
            "deep_exploration_page_selected": forced_target_page,
            "deep_exploration_result_quality": {
                "raw_results": raw_results,
                "duplicates": int(max(0, raw_results - accepted_count - shortlisted_count)) if raw_results > 0 else 0,
                "duplicate_ratio": duplicate_ratio,
                "accepted": accepted_count,
                "shortlisted": shortlisted_count,
            },
        }

    if raw_results <= 0 and duplicate_ratio < _DUPLICATE_HEAVY_THRESHOLD:
        decision = "stop"
        reason = "weak_low_result_volume"
        if deep_no_result_streak >= 2 or weak_variant_runs >= 1:
            reason = "query_variant_deep_stop"
        return {
            "profile_name": profile_name,
            "query_variant": query_variant,
            "current_page": current_page,
            "decision": decision,
            "target_page": None,
            "bucket": current_bucket_label,
            "reason": reason,
            "duplicate_ratio": duplicate_ratio,
            "raw_results": raw_results,
            "accepted_count": accepted_count,
            "shortlisted_count": shortlisted_count,
            "pages_seen": sorted(seen_pages),
            "current_page_was_deep_jump": bool(
                int((page_history.get("last_page_plan") or {}).get("target_page", -1) or -1) == int(current_page)
                and str((page_history.get("last_page_plan") or {}).get("decision", "")) == "deep_jump"
            ),
        }

    if raw_results > 0 and (accepted_count > 0 or shortlisted_count > 0) and duplicate_ratio < _STRONGLY_SATURATED_THRESHOLD:
        target_page = current_page + 1
        while target_page in seen_pages and target_page <= 60:
            target_page += 1
        if target_page <= 60:
            return {
                "profile_name": profile_name,
                "query_variant": query_variant,
                "current_page": current_page,
                "decision": "sequential",
                "target_page": target_page,
                "bucket": _page_bucket_for(target_page)[0],
                "reason": "healthy_local_exploration",
                "duplicate_ratio": duplicate_ratio,
                "raw_results": raw_results,
                "accepted_count": accepted_count,
                "shortlisted_count": shortlisted_count,
                "pages_seen": sorted(seen_pages),
                "current_page_was_deep_jump": bool(
                    int((page_history.get("last_page_plan") or {}).get("target_page", -1) or -1) == int(current_page)
                    and str((page_history.get("last_page_plan") or {}).get("decision", "")) == "deep_jump"
                ),
            }

    deep_buckets = _deep_bucket_plan(
        current_page=current_page,
        duplicate_ratio=duplicate_ratio,
        accepted_count=accepted_count,
        shortlisted_count=shortlisted_count,
        page_history_stats=page_history,
        bucket_history=bucket_history,
    )
    if deep_buckets:
        seed = _page_seed_int(run_id, profile_name, query_variant, current_page, duplicate_ratio, raw_results, accepted_count, shortlisted_count)
        bucket_offset = seed % len(deep_buckets)
        ordered_buckets = deep_buckets[bucket_offset:] + deep_buckets[:bucket_offset]
        for bucket_label in ordered_buckets:
            for label, start, end in _PAGE_BUCKETS:
                if label != bucket_label:
                    continue
                candidates = _bucket_pages(start, end, seen_pages=seen_pages, current_page=current_page)
                bucket_stats = dict(bucket_history.get(bucket_label) or {})
                bucket_raw = int(bucket_stats.get("raw_results_total", 0) or 0)
                bucket_duplicates = int(bucket_stats.get("duplicates_total", 0) or 0)
                bucket_shortlisted = int(bucket_stats.get("shortlisted_total", 0) or 0)
                bucket_accepted = int(bucket_stats.get("accepted_total", 0) or 0)
                bucket_duplicate_ratio = (bucket_duplicates / bucket_raw) if bucket_raw else 0.0
                if bucket_raw > 0 and bucket_duplicates >= bucket_raw and bucket_accepted <= 0 and bucket_shortlisted <= 0:
                    continue
                if not candidates:
                    continue
                if _current_run_deep_jump_count(page_history, run_id) >= 2:
                    continue
                index = seed % len(candidates)
                target_page = candidates[index]
                reason = "duplicate_heavy_low_accept" if duplicate_ratio >= _DUPLICATE_HEAVY_THRESHOLD else "saturated_history_deep_jump"
                if current_bucket_raw > 0 and current_bucket_duplicate_ratio >= _STRONGLY_SATURATED_THRESHOLD:
                    reason = "duplicate_heavy_low_accept"
                return {
                    "profile_name": profile_name,
                    "query_variant": query_variant,
                    "current_page": current_page,
                    "decision": "deep_jump",
                    "target_page": target_page,
                    "bucket": bucket_label,
                    "reason": reason,
                    "duplicate_ratio": duplicate_ratio,
                    "raw_results": raw_results,
                    "accepted_count": accepted_count,
                    "shortlisted_count": shortlisted_count,
                    "pages_seen": sorted(seen_pages),
                    "current_page_was_deep_jump": bool(
                        int((page_history.get("last_page_plan") or {}).get("target_page", -1) or -1) == int(current_page)
                        and str((page_history.get("last_page_plan") or {}).get("decision", "")) == "deep_jump"
                    ),
                    "bucket_duplicate_ratio": bucket_duplicate_ratio,
                }

    decision = "stop"
    reason = "query_variant_deep_stop" if deep_no_result_streak >= 2 else "saturated_empty_range"
    return {
        "profile_name": profile_name,
        "query_variant": query_variant,
        "current_page": current_page,
        "decision": decision,
        "target_page": None,
        "bucket": current_bucket_label,
        "reason": reason,
        "duplicate_ratio": duplicate_ratio,
        "raw_results": raw_results,
        "accepted_count": accepted_count,
        "shortlisted_count": shortlisted_count,
        "pages_seen": sorted(seen_pages),
        "current_page_was_deep_jump": bool(
            int((page_history.get("last_page_plan") or {}).get("target_page", -1) or -1) == int(current_page)
            and str((page_history.get("last_page_plan") or {}).get("decision", "")) == "deep_jump"
        ),
    }


def _log_prospecting_stop(reason: str, **fields: object) -> None:
    parts = [f"{key}={value}" for key, value in fields.items()]
    detail = " ".join(parts)
    if detail:
        print(f"[prospecting] {reason} {detail}")
    else:
        print(f"[prospecting] {reason}")


def _signal_ready_inventory() -> dict[str, int]:
    inventory = store.get_signal_ready_inventory()
    return {
        "raw_signal_ready_count": int(inventory.get("raw_signal_ready_count", 0) or 0),
        "signal_ready_with_email_count": int(inventory.get("signal_ready_with_email_count", 0) or 0),
        "signal_ready_with_sent_email_count": int(
            inventory.get("signal_ready_with_sent_email_count", 0) or 0
        ),
        "actionable_unsent_count": int(inventory.get("actionable_unsent_count", 0) or 0),
    }


def _log_signal_ready_inventory(inventory: dict[str, int], *, target: int | None = None) -> None:
    parts = [
        f"raw_signal_ready_count={inventory['raw_signal_ready_count']}",
        f"signal_ready_with_email_count={inventory['signal_ready_with_email_count']}",
        f"signal_ready_with_sent_email_count={inventory['signal_ready_with_sent_email_count']}",
        f"actionable_unsent_count={inventory['actionable_unsent_count']}",
    ]
    if target is not None:
        parts.append(f"target={target}")
    print(f"[prospecting] {' '.join(parts)}")


def _log_signal_ready_target_summary(inventory: dict[str, int], *, target: int) -> None:
    print(
        "[prospecting] "
        f"actionable_unsent_leads={inventory['actionable_unsent_count']} "
        f"raw_signal_ready={inventory['raw_signal_ready_count']} "
        f"sent_already={inventory['signal_ready_with_sent_email_count']} "
        f"target={target}"
    )


def _query_state_key(query_variant: str, page: object) -> tuple[str, int] | None:
    query_variant = str(query_variant or "").strip()
    if not query_variant:
        return None
    try:
        page_num = int(page)
    except (TypeError, ValueError):
        return None
    return query_variant, page_num


def _log_legacy_paging_fields(profile: dict) -> None:
    if "page_window" in profile or "page_strategy" in profile:
        print(
            f"[prospecting] legacy_page_window_detected profile={profile.get('name', '')} ignored=true"
        )


def _log_country_skip(company_name: str, country: str) -> None:
    print(
        f"[filter] skipped_country company={company_name or 'unknown'} "
        f"country={country or 'unknown'} mode={config.OUTREACH_MODE}"
    )


def _backlog_reuse_budget(
    *,
    enrich_budget: int,
    current_run_enriched: int,
    current_run_accepted: int,
    current_run_shortlisted: int,
) -> tuple[int, bool]:
    """Reduce backlog reuse when the current run is still weak."""
    base_budget = max(0, int(enrich_budget) - int(current_run_enriched))
    if base_budget <= 0:
        return 0, False

    accepted_floor = max(2, int(round(enrich_budget * 0.25)))
    shortlist_floor = max(3, int(round(enrich_budget * 0.5)))
    current_run_is_weak = (
        int(current_run_accepted) < accepted_floor
        and int(current_run_shortlisted) < shortlist_floor
    )
    if not current_run_is_weak:
        return base_budget, False

    capped_budget = max(1, min(base_budget, max(1, int(round(enrich_budget * 0.25)))))
    return capped_budget, capped_budget < base_budget


def _profile_country_scope(profile: dict) -> tuple[str, ...]:
    countries = profile.get("countries") or profile.get("country_codes") or profile.get("country_scope") or ()
    if isinstance(countries, str):
        countries = (countries,)
    normalized = tuple(
        str(country).strip().upper()
        for country in countries
        if str(country).strip()
    )
    if normalized:
        return normalized

    profile_name = str(profile.get("name", "")).strip().lower()
    if profile_name.startswith("nl_"):
        return ("NL",)
    if profile_name.startswith("dach_"):
        return ("DE", "AT", "CH")
    if profile_name.startswith("nordics_"):
        return ("NO", "DK", "SE", "FI", "IS")
    return ()


def _profile_filter_reason(profile: dict, active_countries: tuple[str, ...] | None) -> str:
    if active_countries is None:
        return ""

    profile_countries = _profile_country_scope(profile)
    if not profile_countries:
        return ""

    active_set = {str(country).strip().upper() for country in active_countries if str(country).strip()}
    if active_set and not set(profile_countries).issubset(active_set):
        return f"country_scope={'|'.join(profile_countries)}"
    return ""


def _filter_profiles_for_active_countries(
    profiles: list[dict],
    active_countries: tuple[str, ...] | None,
) -> tuple[list[dict], list[tuple[dict, str]]]:
    if active_countries is None:
        return list(profiles), []

    selected: list[dict] = []
    excluded: list[tuple[dict, str]] = []
    for profile in profiles:
        reason = _profile_filter_reason(profile, active_countries)
        if reason:
            excluded.append((profile, reason))
            continue
        selected.append(profile)
    return selected, excluded


def _query_variant_performance_score(stats: dict[str, object]) -> float:
    """Small, explainable score: accepted counts more than shortlisted."""
    times_run = max(1, int(stats.get("times_run", 0) or 0))
    accepted_total = int(stats.get("accepted_total", 0) or 0)
    shortlisted_total = int(stats.get("shortlisted_total", 0) or 0)
    return (accepted_total * 3.0 + shortlisted_total) / times_run


def _query_variant_has_historical_strength(stats: dict[str, object]) -> bool:
    """Return True when prior runs show enough yield to keep exploring."""
    accepted_total = int(stats.get("accepted_total", 0) or 0)
    shortlisted_total = int(stats.get("shortlisted_total", 0) or 0)
    score = _query_variant_performance_score(stats)
    return accepted_total > 0 or shortlisted_total >= 2 or score >= 1.0


def _query_variant_suppression_reason(stats: dict[str, object]) -> str:
    """Return a suppression reason once there is enough evidence to demote a variant."""
    times_run = int(stats.get("times_run", 0) or 0)
    page_history = dict(stats.get("page_history") or {})
    deep_jump_no_result_streak = int(page_history.get("deep_jump_no_result_streak", 0) or 0)
    weak_variant_runs = int(page_history.get("weak_variant_runs", 0) or 0)
    if deep_jump_no_result_streak >= 2 and times_run >= 2:
        return "query_variant_deep_stop"
    if times_run < 3:
        return ""

    raw_results_total = int(stats.get("raw_results_total", 0) or 0)
    shortlisted_total = int(stats.get("shortlisted_total", 0) or 0)
    accepted_total = int(stats.get("accepted_total", 0) or 0)
    duplicates_total = int(stats.get("duplicates_total", 0) or 0)
    score = _query_variant_performance_score(stats)
    duplicate_ratio = (duplicates_total / raw_results_total) if raw_results_total else 0.0

    if raw_results_total <= 0:
        return "zero_raw_results_after_3_runs"
    if accepted_total <= 0 and shortlisted_total <= 0 and duplicate_ratio >= 1.0:
        return "all_duplicates_no_acceptance"
    if accepted_total <= 0 and shortlisted_total <= 0 and weak_variant_runs >= 2:
        return "weak_low_result_volume"
    if accepted_total <= 0 and score <= 0.25:
        return "low_score_after_3_runs"
    return ""


def _current_run_weak_variant_decision(
    stats: dict[str, object],
    *,
    current_run_weak_count: int,
) -> tuple[bool, str]:
    """Return whether a weak current-run signal should suppress a variant."""
    if current_run_weak_count <= 0:
        return False, ""
    if current_run_weak_count >= 2:
        return True, "suppressed_due_to_repeat_weakness"
    if _query_variant_has_historical_strength(stats):
        return False, "retained_due_to_historical_strength"
    return True, "suppressed_due_to_single_weakness"


def _format_query_variant_stats(stats: dict[str, object]) -> str:
    page_history = dict(stats.get("page_history") or {})
    bucket_history = dict(stats.get("bucket_history") or {})
    pages_seen = page_history.get("pages_seen") or []
    bucket_labels = [
        f"{bucket}:runs={int(bucket_stats.get('runs', 0) or 0)} raw={int(bucket_stats.get('raw_results_total', 0) or 0)}"
        for bucket, bucket_stats in sorted(bucket_history.items())
        if int(bucket_stats.get("runs", 0) or 0) > 0
    ]
    history_bits = []
    if pages_seen:
        history_bits.append(f"pages={','.join(str(page) for page in pages_seen)}")
    if bucket_labels:
        history_bits.append(f"buckets={'|'.join(bucket_labels)}")
    history_detail = f" {' '.join(history_bits)}" if history_bits else ""
    return (
        f"score={_query_variant_performance_score(stats):.2f} "
        f"runs={int(stats.get('times_run', 0) or 0)} "
        f"accepted={int(stats.get('accepted_total', 0) or 0)} "
        f"shortlisted={int(stats.get('shortlisted_total', 0) or 0)} "
        f"raw={int(stats.get('raw_results_total', 0) or 0)}"
        f"{history_detail}"
    )


def _rank_query_variants(
    profile: dict,
    rotation_seed: int,
    *,
    variants_per_run_override: int | None = None,
    variant_history: dict[str, dict[str, object]] | None = None,
    suppressed_variants: set[str] | None = None,
) -> tuple[list[tuple[dict, int]], dict[str, object]]:
    variants = list(company_search_filters.profile_query_variants(profile))
    variants_per_run = max(
        0,
        int(
            variants_per_run_override
            if variants_per_run_override is not None
            else profile.get("query_variants_per_run", 2)
            or 0
        ),
    )

    variant_history = variant_history or {}
    suppressed_variants = {
        str(label).strip()
        for label in (suppressed_variants or set())
        if str(label).strip()
    }
    annotated: list[dict[str, object]] = []
    for offset, variant in enumerate(variants):
        query_variant = str(variant.get("label", "")).strip()
        stats = dict(variant_history.get(query_variant) or {
            "query_variant": query_variant,
            "times_run": 0,
            "raw_results_total": 0,
            "shortlisted_total": 0,
            "accepted_total": 0,
            "duplicates_total": 0,
            "page_history": {},
            "bucket_history": {},
            "last_seen_run_id": "",
            "last_seen_at": "",
        })
        score = _query_variant_performance_score(stats)
        historical_suppression_reason = _query_variant_suppression_reason(stats)
        current_run_suppression_reason = (
            "current_run_weak_variant" if query_variant in suppressed_variants else ""
        )
        suppression_reason = historical_suppression_reason or current_run_suppression_reason
        annotated.append(
            {
                "variant": variant,
                "query_variant": query_variant,
                "stats": stats,
                "score": score,
                "suppression_reason": suppression_reason,
                "historical_suppression_reason": historical_suppression_reason,
                "current_run_suppression_reason": current_run_suppression_reason,
                "rotation_rank": (rotation_seed + offset) % max(len(variants), 1),
            }
        )

    eligible = [item for item in annotated if not item["suppression_reason"]]
    suppressed = [item for item in annotated if item["suppression_reason"]]
    eligible.sort(
        key=lambda item: (
            -float(item["score"]),
            -int(item["stats"].get("accepted_total", 0) or 0),
            -int(item["stats"].get("shortlisted_total", 0) or 0),
            -int(item["stats"].get("times_run", 0) or 0),
            int(item["rotation_rank"]),
            str(item["query_variant"]),
        )
    )

    exploration_candidates = [
        item
        for item in eligible
        if int(item["stats"].get("times_run", 0) or 0) < 2
    ]
    exploration_slot = 1 if variants_per_run > 1 and len(exploration_candidates) > 0 and len(eligible) > 1 else 0
    primary_slots = max(0, variants_per_run - exploration_slot)

    selected_items: list[dict[str, object]] = eligible[:primary_slots]
    if exploration_slot:
        remaining = [item for item in eligible if item not in selected_items]
        remaining.sort(
            key=lambda item: (
                int(item["stats"].get("times_run", 0) or 0),
                -float(item["score"]),
                int(item["rotation_rank"]),
                str(item["query_variant"]),
            )
        )
        if remaining:
            selected_items.append(remaining[0])

    if len(selected_items) < variants_per_run:
        remaining = [item for item in eligible if item not in selected_items]
        for item in remaining:
            selected_items.append(item)
            if len(selected_items) >= variants_per_run:
                break

    if not selected_items and annotated and variants_per_run > 0:
        fallback = sorted(
            annotated,
            key=lambda item: (
                -float(item["score"]),
                -int(item["stats"].get("accepted_total", 0) or 0),
                -int(item["stats"].get("shortlisted_total", 0) or 0),
                int(item["rotation_rank"]),
                str(item["query_variant"]),
            ),
        )[0]
        selected_items = [fallback]

    selected_labels = [str(item["query_variant"]) for item in selected_items]
    suppressed_labels = [str(item["query_variant"]) for item in suppressed]
    suppressed_reasons = [str(item["suppression_reason"]) for item in suppressed]
    score_details = [
        f"{item['query_variant']}:{_format_query_variant_stats(item['stats'])}"
        for item in sorted(
            annotated,
            key=lambda item: (
                -float(item["score"]),
                str(item["query_variant"]),
            ),
        )
    ]
    suppressed_details = [
        f"{item['query_variant']}:{item['suppression_reason']}:{_format_query_variant_stats(item['stats'])}"
        for item in suppressed
    ]
    selection_debug = {
        "profile_name": profile.get("name", ""),
        "selected": selected_labels,
        "suppressed": suppressed_labels,
        "suppressed_reasons": suppressed_reasons,
        "score_details": score_details,
        "suppressed_details": suppressed_details,
        "selection_details": [
            {
                "query_variant": str(item["query_variant"]),
                "score": float(item["score"]),
                "suppression_reason": str(item["suppression_reason"]),
                "times_run": int(item["stats"].get("times_run", 0) or 0),
                "raw_results_total": int(item["stats"].get("raw_results_total", 0) or 0),
                "shortlisted_total": int(item["stats"].get("shortlisted_total", 0) or 0),
                "accepted_total": int(item["stats"].get("accepted_total", 0) or 0),
                "duplicates_total": int(item["stats"].get("duplicates_total", 0) or 0),
            }
            for item in annotated
        ],
    }
    return [(item["variant"], store.get_cursor(str(item["query_variant"]))) for item in selected_items], selection_debug


def _planned_queries(
    profile: dict,
    rotation_seed: int,
    *,
    variants_per_run_override: int | None = None,
    suppressed_variants: set[str] | None = None,
    variant_history: dict[str, dict[str, object]] | None = None,
    selection_events: list[dict[str, object]] | None = None,
) -> list[tuple[dict, int]]:
    planned, selection_debug = _rank_query_variants(
        profile,
        rotation_seed,
        variants_per_run_override=variants_per_run_override,
        variant_history=variant_history,
        suppressed_variants=suppressed_variants,
    )

    if selection_events is not None:
        selection_events.append(selection_debug)

    if selection_debug["score_details"]:
        _debug(
            f"query_variant_scores profile={selection_debug['profile_name']} "
            f"scores={selection_debug['score_details']}"
        )
    _debug(
        f"query_variant_selection profile={selection_debug['profile_name']} "
        f"selected={selection_debug['selected']} "
        f"suppressed={selection_debug['suppressed']} "
        f"suppressed_reasons={selection_debug['suppressed_reasons']}"
    )
    if selection_debug["suppressed_details"]:
        _debug(
            f"query_variant_suppressed profile={selection_debug['profile_name']} "
            f"details={selection_debug['suppressed_details']}"
        )
    return planned


def _aggregate_query_variant_metrics(
    query_states: dict[tuple[str, int], dict[str, object]]
) -> list[dict[str, object]]:
    aggregated: dict[str, dict[str, object]] = {}
    for state in query_states.values():
        query_variant = str(state.get("query_variant", "")).strip()
        if not query_variant:
            continue
        entry = aggregated.setdefault(
            query_variant,
            {
                "query_variant": query_variant,
                "pages": set(),
                "raw_results": 0,
                "duplicates": 0,
                "shortlisted": 0,
                "accepted": 0,
            },
        )
        entry["pages"].add(int(state.get("page", 0) or 0))
        entry["raw_results"] += int(state.get("raw_results", 0) or 0)
        entry["duplicates"] += int(state.get("duplicates", 0) or 0)
        entry["shortlisted"] += int(state.get("shortlisted", 0) or 0)
        entry["accepted"] += int(state.get("accepted", 0) or 0)

    aggregated_rows: list[dict[str, object]] = []
    for entry in aggregated.values():
        aggregated_rows.append(
            {
                "query_variant": entry["query_variant"],
                "pages": sorted(entry["pages"]),
                "raw_results": int(entry["raw_results"] or 0),
                "duplicates": int(entry["duplicates"] or 0),
                "shortlisted": int(entry["shortlisted"] or 0),
                "accepted": int(entry["accepted"] or 0),
            }
        )

    aggregated_rows.sort(
        key=lambda row: (
            int(row["accepted"]),
            int(row["shortlisted"]),
            int(row["raw_results"]),
            str(row["query_variant"]),
        )
    )
    return aggregated_rows


def _aggregate_query_variant_health(query_states: dict[tuple[str, int], dict[str, object]]) -> list[dict[str, object]]:
    aggregated_rows = _aggregate_query_variant_metrics(query_states)
    weak_rows: list[dict[str, object]] = []
    for entry in aggregated_rows:
        raw_results = int(entry["raw_results"] or 0)
        duplicates = int(entry["duplicates"] or 0)
        shortlisted = int(entry["shortlisted"] or 0)
        accepted = int(entry["accepted"] or 0)
        duplicate_ratio = (duplicates / raw_results) if raw_results else 0.0
        weak_reasons: list[str] = []
        if raw_results <= 2:
            weak_reasons.append("low_result_volume")
        if duplicate_ratio == 1.0:
            weak_reasons.append("all_duplicates")
        if duplicate_ratio >= 0.5 and accepted == 0:
            weak_reasons.append("high_duplicates_no_acceptance")
        if not weak_reasons:
            continue
        weak_rows.append(
            {
                "query_variant": entry["query_variant"],
                "pages": sorted(entry["pages"]),
                "raw_results": raw_results,
                "duplicates": duplicates,
                "duplicate_ratio": duplicate_ratio,
                "shortlisted": shortlisted,
                "accepted": accepted,
                "weak_reasons": tuple(dict.fromkeys(weak_reasons)),
            }
        )

    weak_rows.sort(
        key=lambda row: (
            int(row["accepted"]),
            int(row["shortlisted"]),
            int(row["raw_results"]),
            str(row["query_variant"]),
        )
    )
    return weak_rows


def _log_weak_query_variants(
    query_states: dict[tuple[str, int], dict[str, object]],
    *,
    variant_history: dict[str, dict[str, object]] | None = None,
) -> list[str]:
    weak_rows = _aggregate_query_variant_health(query_states)
    if not weak_rows:
        print("[prospecting-v2:summary] weak query variants: none")
        return []

    print("[prospecting-v2:summary] weak query variants:")
    weak_variants: list[str] = []
    for row in weak_rows:
        query_variant = str(row["query_variant"])
        weak_variants.append(query_variant)
        history_stats = dict(variant_history.get(query_variant) or {}) if variant_history else {}
        history_detail = ""
        if history_stats:
            history_detail = (
                f" history_score={_query_variant_performance_score(history_stats):.2f}"
                f" history_runs={int(history_stats.get('times_run', 0) or 0)}"
                f" history_accepted={int(history_stats.get('accepted_total', 0) or 0)}"
            )
        pages = ",".join(str(page) for page in row["pages"])
        reasons = ",".join(str(reason) for reason in row["weak_reasons"])
        print(
            f"  - {query_variant}: pages={pages} raw_results={row['raw_results']} "
            f"duplicates={row['duplicates']} duplicate_ratio={row['duplicate_ratio']:.2f} "
            f"shortlisted={row['shortlisted']} accepted={row['accepted']} reasons={reasons}"
            f"{history_detail}"
        )
    return weak_variants


def _log_query_variant_selection_summary(selection_events: list[dict[str, object]]) -> None:
    if not selection_events:
        print("[prospecting-v2:summary] query variant selection: none")
        return

    selected_rows: dict[str, dict[str, object]] = {}
    suppressed_rows: dict[str, dict[str, object]] = {}
    for event in selection_events:
        for detail in event.get("selection_details", []):
            query_variant = str(detail.get("query_variant", "")).strip()
            if not query_variant:
                continue
            if int(detail.get("times_run", 0) or 0) <= 0:
                continue
            existing = selected_rows.get(query_variant)
            if existing is None or float(detail.get("score", 0.0) or 0.0) > float(existing.get("score", 0.0) or 0.0):
                selected_rows[query_variant] = dict(detail)
        for detail in event.get("suppressed_details", []):
            parts = str(detail).split(":", 2)
            query_variant = parts[0].strip() if parts else ""
            if not query_variant or query_variant in suppressed_rows:
                continue
            suppressed_rows[query_variant] = {
                "query_variant": query_variant,
                "suppression_reason": parts[1].strip() if len(parts) > 1 else "",
                "stats": parts[2].strip() if len(parts) > 2 else "",
            }

    top_rows = sorted(
        selected_rows.values(),
        key=lambda detail: (
            -float(detail.get("score", 0.0) or 0.0),
            -int(detail.get("accepted_total", 0) or 0),
            -int(detail.get("shortlisted_total", 0) or 0),
            -int(detail.get("times_run", 0) or 0),
            str(detail.get("query_variant", "")),
        ),
    )[:3]

    if top_rows:
        formatted_top = [
            (
                f"{detail['query_variant']} score={float(detail.get('score', 0.0) or 0.0):.2f} "
                f"runs={int(detail.get('times_run', 0) or 0)} "
                f"accepted={int(detail.get('accepted_total', 0) or 0)} "
                f"shortlisted={int(detail.get('shortlisted_total', 0) or 0)} "
                f"raw={int(detail.get('raw_results_total', 0) or 0)}"
            )
            for detail in top_rows
        ]
        print(f"[prospecting-v2:summary] top-performing query variants: {formatted_top}")
    else:
        print("[prospecting-v2:summary] top-performing query variants: none")

    if suppressed_rows:
        formatted_suppressed = [
            f"{detail['query_variant']} reason={detail['suppression_reason']} stats={detail['stats']}"
            for detail in suppressed_rows.values()
        ]
        print(
            f"[prospecting-v2:summary] suppressed query variants this run: {formatted_suppressed}"
        )
    else:
        print("[prospecting-v2:summary] suppressed query variants this run: none")


def _format_bucket_history(bucket_history: dict[str, dict[str, object]]) -> list[str]:
    formatted: list[str] = []
    for bucket_label, stats in sorted(bucket_history.items()):
        runs = int(stats.get("runs", 0) or 0)
        if runs <= 0:
            continue
        raw_results = int(stats.get("raw_results_total", 0) or 0)
        duplicates = int(stats.get("duplicates_total", 0) or 0)
        shortlisted = int(stats.get("shortlisted_total", 0) or 0)
        accepted = int(stats.get("accepted_total", 0) or 0)
        no_results = int(stats.get("no_result_count", 0) or 0)
        duplicate_ratio = (duplicates / raw_results) if raw_results else 0.0
        formatted.append(
            f"{bucket_label}:runs={runs} raw={raw_results} dup={duplicates} "
            f"dup_ratio={duplicate_ratio:.2f} short={shortlisted} accepted={accepted} no_results={no_results}"
        )
    return formatted


def _log_page_strategy_summary(
    page_strategy_events: list[dict[str, object]],
    *,
    variant_history: dict[str, dict[str, object]],
) -> None:
    if not page_strategy_events:
        print("[prospecting-v2:summary] deep page stops: none")
        return

    stop_count = sum(1 for event in page_strategy_events if str(event.get("decision", "")) in {"stop", "suppress"})
    deep_jump_count = sum(1 for event in page_strategy_events if str(event.get("decision", "")) == "deep_jump")
    sequential_count = sum(1 for event in page_strategy_events if str(event.get("decision", "")) == "sequential")
    print(
        f"[prospecting-v2:summary] deep page stops: {stop_count} "
        f"deep_jumps={deep_jump_count} sequential={sequential_count}"
    )

    for query_variant, stats in sorted(variant_history.items()):
        page_history = dict(stats.get("page_history") or {})
        bucket_history = dict(stats.get("bucket_history") or {})
        if not page_history.get("pages") and not bucket_history:
            continue
        pages_seen = page_history.get("pages_seen") or []
        bucket_parts = _format_bucket_history(bucket_history)
        bucket_text = " | ".join(bucket_parts) if bucket_parts else "none"
        print(
            f"[prospecting-v2:summary] page_bucket_performance query_variant={query_variant} "
            f"pages={','.join(str(page) for page in pages_seen) if pages_seen else 'none'} "
            f"deep_no_result_streak={int(page_history.get('deep_jump_no_result_streak', 0) or 0)} "
            f"weak_runs={int(page_history.get('weak_variant_runs', 0) or 0)} "
            f"buckets={bucket_text}"
        )


# ── per-profile step ──────────────────────────────────────────────────────────

def _run_profile(
    profile: dict,
    ctx: RunContext,
    api_key: str,
    rotation_seed: int,
    summary: RunSummary,
    seen_dedup_keys: set[str],
    query_states: dict[tuple[str, int], dict[str, object]],
    search_state: dict[str, object],
    *,
    variants_per_run_override: int | None = None,
    suppressed_variants: set[str] | None = None,
    variant_history: dict[str, dict[str, object]] | None = None,
    selection_events: list[dict[str, object]] | None = None,
) -> list[tuple[Candidate, dict, dict]]:
    """Search, normalize, prefilter, shortlist, enrich, and score one profile.

    Returns a list of (Candidate, raw_search_dict) pairs for all candidates
    that passed normalization — each Candidate has its decision set.
    raw_search_dict is retained so callers can write it to the backlog.
    """
    profile_name = profile.get("name", "")
    enrich_budget = profile.get("max_enrich_candidates", 5)
    search_mode = company_search_filters.profile_search_mode(profile)
    normalized_filters = company_search_filters.normalize_company_search_filters(profile, api_key=api_key)
    applied_filters = company_search_filters.summarize_applied_filters(profile, normalized=normalized_filters)
    request_skip_reason = company_search_filters.profile_search_skip_reason(
        profile,
        api_key=api_key,
        normalized=normalized_filters,
    )
    if request_skip_reason:
        _debug(
            f"profile={profile_name} search_mode={search_mode} "
            f"filters={applied_filters} "
            f"size_resolution={'|'.join(normalized_filters.size_resolution_summary) if normalized_filters.size_resolution_summary else 'none'} "
            f"location_resolution={'|'.join(normalized_filters.location_resolution_summary) if normalized_filters.location_resolution_summary else 'none'} "
            f"industry_resolution={'|'.join(normalized_filters.industry_resolution_summary) if normalized_filters.industry_resolution_summary else 'none'} "
            f"industry_resolution_succeeded={str(not bool(normalized_filters.unresolved_main_industry_labels)).lower()} emitted=none "
            f"skip_reason={request_skip_reason}"
        )
        _debug(f"profile={profile_name} queries_planned=0 skip_reason={request_skip_reason}")
        return []
    profile_variants = company_search_filters.profile_query_variants(profile)
    _debug(
        f"profile={profile_name} search_mode={search_mode} "
        f"filters={applied_filters}"
    )
    planned_queries = _planned_queries(
        profile,
        rotation_seed,
        variants_per_run_override=variants_per_run_override,
        suppressed_variants=suppressed_variants,
        variant_history=variant_history,
        selection_events=selection_events,
    )
    if not profile_variants:
        _debug(f"profile={profile_name} queries_planned=0 skip_reason=no_query_variants")
        return []
    if not planned_queries:
        _debug(f"profile={profile_name} queries_planned=0 skip_reason=no_queries_planned")
        return []

    _debug(
        f"profile={profile_name} queries_planned={len(planned_queries)} "
        f"plan={[(variant.get('label', ''), page, variant.get('search_text', '')) for variant, page in planned_queries]}"
    )

    # ── search ────────────────────────────────────────────────────────────────
    all_raw: list[tuple[dict, dict, int, str, tuple[str, int]]] = []
    request_id = ""

    for variant, page in planned_queries:
        if int(search_state.get("stopped", 0) or 0):
            break
        signal_ready_inventory = _signal_ready_inventory()
        actionable_unsent_count = signal_ready_inventory["actionable_unsent_count"]
        target_daily_emails = _target_daily_emails()
        if target_daily_emails > 0 and actionable_unsent_count >= target_daily_emails:
            search_state["stopped"] = 1
            search_state["stop_reason"] = "stopped_due_to_target"
            search_state["stop_target"] = target_daily_emails
            search_state["stop_current"] = actionable_unsent_count
            _log_signal_ready_inventory(signal_ready_inventory, target=target_daily_emails)
            _log_signal_ready_target_summary(signal_ready_inventory, target=target_daily_emails)
            _log_prospecting_stop(
                "stopped_due_to_target",
                target=target_daily_emails,
                current=actionable_unsent_count,
                **signal_ready_inventory,
            )
            break
        max_search_calls = _max_search_calls_per_run()
        if max_search_calls > 0 and int(search_state.get("search_calls_used", 0) or 0) >= max_search_calls:
            search_state["stopped"] = 1
            search_state["stop_reason"] = "stopped_due_to_search_cap"
            search_state["stop_search_calls"] = max_search_calls
            _log_prospecting_stop("stopped_due_to_search_cap", used=max_search_calls)
            break
        query_variant = str(variant.get("label", "")).strip()
        query_key = _query_state_key(query_variant, page)
        if query_key is None:
            continue
        state = query_states.setdefault(
            query_key,
            {
                "profile_name": profile_name,
                "query_variant": query_variant,
                "page": page,
                "raw_results": 0,
                "duplicates": 0,
                "accepted": 0,
                "shortlisted": 0,
                "search_success": False,
                "search_error": "",
            },
        )
        result = client.search(profile, variant, page, api_key=api_key)
        search_state["search_calls_used"] = int(search_state.get("search_calls_used", 0) or 0) + 1
        if result.error:
            state["search_error"] = result.error
            summary.errors.append(f"{profile_name}/{variant.get('label', '')}: {result.error}")
            if result.error in {
                "lusha_daily_prospecting_cap_exceeded",
                "lusha_total_credits_exhausted",
            }:
                search_state["stopped"] = 1
                search_state["stop_reason"] = "stopped_due_to_credit_cap"
                break
            continue

        state["search_success"] = True
        state["raw_results"] = len(result.companies)
        summary.searched += len(result.companies)
        if result.request_id and not request_id:
            request_id = result.request_id
        if result.request_id:
            state["request_id"] = result.request_id
        for raw in result.companies:
            all_raw.append((raw, variant, page, result.request_id or request_id, query_key))

    if not all_raw:
        _debug(f"profile={profile_name} skip_reason=no_raw_companies_from_search")

    # ── normalize ─────────────────────────────────────────────────────────────
    candidates_with_raw: list[tuple[Candidate, dict, dict]] = []

    for raw, variant, page, search_request_id, query_key in all_raw:
        query_state = query_states.setdefault(
            query_key,
            {
                "profile_name": profile_name,
                "query_variant": str(variant.get("label", "")).strip(),
                "page": page,
                "raw_results": 0,
                "duplicates": 0,
                "accepted": 0,
                "shortlisted": 0,
                "search_success": False,
                "search_error": "",
            },
        )
        c = candidate_from_raw(raw)
        if not c:
            continue
        dedup_key = company_candidate_dedupe_key(raw)
        c.dedup_key = dedup_key
        c.profile_name = profile_name
        c.query_variant_label = variant.get("label", "")
        summary.normalized += 1
        meta = {
            "run_id": ctx.run_id,
            "profile_name": profile_name,
            "query_variant": variant.get("label", ""),
            "query_text": variant.get("search_text", ""),
            "page": page,
            "request_id": search_request_id or request_id or "",
            "enrich_source": "current_run",
            "same_run_duplicate": False,
            "normalization_failed": False,
            "was_enriched_this_run": False,
            "enrich_failed": False,
            "weak_description_signal": False,
            "adaptive_enrich_triggered": False,
            "accept_reason": "",
        }
        if not dedup_key:
            c.decision, c.reject_reason = REJECTED, "normalization_failed"
            meta["normalization_failed"] = True
            summary.prefiltered_out += 1
        elif dedup_key in seen_dedup_keys:
            c.decision, c.reject_reason = REJECTED, "duplicate_same_run"
            meta["same_run_duplicate"] = True
            query_state["duplicates"] = int(query_state.get("duplicates", 0) or 0) + 1
            summary.prefiltered_out += 1
        else:
            seen_dedup_keys.add(dedup_key)
        candidates_with_raw.append((c, raw, meta))

    # ── prefilter ─────────────────────────────────────────────────────────────
    # Reject cheap-to-detect failures before spending enrich credits.
    prefiltered: list[tuple[Candidate, dict, dict]] = []

    for c, raw, meta in candidates_with_raw:
        if c.decision == REJECTED and c.reject_reason in {"normalization_failed", "duplicate_same_run"}:
            continue
        novelty_reason = scoring.check_novelty(c, ctx.known_domains, ctx.known_names)
        if novelty_reason:
            c.decision, c.reject_reason = REJECTED, novelty_reason
            if _is_duplicate_reason(novelty_reason):
                query_state = query_states.setdefault(
                    _query_state_key(str(meta.get("query_variant", "")), meta.get("page")) or ("", -1),
                    {
                        "profile_name": str(meta.get("profile_name", "")).strip(),
                        "query_variant": str(meta.get("query_variant", "")).strip(),
                        "page": meta.get("page", 0),
                        "raw_results": 0,
                        "duplicates": 0,
                        "accepted": 0,
                        "shortlisted": 0,
                        "search_success": False,
                        "search_error": "",
                    },
                )
                query_state["duplicates"] = int(query_state.get("duplicates", 0) or 0) + 1
            summary.prefiltered_out += 1
            continue

        theme_score, theme_keywords, theme_filtered = scoring.score_theme_match(c, profile)
        c.theme_match_score = theme_score
        c.theme_match_keywords = theme_keywords
        if theme_filtered:
            c.weak_description_signal = True
            meta["weak_description_signal"] = True

        passes, reason = scoring.check_hard_icp(c)
        if not passes:
            if (reason or "").startswith("country="):
                _log_country_skip(c.company_name, c.country)
            c.decision, c.reject_reason = REJECTED, reason or REJECT_HARD_ICP
            summary.prefiltered_out += 1
            continue

        prefiltered.append((c, raw, meta))

    # ── shortlist for enrich ──────────────────────────────────────────────────
    ranked = sorted(prefiltered, key=lambda pair: scoring.shortlist_score(pair[0]), reverse=True)
    shortlisted = ranked[:enrich_budget]
    non_shortlisted = ranked[enrich_budget:]
    summary.shortlisted_for_enrich += len(shortlisted)

    # Candidates that passed prefilter but didn't make the shortlist → backlog
    for c, raw, meta in non_shortlisted:
        c.decision, c.reject_reason = DEFERRED, DEFER_NOT_SHORTLISTED
        meta["stage_outcome"] = "shortlisted_only"
        meta["accept_reason"] = ""

    # ── enrich shortlist ──────────────────────────────────────────────────────
    for c, raw, meta in shortlisted:
        query_key = _query_state_key(meta.get("query_variant", ""), meta.get("page"))
        if query_key is None or meta.get("enrich_source") == "backlog":
            continue
        query_state = query_states.setdefault(
            query_key,
            {
                "profile_name": str(meta.get("profile_name", "")).strip(),
                "query_variant": str(meta.get("query_variant", "")).strip(),
                "page": meta.get("page", 0),
                "raw_results": 0,
                "duplicates": 0,
                "accepted": 0,
                "shortlisted": 0,
                "search_success": False,
                "search_error": "",
            },
        )
        query_state["shortlisted"] = int(query_state.get("shortlisted", 0) or 0) + 1

    enrich_ids = [c.company_id for c, _, _ in shortlisted if c.company_id]
    enriched_data: dict[str, dict] = {}
    enrich_attempted = bool(request_id and enrich_ids)
    if request_id and enrich_ids:
        enrich_result = client.enrich(request_id, enrich_ids, api_key=api_key)
        if enrich_result.error:
            summary.errors.append(f"{profile_name} enrich: {enrich_result.error}")
            for c, raw, meta in shortlisted:
                meta["enrich_failed"] = True
        else:
            enriched_data = enrich_result.enriched
    summary.enriched += len(enriched_data)

    # ── score shortlisted candidates ──────────────────────────────────────────
    for c, raw, meta in shortlisted:
        enrich_payload = enriched_data.get(c.company_id) if c.company_id else None
        if enrich_attempted:
            meta["was_enriched_this_run"] = True
        if enrich_payload:
            update_candidate_from_enrich(c, raw, enrich_payload)
            # Re-run hard ICP — employee_count and country may have improved
            passes, reason = scoring.check_hard_icp(c)
            if not passes:
                if (reason or "").startswith("country="):
                    _log_country_skip(c.company_name, c.country)
                c.decision, c.reject_reason = REJECTED, reason or REJECT_HARD_ICP
                meta["stage_outcome"] = "enriched_only"
                continue

        accepted, score, matches, components = scoring.compute_lookalike(
            c, ctx.seed_profile, ctx.threshold_ratio
        )
        c.lookalike_score = score
        c.matched_seed_keywords = matches
        c.component_scores = components
        c.lookalike_reason = scoring.build_lookalike_reason(c)

        if accepted:
            c.decision = ACCEPTED
            meta["stage_outcome"] = "accepted"
            meta["accept_reason"] = "current_run_accepted"
            ctx.accepted_by_segment[c.icp_segment] = (
                ctx.accepted_by_segment.get(c.icp_segment, 0) + 1
            )
            query_key = _query_state_key(meta.get("query_variant", ""), meta.get("page"))
            if query_key is not None and meta.get("enrich_source") != "backlog":
                query_state = query_states.setdefault(
                    query_key,
                    {
                        "profile_name": str(meta.get("profile_name", "")).strip(),
                        "query_variant": str(meta.get("query_variant", "")).strip(),
                        "page": meta.get("page", 0),
                        "raw_results": 0,
                        "duplicates": 0,
                        "accepted": 0,
                        "shortlisted": 0,
                        "search_success": False,
                        "search_error": "",
                    },
                )
                query_state["accepted"] = int(query_state.get("accepted", 0) or 0) + 1
        else:
            c.decision, c.reject_reason = REJECTED, REJECT_LOOKALIKE
            meta["stage_outcome"] = "enriched_only"
            meta["accept_reason"] = ""

    return candidates_with_raw


# ── backlog top-up ────────────────────────────────────────────────────────────

def _run_backlog(
    backlog_budget: int,
    ctx: RunContext,
    current_run_ids: set[str],
    current_run_keys: set[str],
    summary: RunSummary,
) -> list[tuple[Candidate, dict, dict]]:
    """Load and score backlog candidates to fill remaining enrich budget.

    Backlog items are scored from their stored raw_search payload without
    spending an additional enrich credit (enrich requires a fresh request_id
    which we don't have for stored backlog entries).
    """
    backlog_items = store.load_backlog_for_enrich(
        backlog_budget,
        exclude_ids=current_run_ids,
        exclude_keys=current_run_keys,
    )
    if not backlog_items:
        return []

    results: list[tuple[Candidate, dict, dict]] = []
    active_countries = config.get_active_countries()
    for dedup_key, _company_id, raw_search in backlog_items:
        c = candidate_from_raw(raw_search)
        if not c:
            continue
        c.dedup_key = dedup_key
        c.enrich_source = "backlog"
        meta = {
            "run_id": ctx.run_id,
            "profile_name": "backlog",
            "query_variant": "",
            "query_text": "",
            "page": "",
            "request_id": "",
            "enrich_source": "backlog",
            "same_run_duplicate": False,
            "normalization_failed": False,
            "was_enriched_this_run": False,
            "enrich_failed": False,
            "stage_outcome": "rejected",
            "accept_reason": "",
        }

        if active_countries is not None and c.country and c.country not in active_countries:
            c.decision, c.reject_reason = REJECTED, f"country={c.country}"
            _log_country_skip(c.company_name, c.country)
            store.update_backlog_status(dedup_key, "rejected_hard_icp", c.reject_reason)
            results.append((c, raw_search, meta))
            continue

        passes, reason = scoring.check_hard_icp(c)
        if not passes:
            c.decision, c.reject_reason = REJECTED, reason or REJECT_HARD_ICP
            store.update_backlog_status(dedup_key, "rejected_hard_icp", reason)
            results.append((c, raw_search, meta))
            continue

        accepted, score, matches, components = scoring.compute_lookalike(
            c, ctx.seed_profile, ctx.threshold_ratio
        )
        c.lookalike_score = score
        c.matched_seed_keywords = matches
        c.component_scores = components
        c.lookalike_reason = scoring.build_lookalike_reason(c)

        if accepted:
            c.decision = ACCEPTED
            meta["stage_outcome"] = "accepted"
            meta["accept_reason"] = "backlog_accepted"
            ctx.accepted_by_segment[c.icp_segment] = (
                ctx.accepted_by_segment.get(c.icp_segment, 0) + 1
            )
            store.update_backlog_status(dedup_key, "activated")
        else:
            c.decision, c.reject_reason = REJECTED, REJECT_LOOKALIKE
            store.update_backlog_status(dedup_key, "rejected_lookalike", REJECT_LOOKALIKE)
            meta["stage_outcome"] = "rejected"
            meta["accept_reason"] = ""

        results.append((c, raw_search, meta))
    return results


def _adaptive_enrich_shortlist(
    all_candidates: list[tuple[Candidate, dict, dict]],
    *,
    ctx: RunContext,
    api_key: str,
    summary: RunSummary,
) -> None:
    enabled = bool(getattr(config, "PROSPECTING_ADAPTIVE_ENRICH_ENABLED", True))
    min_accepted = int(getattr(config, "PROSPECTING_MIN_ACCEPTED_BEFORE_ENRICH_TOPUP", 3) or 0)
    extra_batch = int(getattr(config, "PROSPECTING_ADAPTIVE_ENRICH_MAX_EXTRA", 3) or 0)
    if not enabled or min_accepted <= 0 or extra_batch <= 0:
        return

    accepted_count = sum(1 for c, _raw, _meta in all_candidates if c.decision == ACCEPTED)
    deferred_shortlist = [
        (c, raw, meta)
        for c, raw, meta in all_candidates
        if c.decision == DEFERRED
        and c.reject_reason == DEFER_NOT_SHORTLISTED
        and meta.get("enrich_source") == "current_run"
    ]
    if accepted_count >= min_accepted or not deferred_shortlist:
        return

    extra_enrich = min(extra_batch, len(deferred_shortlist), _remaining_weekly_capacity(ctx))
    if extra_enrich <= 0:
        return

    deferred_shortlist.sort(
        key=lambda pair: (
            scoring.shortlist_score(pair[0]),
            pair[0].company_domain,
            pair[0].company_name,
            pair[0].company_id,
        ),
        reverse=True,
    )
    selected = deferred_shortlist[:extra_enrich]
    _debug(
        f"adaptive_enrich_triggered accepted={accepted_count} threshold={min_accepted} "
        f"shortlist_remaining={len(deferred_shortlist)} extra_enrich={extra_enrich} enabled={str(enabled).lower()}"
    )
    summary.shortlisted_for_enrich += len(selected)

    batches: dict[str, list[tuple[Candidate, dict, dict]]] = defaultdict(list)
    for c, raw, meta in selected:
        meta["adaptive_enrich_triggered"] = True
        meta["enrich_source"] = "adaptive_current_run"
        meta["accept_reason"] = ""
        c.adaptive_enrich_triggered = True
        request_id = str(meta.get("request_id") or "").strip()
        if request_id:
            batches[request_id].append((c, raw, meta))

    for request_id, items in batches.items():
        enrich_ids = [c.company_id for c, _raw, _meta in items if c.company_id]
        if not enrich_ids:
            continue
        enrich_result = client.enrich(request_id, enrich_ids, api_key=api_key)
        if enrich_result.error:
            summary.errors.append(f"adaptive enrich/{request_id}: {enrich_result.error}")
            for c, _raw, meta in items:
                meta["enrich_failed"] = True
            continue

        enriched_data = enrich_result.enriched
        summary.enriched += len(enriched_data)
        for c, raw, meta in items:
            if meta.get("was_enriched_this_run"):
                continue
            meta["was_enriched_this_run"] = True
            enrich_payload = enriched_data.get(c.company_id) if c.company_id else None
            if enrich_payload:
                update_candidate_from_enrich(c, raw, enrich_payload)
                passes, reason = scoring.check_hard_icp(c)
                if not passes:
                    c.decision, c.reject_reason = REJECTED, reason or REJECT_HARD_ICP
                    meta["stage_outcome"] = "enriched_only"
                    meta["accept_reason"] = ""
                    continue

            accepted, score, matches, components = scoring.compute_lookalike(
                c, ctx.seed_profile, ctx.threshold_ratio
            )
            c.lookalike_score = score
            c.matched_seed_keywords = matches
            c.component_scores = components
            c.lookalike_reason = scoring.build_lookalike_reason(c)

            if accepted:
                c.decision = ACCEPTED
                meta["stage_outcome"] = "accepted"
                meta["accept_reason"] = "adaptive_current_run_accepted"
                ctx.accepted_by_segment[c.icp_segment] = (
                    ctx.accepted_by_segment.get(c.icp_segment, 0) + 1
                )
            else:
                c.decision, c.reject_reason = REJECTED, REJECT_LOOKALIKE
                meta["stage_outcome"] = "enriched_only"
                meta["accept_reason"] = ""


# ── persistence ───────────────────────────────────────────────────────────────

def _persist(c: Candidate, raw: dict, run_id: str) -> None:
    """Write a decided candidate to the appropriate store."""
    if c.decision == ACCEPTED:
        store.persist_candidate(c)
    elif c.decision == DEFERRED:
        priority = scoring.backlog_priority(c)
        backlog_status = (
            "deferred_segment_mix"
            if c.reject_reason == DEFER_SEGMENT_MIX
            else "discovered"
        )
        store.upsert_backlog(c, run_id=run_id, status=backlog_status, priority=priority, raw_search=raw)
    # REJECTED candidates: backlog was already updated in _run_backlog for backlog items.
    # Current-run rejects are not persisted.


# ── main entry point ──────────────────────────────────────────────────────────

def run_prospecting(
    *,
    seed_csv_path: Optional[str] = None,
    run_id: Optional[str] = None,
) -> RunSummary:
    """
    Full prospecting run. Steps:

    1.  Load context          — seed profile, known companies, weekly cap
    2.  Build search plan     — load profiles, pick variants + pages for this week
    3.  Search companies      — Lusha company search per profile variant
    4.  Normalize candidates  — raw API dicts → Candidate objects
    5.  Prefilter candidates  — dedupe, theme match, hard ICP (before spending credits)
    6.  Shortlist for enrich  — cheap ranking, per-profile budget cap
    7.  Enrich shortlist      — Lusha company enrich for shortlisted candidates
    8.  Score / evaluate      — lookalike scoring + ICP override check
    9.  Persist results       — accepted → companies, deferred → backlog
    """
    run_id = run_id or str(uuid.uuid4())[:8]
    summary = RunSummary(run_id=run_id)

    # ── 1. Load context ───────────────────────────────────────────────────────
    seed_csv = seed_csv_path or getattr(config, "DEFAULT_SEED_CSV_PATH", "data/sample_companies.csv")
    seed_companies = load_seed_companies(seed_csv)
    seed_profile = build_seed_profile(seed_companies)
    known_domains, known_names = store.load_known_domains_and_names()
    week_count = store.weekly_prospect_count()
    weekly_cap = getattr(config, "LUSHA_WEEKLY_PROSPECT_CAP", 200)
    threshold_ratio = scoring.get_threshold_ratio()

    ctx = RunContext(
        run_id=run_id,
        seed_profile=seed_profile,
        known_domains=known_domains,
        known_names=known_names,
        weekly_prospect_count=week_count,
        weekly_cap=weekly_cap,
        threshold_ratio=threshold_ratio,
    )

    print(
        f"[prospecting-v2] run={run_id} "
        f"seeds={seed_profile.get('seed_count', 0)} "
        f"known={len(known_domains)} "
        f"week={week_count}/{weekly_cap}"
    )
    print(f"[prospecting] mode={config.OUTREACH_MODE} active_countries={config.get_active_countries()}")
    signal_ready_inventory = _signal_ready_inventory()
    target_daily_emails = _target_daily_emails()
    _log_signal_ready_inventory(signal_ready_inventory, target=target_daily_emails)
    _log_signal_ready_target_summary(signal_ready_inventory, target=target_daily_emails)
    if target_daily_emails > 0 and signal_ready_inventory["actionable_unsent_count"] >= target_daily_emails:
        _log_prospecting_stop(
            "stopped_due_to_target",
            target=target_daily_emails,
            current=signal_ready_inventory["actionable_unsent_count"],
            **signal_ready_inventory,
        )
        return summary
    _debug(
        f"remaining_weekly_capacity={_remaining_weekly_capacity(ctx)} "
        f"remaining_slot_limit={_remaining_weekly_capacity(ctx)}"
    )

    # ── 2. Build search plan ──────────────────────────────────────────────────
    api_key = getattr(config, "LUSHA_API_KEY", "") or ""
    loaded_profiles = load_search_profiles(seed_profile)
    active_countries = config.get_active_countries()
    profiles, excluded_profiles = _filter_profiles_for_active_countries(loaded_profiles, active_countries)
    rotation_seed = _rotation_seed()
    loaded_profile_names = [profile.get("name", "") for profile in loaded_profiles]
    selected_profile_names = [profile.get("name", "") for profile in profiles]
    excluded_profile_names = [profile.get("name", "") for profile, _reason in excluded_profiles]
    excluded_profile_details = [f"{profile.get('name', '')}:{reason}" for profile, reason in excluded_profiles]
    _debug(f"profiles_loaded={len(loaded_profiles)} names={loaded_profile_names}")
    _debug(
        f"profile_mode_filter mode={config.OUTREACH_MODE} "
        f"loaded={len(loaded_profiles)} selected={len(profiles)} "
        f"excluded={excluded_profile_names} excluded_reasons={excluded_profile_details}"
    )
    _debug(f"profiles_selected={len(profiles)} names={selected_profile_names}")
    if not profiles:
        _debug("skip_reason=no_search_profiles_loaded")

    # ── 3-8. Per-profile: search → normalize → prefilter → shortlist → enrich → score
    all_candidates: list[tuple[Candidate, dict, dict]] = []
    seen_dedup_keys: set[str] = set()
    query_states: dict[tuple[str, int], dict[str, object]] = {}
    search_state: dict[str, object] = {"search_calls_used": 0, "stopped": 0}
    weak_query_variants: set[str] = set()
    weak_query_variant_counts: dict[str, int] = defaultdict(int)
    query_variant_selection_events: list[dict[str, object]] = []
    variant_history_snapshot: dict[str, dict[str, object]] = {}
    page_strategy_events: list[dict[str, object]] = []
    for profile in profiles:
        _log_legacy_paging_fields(profile)
        profile_query_variants = company_search_filters.profile_variant_labels(profile)
        variant_history = store.get_query_variant_stats_map(profile_query_variants)
        variant_history_snapshot.update(variant_history)
        profile_results = _run_profile(
            profile=profile,
            ctx=ctx,
            api_key=api_key,
            rotation_seed=rotation_seed,
            summary=summary,
            seen_dedup_keys=seen_dedup_keys,
            query_states=query_states,
            search_state=search_state,
            suppressed_variants=weak_query_variants,
            variant_history=variant_history,
            selection_events=query_variant_selection_events,
        )
        all_candidates.extend(profile_results)
        for weak_query_variant in _aggregate_query_variant_health(query_states):
            query_variant = str(weak_query_variant["query_variant"]).strip()
            if not query_variant:
                continue
            weak_query_variant_counts[query_variant] += 1
            history_stats = dict(variant_history_snapshot.get(query_variant) or {})
            should_suppress, suppression_reason = _current_run_weak_variant_decision(
                history_stats,
                current_run_weak_count=weak_query_variant_counts[query_variant],
            )
            if should_suppress:
                if suppression_reason == "suppressed_due_to_repeat_weakness":
                    _debug(
                        f"current_run_weak_variant {suppression_reason} query_variant={query_variant} "
                        f"current_run_weak_count={weak_query_variant_counts[query_variant]} "
                        f"history_score={_query_variant_performance_score(history_stats):.2f} "
                        f"history_accepted={int(history_stats.get('accepted_total', 0) or 0)} "
                        f"history_shortlisted={int(history_stats.get('shortlisted_total', 0) or 0)}"
                    )
                weak_query_variants.add(query_variant)
            elif suppression_reason == "retained_due_to_historical_strength":
                _debug(
                    f"current_run_weak_variant {suppression_reason} query_variant={query_variant} "
                    f"current_run_weak_count={weak_query_variant_counts[query_variant]} "
                    f"history_score={_query_variant_performance_score(history_stats):.2f} "
                    f"history_accepted={int(history_stats.get('accepted_total', 0) or 0)} "
                    f"history_shortlisted={int(history_stats.get('shortlisted_total', 0) or 0)}"
                )
        if int(search_state.get("stopped", 0) or 0):
            break

    requested_additional_limit = int(getattr(config, "PROSPECTING_LIMIT_HINT", 0) or 0)
    expansion_threshold = int(requested_additional_limit * 0.9) if requested_additional_limit > 0 else 0
    if (
        requested_additional_limit > 0
        and summary.normalized < expansion_threshold
        and _remaining_weekly_capacity(ctx) > 0
    ):
        _debug(
            f"expansion_pass_triggered requested={requested_additional_limit} "
            f"normalized={summary.normalized} threshold={expansion_threshold} "
            f"extra_queries={len(profiles)} extra_pages=1"
        )
        for profile in profiles:
            _log_legacy_paging_fields(profile)
            profile_query_variants = company_search_filters.profile_variant_labels(profile)
            variant_history = store.get_query_variant_stats_map(profile_query_variants)
            variant_history_snapshot.update(variant_history)
            expansion_results = _run_profile(
                profile=profile,
                ctx=ctx,
                api_key=api_key,
                rotation_seed=rotation_seed,
                summary=summary,
                seen_dedup_keys=seen_dedup_keys,
                query_states=query_states,
                search_state=search_state,
                variants_per_run_override=1,
                suppressed_variants=weak_query_variants,
                variant_history=variant_history,
                selection_events=query_variant_selection_events,
            )
            all_candidates.extend(expansion_results)
            for weak_query_variant in _aggregate_query_variant_health(query_states):
                query_variant = str(weak_query_variant["query_variant"]).strip()
                if not query_variant:
                    continue
                weak_query_variant_counts[query_variant] += 1
                history_stats = dict(variant_history_snapshot.get(query_variant) or {})
                should_suppress, suppression_reason = _current_run_weak_variant_decision(
                    history_stats,
                    current_run_weak_count=weak_query_variant_counts[query_variant],
                )
                if should_suppress:
                    if suppression_reason == "suppressed_due_to_repeat_weakness":
                        _debug(
                            f"current_run_weak_variant {suppression_reason} query_variant={query_variant} "
                            f"current_run_weak_count={weak_query_variant_counts[query_variant]} "
                            f"history_score={_query_variant_performance_score(history_stats):.2f} "
                            f"history_accepted={int(history_stats.get('accepted_total', 0) or 0)} "
                            f"history_shortlisted={int(history_stats.get('shortlisted_total', 0) or 0)}"
                        )
                    weak_query_variants.add(query_variant)
                elif suppression_reason == "retained_due_to_historical_strength":
                    _debug(
                        f"current_run_weak_variant {suppression_reason} query_variant={query_variant} "
                        f"current_run_weak_count={weak_query_variant_counts[query_variant]} "
                        f"history_score={_query_variant_performance_score(history_stats):.2f} "
                        f"history_accepted={int(history_stats.get('accepted_total', 0) or 0)} "
                        f"history_shortlisted={int(history_stats.get('shortlisted_total', 0) or 0)}"
                    )
            if int(search_state.get("stopped", 0) or 0):
                break

    if not int(search_state.get("stopped", 0) or 0):
        _adaptive_enrich_shortlist(
            all_candidates,
            ctx=ctx,
            api_key=api_key,
            summary=summary,
        )

    # ── Backlog top-up (fill unused enrich budget from previous runs' deferred) ──
    enrich_budget = getattr(config, "PROSPECTING_ENRICH_SHORTLIST_SIZE", 20)
    current_run_enriched = sum(
        1
        for _c, _raw, meta in all_candidates
        if meta.get("was_enriched_this_run") and meta.get("enrich_source") == "current_run"
    )
    current_run_accepted = sum(
        1
        for c, _raw, meta in all_candidates
        if c.decision == ACCEPTED and meta.get("enrich_source") == "current_run"
    )
    current_run_shortlisted = int(summary.shortlisted_for_enrich or 0)
    backlog_budget, backlog_deprioritized = _backlog_reuse_budget(
        enrich_budget=enrich_budget,
        current_run_enriched=current_run_enriched,
        current_run_accepted=current_run_accepted,
        current_run_shortlisted=current_run_shortlisted,
    )
    if backlog_deprioritized:
        _debug(
            f"backlog_deprioritized reason=current_run_below_target "
            f"current_run_accepted={current_run_accepted} "
            f"current_run_shortlisted={current_run_shortlisted} "
            f"current_run_enriched={current_run_enriched} "
            f"enrich_budget={enrich_budget} backlog_budget={max(0, enrich_budget - current_run_enriched)} "
            f"adjusted_backlog_budget={backlog_budget}"
        )
    current_run_ids = {c.company_id for c, _, _ in all_candidates if c.company_id}
    current_run_keys = {c.dedup_key for c, _, _ in all_candidates if c.dedup_key}

    if backlog_budget > 0:
        backlog_results = _run_backlog(
            backlog_budget=backlog_budget,
            ctx=ctx,
            current_run_ids=current_run_ids,
            current_run_keys=current_run_keys,
            summary=summary,
        )
        all_candidates.extend(backlog_results)

    # ── Segment mix rebalancing ───────────────────────────────────────────────
    # Ensure the accepted candidates respect the configured segment distribution.
    # Excess candidates are deferred to backlog rather than dropped.
    accepted = [c for c, _, _ in all_candidates if c.decision == ACCEPTED]
    remaining_slots = max(0, weekly_cap - week_count)

    if len(accepted) > remaining_slots:
        within_budget = scoring.apply_segment_mix(
            accepted, slot_limit=remaining_slots, accepted_by_segment={}
        )
        within_budget_domains = {c.company_domain for c in within_budget}
        for c in accepted:
            if c.company_domain not in within_budget_domains:
                c.decision, c.reject_reason = DEFERRED, DEFER_SEGMENT_MIX

    # Recompute accepted counts per query after any global segment-mix rebalance.
    for state in query_states.values():
        state["accepted"] = 0
    for c, _raw, meta in all_candidates:
        if c.decision != ACCEPTED or meta.get("enrich_source") == "backlog":
            continue
        query_key = _query_state_key(meta.get("query_variant", ""), meta.get("page"))
        if query_key is None:
            continue
        state = query_states.get(query_key)
        if state is None:
            continue
        state["accepted"] = int(state.get("accepted", 0) or 0) + 1

    for state in query_states.values():
        if not state.get("search_success"):
            continue
        query_variant = str(state.get("query_variant", "")).strip()
        if not query_variant:
            continue
        page = int(state.get("page", 0) or 0)
        raw_results = int(state.get("raw_results", 0) or 0)
        duplicates = int(state.get("duplicates", 0) or 0)
        accepted_count = int(state.get("accepted", 0) or 0)
        shortlisted_count = int(state.get("shortlisted", 0) or 0)
        duplicate_ratio = (duplicates / raw_results) if raw_results else 0.0
        history_stats = dict(variant_history_snapshot.get(query_variant) or {})
        page_plan = _select_next_page(
            run_id=run_id,
            profile_name=str(state.get("profile_name", "")).strip(),
            query_variant=query_variant,
            current_page=page,
            duplicate_ratio=duplicate_ratio,
            raw_results=raw_results,
            accepted_count=accepted_count,
            shortlisted_count=shortlisted_count,
            variant_history=history_stats,
        )
        page_strategy_events.append(page_plan)

        current_bucket_label, _, _ = _page_bucket_for(page)
        if duplicate_ratio >= _DUPLICATE_HEAVY_THRESHOLD and accepted_count <= 1:
            _debug(
                f"page_zone_saturated profile={state.get('profile_name', '')} "
                f"variant={query_variant} page={page} duplicate_ratio={duplicate_ratio:.2f} "
                f"accepted={accepted_count} shortlisted={shortlisted_count}"
            )

        target_page = page_plan.get("target_page")
        target_page_text = target_page if target_page is not None else "none"
        _debug(
            f"page_strategy_decision profile={state.get('profile_name', '')} variant={query_variant} "
            f"current_page={page} decision={page_plan['decision']} target_page={target_page_text} "
            f"bucket={page_plan['bucket']} reason={page_plan['reason']}"
        )
        if bool(page_plan.get("deep_exploration_triggered", False)):
            _debug(
                f"deep_exploration_triggered profile={state.get('profile_name', '')} variant={query_variant} "
                f"current_page={page} duplicate_ratio={duplicate_ratio:.2f} accepted={accepted_count} "
                f"shortlisted={shortlisted_count} pages_seen={page_plan.get('pages_seen', [])}"
            )
            _debug(
                f"deep_exploration_page_selected profile={state.get('profile_name', '')} variant={query_variant} "
                f"current_page={page} target_page={target_page_text} bucket={page_plan['bucket']} "
                f"reason={page_plan['reason']}"
            )
            _debug(
                f"deep_exploration_result_quality profile={state.get('profile_name', '')} variant={query_variant} "
                f"page={page} raw_results={raw_results} duplicates={duplicates} "
                f"duplicate_ratio={duplicate_ratio:.2f} accepted={accepted_count} shortlisted={shortlisted_count}"
            )
        if str(page_plan.get("decision", "")) == "deep_jump" and target_page is not None:
            _debug(
                f"page_jump_selected profile={state.get('profile_name', '')} variant={query_variant} "
                f"current_page={page} target_page={target_page} bucket={page_plan['bucket']} "
                f"pages_seen={page_plan.get('pages_seen', [])}"
            )
        if str(page_plan.get("decision", "")) in {"stop", "suppress"}:
            _debug(
                f"query_variant_deep_stop profile={state.get('profile_name', '')} variant={query_variant} "
                f"page={page} reason={page_plan['reason']} deep_no_result_streak="
                f"{int((history_stats.get('page_history') or {}).get('deep_jump_no_result_streak', 0) or 0)}"
            )

        print(
            f"[prospecting] cursor_advanced query_variant={query_variant} page={page} "
            f"next_page={target_page_text} reason={page_plan['reason']} "
            f"duplicate_ratio={duplicate_ratio:.2f} accepted={accepted_count} "
            f"shortlisted={shortlisted_count} decision={page_plan['decision']} bucket={page_plan['bucket']}"
        )

        if target_page is not None:
            store.update_cursor(query_variant, int(target_page))

    aggregated_query_variant_metrics = _aggregate_query_variant_metrics(query_states)
    for row in aggregated_query_variant_metrics:
        query_variant = str(row["query_variant"]).strip()
        if not query_variant:
            continue
        history_stats = dict(variant_history_snapshot.get(query_variant) or {})
        page_plan = next(
            (event for event in page_strategy_events if str(event.get("query_variant", "")).strip() == query_variant),
            None,
        )
        page_observation = None
        if page_plan is not None:
            page_observation = {
                "query_variant": query_variant,
                "page": next(
                    int(state.get("page", 0) or 0)
                    for state in query_states.values()
                    if state.get("search_success")
                    and str(state.get("query_variant", "")).strip() == query_variant
                ),
                "raw_results": int(row["raw_results"] or 0),
                "duplicates": int(row["duplicates"] or 0),
                "shortlisted": int(row["shortlisted"] or 0),
                "accepted": int(row["accepted"] or 0),
                "duplicate_ratio": (
                    (int(row["duplicates"] or 0) / int(row["raw_results"] or 0))
                    if int(row["raw_results"] or 0)
                    else 0.0
                ),
                "run_id": run_id,
                "page_bucket": _page_bucket_for(
                    next(
                        int(state.get("page", 0) or 0)
                        for state in query_states.values()
                        if state.get("search_success")
                        and str(state.get("query_variant", "")).strip() == query_variant
                    )
                )[0],
                "decision": str(page_plan.get("decision", "")),
                "target_page": page_plan.get("target_page"),
                "reason": str(page_plan.get("reason", "")),
                "current_page_was_deep_jump": bool(page_plan.get("current_page_was_deep_jump", False)),
                "deep_exploration_triggered": bool(page_plan.get("deep_exploration_triggered", False)),
                "suppressed_reason": str(page_plan.get("reason", "")) if str(page_plan.get("decision", "")) in {"stop", "suppress"} else "",
            }
        store.upsert_query_variant_stats(
            query_variant,
            run_id=run_id,
            raw_results_total=int(row["raw_results"] or 0),
            shortlisted_total=int(row["shortlisted"] or 0),
            accepted_total=int(row["accepted"] or 0),
            duplicates_total=int(row["duplicates"] or 0),
            page_observation=page_observation,
        )

    latest_variant_history = {
        row["query_variant"]: store.get_query_variant_stats(str(row["query_variant"]))
        for row in aggregated_query_variant_metrics
    }

    _log_page_strategy_summary(page_strategy_events, variant_history=latest_variant_history)
    _log_weak_query_variants(query_states, variant_history=latest_variant_history)
    _log_query_variant_selection_summary(query_variant_selection_events)

    # ── 9. Persist ────────────────────────────────────────────────────────────
    for c, raw, _meta in all_candidates:
        _persist(c, raw, run_id=run_id)

    summary.accepted = sum(1 for c, _, _ in all_candidates if c.decision == ACCEPTED)
    summary.deferred = sum(1 for c, _, _ in all_candidates if c.decision == DEFERRED)
    summary.rejected = sum(1 for c, _, _ in all_candidates if c.decision == REJECTED)

    diagnostic_records = [
        {
            "candidate": c,
            **meta,
            "priority_score": scoring.backlog_priority(c),
        }
        for c, _raw, meta in all_candidates
    ]
    debug_rows = diagnostics.write_prospecting_debug_csv(diagnostic_records)

    if summary.errors:
        _debug(f"errors={summary.errors}")

    diagnostics.print_prospecting_reason_summary(debug_rows)
    print(f"[prospecting-v2] {summary}")
    return summary
