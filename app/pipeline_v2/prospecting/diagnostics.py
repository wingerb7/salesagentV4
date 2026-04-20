from __future__ import annotations

import csv
import json
import os
from collections import Counter, defaultdict
from typing import Any, Iterable

from config import ICP_MIN_EMPLOYEES, get_active_countries
from app.pipeline_v2.common.decisions import (
    ACCEPTED,
    DEFER_NOT_SHORTLISTED,
    DEFER_SEGMENT_MIX,
    DEFERRED,
    REJECT_HARD_ICP,
    REJECT_KNOWN_DOMAIN,
    REJECT_KNOWN_NAME,
    REJECT_LOOKALIKE,
    REJECT_SERVICE_FIRM,
    REJECT_THEME_MISMATCH,
    REJECTED,
)
from app.domain.icp.exclusions import normalize_exclude_keyword_reason

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../"))
DEFAULT_PROSPECTING_DEBUG_CSV = os.path.join(
    PROJECT_ROOT,
    "data",
    "debug_prospecting_candidates_v2.csv",
)

PROSPECTING_DEBUG_HEADERS = [
    "run_id",
    "profile_name",
    "query_variant",
    "query_text",
    "page",
    "company_name",
    "company_domain",
    "raw_company_domain",
    "canonical_company_domain",
    "lusha_company_id",
    "country",
    "raw_industry",
    "normalized_industry",
    "employee_count",
    "inferred_segment",
    "lookalike_score",
    "priority_score",
    "stage_outcome",
    "primary_reason",
    "secondary_reason",
    "all_reasons",
    "soft_reasons",
    "weak_description_signal",
    "adaptive_enrich_triggered",
    "domain_resolution_reason",
    "suspicious_domain",
    "enrich_source",
    "request_id",
]


def _clean_text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _dedupe_labels(labels: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for label in labels:
        clean = _clean_text(label)
        if not clean or clean in seen:
            continue
        seen.add(clean)
        ordered.append(clean)
    return ordered


def _reason_from_raw_reason(raw_reason: str, candidate: Any) -> list[str]:
    raw_reason = _clean_text(raw_reason)
    country = _clean_text(getattr(candidate, "country", "")).upper()
    employee_count = getattr(candidate, "employee_count", None)
    active_countries = get_active_countries()

    if raw_reason in (REJECT_KNOWN_DOMAIN, REJECT_KNOWN_NAME, "known_duplicate_domain", "known_duplicate_name"):
        return ["duplicate_known_company"]
    if raw_reason == "duplicate_same_run":
        return ["duplicate_same_run"]
    if raw_reason == REJECT_THEME_MISMATCH:
        return ["weak_description_match"]
    if raw_reason in (REJECT_SERVICE_FIRM, "exclude_service_firm"):
        return ["exclude_service_firm"]
    normalized_exclude = normalize_exclude_keyword_reason(raw_reason)
    if normalized_exclude.startswith("exclude_keyword_"):
        return [normalized_exclude]
    if raw_reason in (REJECT_LOOKALIKE, "rejected_lookalike"):
        return ["lookalike_below_threshold"]
    if raw_reason in (DEFER_NOT_SHORTLISTED, "not_shortlisted_for_enrich"):
        return ["no_enrich_budget"]
    if raw_reason in (DEFER_SEGMENT_MIX, "deferred_segment_mix"):
        return ["segment_mix_deferred"]
    if raw_reason.startswith("country="):
        if active_countries is None:
            return [raw_reason]
        if country and country not in set(active_countries):
            return ["country_not_allowed"]
        return [raw_reason]
    if raw_reason.startswith("industry="):
        return ["industry_not_allowed"]
    if raw_reason.startswith("employee_count="):
        count_text = raw_reason.split("=", 1)[1].strip()
        if not count_text or count_text in {"0", "None", "none"}:
            return ["employee_count_missing"]
        return ["employee_count_below_min"]
    if raw_reason in (REJECT_HARD_ICP, "rejected_hard_icp"):
        if not _clean_text(getattr(candidate, "company_id", "")):
            return ["missing_company_id"]
        if not _clean_text(getattr(candidate, "company_domain", "")):
            return ["missing_domain"]
        if not country:
            return ["missing_country"]
        if active_countries is not None and country and country not in set(active_countries):
            return ["country_not_allowed"]
        if not _clean_text(getattr(candidate, "industry", "")):
            return ["unknown"]
        if employee_count is None:
            return ["employee_count_missing"]
        if employee_count and employee_count < ICP_MIN_EMPLOYEES:
            return ["employee_count_below_min"]
        return ["multinational_threshold_failed"]
    if raw_reason == "normalization_failed":
        labels = []
        if not _clean_text(getattr(candidate, "company_id", "")):
            labels.append("missing_company_id")
        if not _clean_text(getattr(candidate, "company_domain", "")):
            labels.append("missing_domain")
        if not labels:
            labels.append("normalization_failed")
        return labels
    if raw_reason == "enrich_failed":
        return ["enrich_failed"]
    if raw_reason == "backlog_only":
        return ["backlog_only"]
    if raw_reason == "no_contact_found":
        return ["no_contact_found"]
    if raw_reason == "no_matching_persona_title":
        return ["no_matching_persona_title"]
    if raw_reason == "contact_missing_email":
        return ["contact_missing_email"]
    if raw_reason == "duplicate_contact":
        return ["duplicate_contact"]
    if raw_reason == "country_mismatch":
        return ["country_mismatch"]
    if raw_reason == "seniority_mismatch":
        return ["seniority_mismatch"]
    if raw_reason == "title_filter_too_strict":
        return ["title_filter_too_strict"]
    if raw_reason == "enrichment_missing_company_context":
        return ["enrichment_missing_company_context"]
    if raw_reason:
        return [raw_reason]
    return []


def _build_reason_stack(record: dict[str, Any]) -> list[str]:
    candidate = record["candidate"]
    raw_reason = _clean_text(getattr(candidate, "reject_reason", ""))
    reasons = []

    if getattr(candidate, "decision", "") == ACCEPTED:
        accept_reason = _clean_text(record.get("accept_reason"))
        reasons.append(accept_reason or "accepted")
    if record.get("same_run_duplicate"):
        reasons.append("duplicate_same_run")
    if record.get("normalization_failed"):
        reasons.extend(_reason_from_raw_reason("normalization_failed", candidate))
    if record.get("enrich_failed"):
        reasons.extend(_reason_from_raw_reason("enrich_failed", candidate))
    if raw_reason:
        reasons.extend(_reason_from_raw_reason(raw_reason, candidate))
    if record.get("enrich_source") == "backlog" and not reasons:
        reasons.append("backlog_only")
    if not reasons:
        if getattr(candidate, "decision", "") == DEFERRED:
            reasons.append("unknown_defer_reason")
        elif getattr(candidate, "decision", "") == REJECTED:
            reasons.append("unknown_reject_reason")
        else:
            reasons.append("unknown")
    return _dedupe_labels(reasons)


def build_prospecting_debug_row(record: dict[str, Any]) -> dict[str, Any]:
    candidate = record["candidate"]
    reasons = _build_reason_stack(record)
    soft_reasons = []
    if getattr(candidate, "weak_description_signal", False) or record.get("weak_description_signal"):
        soft_reasons.append("weak_description_match")
    for reason in getattr(candidate, "exclude_keyword_soft_matches", []) or []:
        soft_reasons.append(normalize_exclude_keyword_reason(reason))
    primary_reason = reasons[0] if reasons else "unknown"
    secondary_reason = reasons[1] if len(reasons) > 1 else "unknown"
    stage_outcome = record.get("stage_outcome") or _infer_stage_outcome(record, primary_reason)

    return {
        "run_id": record.get("run_id", ""),
        "profile_name": record.get("profile_name", ""),
        "query_variant": record.get("query_variant", ""),
        "query_text": record.get("query_text", ""),
        "page": record.get("page", ""),
        "company_name": getattr(candidate, "company_name", "") or "unknown",
        "company_domain": getattr(candidate, "company_domain", "") or "unknown",
        "raw_company_domain": getattr(candidate, "raw_company_domain", "") or "unknown",
        "canonical_company_domain": getattr(candidate, "canonical_company_domain", "") or getattr(candidate, "company_domain", "") or "unknown",
        "lusha_company_id": getattr(candidate, "company_id", "") or "unknown",
        "country": getattr(candidate, "country", "") or "unknown",
        "raw_industry": getattr(candidate, "industry_raw", "") or "unknown",
        "normalized_industry": getattr(candidate, "industry", "") or "unknown",
        "employee_count": getattr(candidate, "employee_count", "") if getattr(candidate, "employee_count", None) is not None else "unknown",
        "inferred_segment": getattr(candidate, "icp_segment", "") or "unknown",
        "lookalike_score": getattr(candidate, "lookalike_score", "") if getattr(candidate, "lookalike_score", None) is not None else "unknown",
        "priority_score": record.get("priority_score", "") if record.get("priority_score") is not None else "unknown",
        "stage_outcome": stage_outcome,
        "primary_reason": primary_reason,
        "secondary_reason": secondary_reason,
        "all_reasons": json.dumps(reasons, ensure_ascii=False),
        "soft_reasons": json.dumps(_dedupe_labels(soft_reasons), ensure_ascii=False),
        "weak_description_signal": bool(getattr(candidate, "weak_description_signal", False) or record.get("weak_description_signal")),
        "adaptive_enrich_triggered": bool(getattr(candidate, "adaptive_enrich_triggered", False) or record.get("adaptive_enrich_triggered")),
        "domain_resolution_reason": getattr(candidate, "domain_resolution_reason", "") or record.get("domain_resolution_reason", "") or "unknown",
        "suspicious_domain": bool(getattr(candidate, "suspicious_domain", False)),
        "enrich_source": record.get("enrich_source") or getattr(candidate, "enrich_source", "") or "none",
        "request_id": record.get("request_id", "") or "unknown",
    }


def _infer_stage_outcome(record: dict[str, Any], primary_reason: str) -> str:
    candidate = record["candidate"]
    decision = getattr(candidate, "decision", "")
    if decision == ACCEPTED:
        return "accepted"
    if primary_reason == "no_enrich_budget":
        return "shortlisted_only"
    if primary_reason == "segment_mix_deferred":
        return "deferred"
    if primary_reason in {"duplicate_same_run", "duplicate_known_company", "missing_company_id", "missing_domain", "normalization_failed", "weak_description_match", "country_not_allowed", "industry_not_allowed", "employee_count_missing", "employee_count_below_min", "multinational_threshold_failed", "exclude_service_firm"} or primary_reason.startswith("exclude_keyword_"):
        return "prefiltered_out"
    if decision == DEFERRED:
        return "deferred"
    if decision == REJECTED:
        return "rejected"
    if record.get("was_enriched_this_run"):
        return "enriched_only"
    return "unknown"


def write_prospecting_debug_csv(records: list[dict[str, Any]], path: str = DEFAULT_PROSPECTING_DEBUG_CSV) -> list[dict[str, Any]]:
    rows = [build_prospecting_debug_row(record) for record in records]
    if not rows:
        return []

    os.makedirs(os.path.dirname(path), exist_ok=True)
    file_exists = os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=PROSPECTING_DEBUG_HEADERS)
        if not file_exists:
            writer.writeheader()
        writer.writerows(rows)
    return rows


def summarize_prospecting_rows(rows: list[dict[str, Any]]) -> dict[str, Counter[str]]:
    summary: dict[str, Counter[str]] = {
        "accepted": Counter(),
        "prefiltered_out": Counter(),
        "rejected": Counter(),
        "deferred": Counter(),
    }
    for row in rows:
        stage = row.get("stage_outcome", "")
        primary_reason = row.get("primary_reason", "unknown") or "unknown"
        if stage in summary:
            if stage == "deferred" and primary_reason == "unknown":
                primary_reason = "unknown_defer_reason"
            if stage == "rejected" and primary_reason == "unknown":
                primary_reason = "unknown_reject_reason"
            summary[stage][primary_reason] += 1
    return summary


def print_prospecting_reason_summary(rows: list[dict[str, Any]]) -> None:
    summary = summarize_prospecting_rows(rows)
    for stage in ("accepted", "deferred", "rejected", "prefiltered_out"):
        counts = summary.get(stage) or Counter()
        if not counts:
            continue
        print(f"[prospecting-v2:summary] {stage} reasons:")
        for reason, count in counts.most_common(5):
            print(f"  - {reason}: {count}")
