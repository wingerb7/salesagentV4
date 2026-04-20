from __future__ import annotations

import csv
import json
import os
from collections import Counter
from typing import Any

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../"))
DEFAULT_CONTACT_DEBUG_CSV = os.path.join(
    PROJECT_ROOT,
    "data",
    "debug_contact_discovery_candidates_v2.csv",
)

CONTACT_DEBUG_HEADERS = [
    "run_id",
    "company_id",
    "company_name",
    "domain",
    "raw_domain",
    "canonical_domain",
    "domain_resolution_reason",
    "suspicious_domain",
    "country",
    "company_source",
    "target_persona_set",
    "contacts_returned_raw_count",
    "contacts_after_filter_count",
    "selected_for_enrich_count",
    "enrich_attempted_count",
    "enrich_success_count",
    "candidates_considered",
    "matched_no_email_count",
    "usable_contacts_found",
    "top_contact_titles_seen",
    "top_adjacent_titles_seen",
    "top_contact_filter_reasons",
    "persona_match_type",
    "contact_outcome",
    "title_filter_primary_miss",
    "fallback_persona_pass_used",
    "fallback_used",
    "primary_titles_matched",
    "fallback_titles_matched",
    "primary_skip_reason",
    "secondary_skip_reason",
    "all_skip_reasons",
    "stop_reason",
    "resource_block_reason",
    "matched_titles",
    "request_id",
    "activation_mode",
    "contact_discovery_attempted",
    "queued_for_contact_discovery",
    "signal_source",
    "contact_queue_skipped_reason",
    "contact_application_status",
    "queue_priority_bucket",
    "queue_priority_class",
]


def _clean_text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _dedupe_labels(labels: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for label in labels:
        clean = _clean_text(label)
        if not clean or clean in seen:
            continue
        seen.add(clean)
        ordered.append(clean)
    return ordered


def _compact_list_value(value: Any) -> str:
    if not value:
        return "[]"
    if isinstance(value, str):
        items = [part for part in value.split("|") if part]
    else:
        items = [str(item) for item in value if str(item)]
    return json.dumps(items, ensure_ascii=False)


def normalize_contact_skip_reason(reason: str) -> str:
    reason = _clean_text(reason)
    mapping = {
        "no_contact_found": "no_contact_found",
        "no_matching_persona_title": "no_matching_persona_title",
        "contact_missing_email": "contact_missing_email",
        "duplicate_contact": "duplicate_contact",
        "country_mismatch": "country_mismatch",
        "seniority_mismatch": "seniority_mismatch",
        "title_filter_too_strict": "title_filter_too_strict",
        "title_filter_primary_miss": "title_filter_primary_miss",
        "enrichment_missing_company_context": "enrichment_missing_company_context",
        "already_in_active_sequence": "already_in_active_sequence",
        "active_sequence_exists": "already_in_active_sequence",
        "existing_draft_flow": "existing_draft_flow",
        "stopped_after_no_email_candidates": "stopped_after_no_email_candidates",
        "no_contact_with_email": "no_contact_with_email",
        "unknown": "unknown",
        "no_email_from_enrich": "contact_missing_email",
        "duplicate_email_active_sequence": "duplicate_contact",
        "duplicate_email_other_company": "duplicate_contact",
        "duplicate_same_run": "duplicate_contact",
        "duplicate_known_company": "duplicate_contact",
        "country_not_allowed": "country_not_allowed",
        "no_signal_for_company": "unknown",
        "contact_limit_reached": "unknown",
        "lusha_enrich_unavailable": "lusha_enrich_unavailable",
        "lusha_daily_contact_cap_exceeded": "lusha_daily_contact_cap_exceeded",
        "lusha_hourly_rate_limit_exceeded": "lusha_hourly_rate_limit_exceeded",
        "lusha_rate_limit_exceeded": "lusha_rate_limit_exceeded",
        "lusha_daily_credit_cap_exceeded": "lusha_daily_credit_cap_exceeded",
        "lusha_total_credits_exhausted": "lusha_total_credits_exhausted",
        "rate_limit_exceeded": "lusha_rate_limit_exceeded",
        "hourly_rate_limit_exceeded": "lusha_hourly_rate_limit_exceeded",
        "api_timeout": "unknown",
        "api_network": "unknown",
        "api_auth": "unknown",
        "api_rate_limit": "unknown",
        "api_upstream_5xx": "unknown",
        "api_http_error": "unknown",
        "api_request_error": "unknown",
    }
    return mapping.get(reason, reason or "unknown")


def build_contact_debug_row(record: dict[str, Any]) -> dict[str, Any]:
    skip_reasons = _dedupe_labels(
        [normalize_contact_skip_reason(reason) for reason in record.get("skip_reasons", [])]
    )
    if not skip_reasons:
        skip_reasons = ["unknown"]

    primary_skip_reason = skip_reasons[0]
    secondary_skip_reason = skip_reasons[1] if len(skip_reasons) > 1 else "unknown"

    return {
        "run_id": record.get("run_id", ""),
        "company_id": record.get("company_id", ""),
        "company_name": record.get("company_name", "") or "unknown",
        "domain": record.get("domain", "") or "unknown",
        "raw_domain": record.get("raw_domain", record.get("domain", "")) or "unknown",
        "canonical_domain": record.get("canonical_domain", record.get("domain", "")) or "unknown",
        "domain_resolution_reason": record.get("domain_resolution_reason", "") or "unknown",
        "suspicious_domain": bool(record.get("suspicious_domain")),
        "country": record.get("country", "") or "unknown",
        "company_source": record.get("company_source", "") or "unknown",
        "target_persona_set": record.get("target_persona_set", "") or "unknown",
        "contacts_returned_raw_count": record.get("contacts_returned_raw_count", 0),
        "contacts_after_filter_count": record.get("contacts_after_filter_count", 0),
        "selected_for_enrich_count": record.get("selected_for_enrich_count", 0),
        "enrich_attempted_count": record.get("enrich_attempted_count", 0),
        "enrich_success_count": record.get("enrich_success_count", 0),
        "candidates_considered": record.get("candidates_considered", 0),
        "matched_no_email_count": record.get("matched_no_email_count", 0),
        "usable_contacts_found": record.get("usable_contacts_found", 0),
        "top_contact_titles_seen": _compact_list_value(record.get("top_contact_titles_seen")),
        "top_adjacent_titles_seen": _compact_list_value(record.get("top_adjacent_titles_seen")),
        "top_contact_filter_reasons": _compact_list_value(record.get("top_contact_filter_reasons")),
        "persona_match_type": record.get("persona_match_type", "") or "unknown",
        "contact_outcome": record.get("contact_outcome", "none") or "none",
        "title_filter_primary_miss": bool(record.get("title_filter_primary_miss")),
        "fallback_persona_pass_used": bool(record.get("fallback_persona_pass_used")),
        "fallback_used": bool(record.get("fallback_used")),
        "primary_titles_matched": record.get("primary_titles_matched", "") or "unknown",
        "fallback_titles_matched": record.get("fallback_titles_matched", "") or "unknown",
        "primary_skip_reason": primary_skip_reason,
        "secondary_skip_reason": secondary_skip_reason,
        "all_skip_reasons": json.dumps(skip_reasons, ensure_ascii=False),
        "stop_reason": record.get("stop_reason", "") or "unknown",
        "resource_block_reason": record.get("resource_block_reason", "") or "unknown",
        "matched_titles": record.get("matched_titles", "") or "unknown",
        "request_id": record.get("request_id", "") or "unknown",
        "activation_mode": record.get("activation_mode", "") or "unknown",
        "contact_discovery_attempted": bool(record.get("contact_discovery_attempted")),
        "queued_for_contact_discovery": bool(record.get("queued_for_contact_discovery")),
        "signal_source": record.get("signal_source", "") or "unknown",
        "contact_queue_skipped_reason": record.get("contact_queue_skipped_reason", "") or "unknown",
        "contact_application_status": record.get("contact_application_status", "") or "unknown",
        "queue_priority_bucket": record.get("queue_priority_bucket", "") or "unknown",
        "queue_priority_class": record.get("queue_priority_class", "") or "unknown",
    }


def write_contact_debug_csv(records: list[dict[str, Any]], path: str = DEFAULT_CONTACT_DEBUG_CSV) -> list[dict[str, Any]]:
    rows = [build_contact_debug_row(record) for record in records]
    if not rows:
        return []

    os.makedirs(os.path.dirname(path), exist_ok=True)
    file_exists = os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CONTACT_DEBUG_HEADERS)
        if not file_exists:
            writer.writeheader()
        writer.writerows(rows)
    return rows


def print_contact_skip_summary(rows: list[dict[str, Any]]) -> None:
    counts = Counter(
        row["primary_skip_reason"]
        for row in rows
        if row.get("contact_outcome") != "found"
    )
    if not counts:
        return
    print("[contact-discovery-v2:summary] skip reasons:")
    for reason, count in counts.most_common():
        print(f"  - {reason}: {count}")
