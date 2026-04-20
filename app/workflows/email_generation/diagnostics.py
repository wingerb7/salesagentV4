from __future__ import annotations

import csv
import os
from typing import Any

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../"))
DEFAULT_EMAIL_DEBUG_CSV = os.path.join(
    PROJECT_ROOT,
    "data",
    "debug_email_generation_v2.csv",
)

EMAIL_DEBUG_HEADERS = [
    "run_id",
    "lead_id",
    "company_id",
    "company_name",
    "activation_mode",
    "signal_source",
    "signal_type",
    "generation_attempted",
    "generation_completed",
    "generation_blocked_budget",
    "generation_blocked_missing_data",
    "generation_blocked_quality",
    "quality_status",
    "quality_not_run",
    "draft_store_attempted",
    "draft_store_status",
    "review_status",
    "failure_reason",
    "created_at",
]


def _clean_value(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def build_email_debug_row(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "run_id": _clean_value(record.get("run_id", "")) or "unknown",
        "lead_id": record.get("lead_id", ""),
        "company_id": record.get("company_id", ""),
        "company_name": _clean_value(record.get("company_name", "")) or "unknown",
        "activation_mode": _clean_value(record.get("activation_mode", "")) or "unknown",
        "signal_source": _clean_value(record.get("signal_source", "")) or "unknown",
        "signal_type": _clean_value(record.get("signal_type", "")) or "unknown",
        "generation_attempted": bool(record.get("generation_attempted")),
        "generation_completed": bool(record.get("generation_completed")),
        "generation_blocked_budget": bool(record.get("generation_blocked_budget")),
        "generation_blocked_missing_data": bool(record.get("generation_blocked_missing_data")),
        "generation_blocked_quality": bool(record.get("generation_blocked_quality")),
        "quality_status": _clean_value(record.get("quality_status", "")) or "not_run",
        "quality_not_run": bool(record.get("quality_not_run")),
        "draft_store_attempted": bool(record.get("draft_store_attempted")),
        "draft_store_status": _clean_value(record.get("draft_store_status", "")) or "not_attempted",
        "review_status": _clean_value(record.get("review_status", "")) or "unknown",
        "failure_reason": _clean_value(record.get("failure_reason", "")) or "unknown",
        "created_at": _clean_value(record.get("created_at", "")) or "unknown",
    }


def write_email_debug_csv(
    records: list[dict[str, Any]],
    path: str | None = None,
) -> list[dict[str, Any]]:
    if path is None:
        path = DEFAULT_EMAIL_DEBUG_CSV

    rows = [build_email_debug_row(record) for record in records]
    if not rows:
        return []

    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=EMAIL_DEBUG_HEADERS)
        writer.writeheader()
        writer.writerows(rows)
    return rows
