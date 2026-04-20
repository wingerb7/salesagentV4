"""
SalesAgent V4 - Resource Tracker Module

Tracks provider usage in a stage-aware way.

Current active model:
  - Lusha: credits
  - LLM: call caps

Legacy EUR cost reporting is still available for compatibility, but it is no
longer the active enforcement path in credits mode.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core.database import get_connection
from config import (
    ANTHROPIC_DAILY_CAP,
    DAILY_BUDGET_EUR,
    LLM_CAP_ENFORCED,
    LLM_DAILY_GENERATION_CAP,
    LLM_DAILY_PERSONALIZATION_CAP,
    LLM_DAILY_QUALITY_CAP,
    LUSHA_CREDITS_ENFORCED,
    LUSHA_CREDITS_TOTAL,
    LUSHA_DAILY_CAP,
    LUSHA_DAILY_CONTACT_CAP,
    LUSHA_DAILY_PROSPECTING_CAP,
    LUSHA_COMPANY_ENRICH_CREDIT_COST,
    LUSHA_COMPANY_SEARCH_CREDIT_COST,
    LUSHA_CONTACT_ENRICH_CREDIT_COST,
    LUSHA_CONTACT_SEARCH_CREDIT_COST,
    MONTHLY_BUDGET_EUR,
    RESOURCE_MODEL,
)


PRICING = {
    "lusha": 0.20,
    "anthropic": 0.002,
    "google_rss": 0.0,
    "linkedin_jobs": 0.005,
}


@dataclass(frozen=True, slots=True)
class ResourceDecision:
    allowed: bool
    provider: str
    stage: str
    operation: str
    unit_type: str
    units_requested: int
    reason: str = ""
    used_today: int = 0
    remaining_today: Optional[int] = None
    used_total: int = 0
    remaining_total: Optional[int] = None
    today_cap: Optional[int] = None
    total_cap: Optional[int] = None


@dataclass(frozen=True, slots=True)
class ResourceUsageSnapshot:
    provider: str
    stage: str
    operation: str
    unit_type: str
    units_used: int
    used_today: int
    remaining_today: Optional[int]
    used_total: int
    remaining_total: Optional[int]
    today_cap: Optional[int]
    total_cap: Optional[int]


def _today_iso() -> str:
    return date.today().isoformat()


def _stage_cap(provider: str, stage: str, operation: str) -> Optional[int]:
    if provider == "lusha":
        if not LUSHA_CREDITS_ENFORCED:
            return None
        normalized_stage = (stage or "").strip().lower()
        if normalized_stage == "prospecting":
            return LUSHA_DAILY_PROSPECTING_CAP if LUSHA_DAILY_PROSPECTING_CAP > 0 else None
        if normalized_stage == "contact_discovery":
            return LUSHA_DAILY_CONTACT_CAP if LUSHA_DAILY_CONTACT_CAP > 0 else None
        return LUSHA_DAILY_CAP if LUSHA_DAILY_CAP > 0 else None

    if provider == "llm":
        if not LLM_CAP_ENFORCED:
            return None
        normalized_stage = (stage or "").strip().lower()
        normalized_operation = (operation or "").strip().lower()
        if normalized_operation == "email_generation":
            return LLM_DAILY_GENERATION_CAP if LLM_DAILY_GENERATION_CAP > 0 else None
        if normalized_stage == "quality":
            return LLM_DAILY_QUALITY_CAP if LLM_DAILY_QUALITY_CAP > 0 else None
        if normalized_stage == "personalization":
            return LLM_DAILY_PERSONALIZATION_CAP if LLM_DAILY_PERSONALIZATION_CAP > 0 else None
        return LLM_DAILY_GENERATION_CAP if LLM_DAILY_GENERATION_CAP > 0 else None

    return None


def _total_cap(provider: str) -> Optional[int]:
    if provider == "lusha" and LUSHA_CREDITS_ENFORCED:
        return LUSHA_CREDITS_TOTAL if LUSHA_CREDITS_TOTAL > 0 else None
    return None


def _resource_unit_type(provider: str) -> str:
    if provider == "lusha":
        return "credits"
    if provider == "llm":
        return "calls"
    return "units"


def _sum_resource_usage(
    *,
    provider: str,
    unit_type: str,
    date_filter: str,
    params: tuple,
    stage: str | None = None,
    operation: str | None = None,
) -> int:
    conn = get_connection()
    cursor = conn.cursor()
    query = """
        SELECT COALESCE(SUM(units_used), 0)
        FROM resource_usage
        WHERE provider = ?
          AND unit_type = ?
          AND {date_filter}
    """.format(date_filter=date_filter)
    query_params = [provider, unit_type, *params]
    if stage is not None:
        query += " AND stage = ?"
        query_params.append(stage)
    if operation is not None:
        query += " AND operation = ?"
        query_params.append(operation)
    cursor.execute(query, tuple(query_params))
    value = cursor.fetchone()[0]
    conn.close()
    return int(value or 0)


def _record_legacy_api_usage(service: str, call_count: int, cost_eur: float) -> None:
    today = _today_iso()
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT id, calls_today, cost_today_eur
        FROM api_usage
        WHERE service = ? AND date = ?
        """,
        (service, today),
    )
    row = cursor.fetchone()
    if row:
        cursor.execute(
            """
            UPDATE api_usage
            SET calls_today = ?, cost_today_eur = ?
            WHERE id = ?
            """,
            (int(row[1] or 0) + call_count, float(row[2] or 0.0) + cost_eur, row[0]),
        )
    else:
        cursor.execute(
            """
            INSERT INTO api_usage (service, calls_today, cost_today_eur, date)
            VALUES (?, ?, ?, ?)
            """,
            (service, call_count, cost_eur, today),
        )
    conn.commit()
    conn.close()


def record_resource_usage(
    provider: str,
    *,
    stage: str,
    operation: str,
    units_used: int = 1,
    unit_type: str | None = None,
    metadata: dict | None = None,
    block_reason: str = "",
) -> ResourceUsageSnapshot:
    unit_type = unit_type or _resource_unit_type(provider)
    today = _today_iso()
    metadata_json = json.dumps(metadata, ensure_ascii=False) if metadata else None

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO resource_usage (
            provider, stage, operation, unit_type, units_used, date, block_reason, metadata
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (provider, stage, operation, unit_type, int(units_used or 0), today, block_reason, metadata_json),
    )
    conn.commit()
    conn.close()

    if provider in {"lusha", "llm"}:
        service = "anthropic" if provider == "llm" else "lusha"
        _record_legacy_api_usage(
            service,
            call_count=int(units_used or 0),
            cost_eur=float(units_used or 0) * PRICING.get(service, 0.0),
        )

    snapshot = get_resource_snapshot(provider, stage=stage, operation=operation, unit_type=unit_type)
    return ResourceUsageSnapshot(
        provider=snapshot.provider,
        stage=snapshot.stage,
        operation=snapshot.operation,
        unit_type=snapshot.unit_type,
        units_used=int(units_used or 0),
        used_today=snapshot.used_today,
        remaining_today=snapshot.remaining_today,
        used_total=snapshot.used_total,
        remaining_total=snapshot.remaining_total,
        today_cap=snapshot.today_cap,
        total_cap=snapshot.total_cap,
    )


def get_resource_snapshot(
    provider: str,
    *,
    stage: str = "",
    operation: str = "",
    unit_type: str | None = None,
) -> ResourceUsageSnapshot:
    unit_type = unit_type or _resource_unit_type(provider)
    today = _today_iso()
    today_used = _sum_resource_usage(
        provider=provider,
        unit_type=unit_type,
        date_filter="date = ?",
        params=(today,),
    )
    used_total = _sum_resource_usage(
        provider=provider,
        unit_type=unit_type,
        date_filter="1=1",
        params=(),
    )
    today_cap = _stage_cap(provider, stage, operation)
    total_cap = _total_cap(provider)
    remaining_today = max(0, today_cap - today_used) if today_cap is not None else None
    remaining_total = max(0, total_cap - used_total) if total_cap is not None else None
    return ResourceUsageSnapshot(
        provider=provider,
        stage=stage,
        operation=operation,
        unit_type=unit_type,
        units_used=0,
        used_today=today_used,
        remaining_today=remaining_today,
        used_total=used_total,
        remaining_total=remaining_total,
        today_cap=today_cap,
        total_cap=total_cap,
    )


def check_resource_capacity(
    provider: str,
    *,
    stage: str,
    operation: str,
    units_requested: int = 1,
    unit_type: str | None = None,
) -> ResourceDecision:
    return _check_resource_capacity(
        provider,
        stage=stage,
        operation=operation,
        units_requested=units_requested,
        unit_type=unit_type,
        include_operation=True,
    )


def check_stage_resource_capacity(
    provider: str,
    *,
    stage: str,
    units_requested: int = 1,
    unit_type: str | None = None,
) -> ResourceDecision:
    return _check_resource_capacity(
        provider,
        stage=stage,
        operation="",
        units_requested=units_requested,
        unit_type=unit_type,
        include_operation=False,
    )


def _check_resource_capacity(
    provider: str,
    *,
    stage: str,
    operation: str,
    units_requested: int = 1,
    unit_type: str | None = None,
    include_operation: bool,
) -> ResourceDecision:
    unit_type = unit_type or _resource_unit_type(provider)

    if RESOURCE_MODEL == "eur":
        # Legacy compatibility path. Active enforcement should use credits/caps.
        if provider == "lusha":
            return ResourceDecision(
                allowed=not check_daily_budget(),
                provider=provider,
                stage=stage,
                operation=operation,
                unit_type=unit_type,
                units_requested=units_requested,
                reason="eur_daily_budget_exceeded" if check_daily_budget() else "",
            )
        if provider == "llm":
            return ResourceDecision(
                allowed=not check_api_cap("anthropic"),
                provider=provider,
                stage=stage,
                operation=operation,
                unit_type=unit_type,
                units_requested=units_requested,
                reason="eur_daily_budget_exceeded" if check_api_cap("anthropic") else "",
            )

    today_used = _sum_resource_usage(
        provider=provider,
        unit_type=unit_type,
        date_filter="date = ?",
        params=(_today_iso(),),
        stage=stage if stage else None,
        operation=operation if (include_operation and operation) else None,
    )
    used_total = _sum_resource_usage(
        provider=provider,
        unit_type=unit_type,
        date_filter="1=1",
        params=(),
        stage=stage if stage else None,
        operation=operation if (include_operation and operation) else None,
    )
    today_cap = _stage_cap(provider, stage, operation)
    total_cap = _total_cap(provider)

    if total_cap is not None and used_total + units_requested > total_cap:
        reason = f"{provider}_total_{unit_type}_exhausted"
        return ResourceDecision(
            allowed=False,
            provider=provider,
            stage=stage,
            operation=operation,
            unit_type=unit_type,
            units_requested=units_requested,
            reason=reason,
            used_today=today_used,
            remaining_today=max(0, today_cap - today_used) if today_cap is not None else None,
            used_total=used_total,
            remaining_total=max(0, total_cap - used_total),
            today_cap=today_cap,
            total_cap=total_cap,
        )

    if today_cap is not None and today_used + units_requested > today_cap:
        if provider == "lusha":
            normalized_stage = (stage or "").strip().lower()
            if normalized_stage == "prospecting":
                reason = "lusha_daily_prospecting_cap_exceeded"
            elif normalized_stage == "contact_discovery":
                reason = "lusha_daily_contact_cap_exceeded"
            else:
                reason = "lusha_daily_credit_cap_exceeded"
        elif provider == "llm" and operation == "email_generation":
            reason = "llm_daily_generation_cap_exceeded"
        elif provider == "llm" and stage == "personalization":
            reason = "llm_daily_personalization_cap_exceeded"
        else:
            reason = f"{provider}_daily_{unit_type}_cap_exceeded"
        return ResourceDecision(
            allowed=False,
            provider=provider,
            stage=stage,
            operation=operation,
            unit_type=unit_type,
            units_requested=units_requested,
            reason=reason,
            used_today=today_used,
            remaining_today=max(0, today_cap - today_used),
            used_total=used_total,
            remaining_total=max(0, total_cap - used_total) if total_cap is not None else None,
            today_cap=today_cap,
            total_cap=total_cap,
        )

    return ResourceDecision(
        allowed=True,
        provider=provider,
        stage=stage,
        operation=operation,
        unit_type=unit_type,
        units_requested=units_requested,
        used_today=today_used,
        remaining_today=max(0, today_cap - today_used) if today_cap is not None else None,
        used_total=used_total,
        remaining_total=max(0, total_cap - used_total) if total_cap is not None else None,
        today_cap=today_cap,
        total_cap=total_cap,
    )


def log_resource_event(
    decision: ResourceDecision,
    *,
    units_used: int | None = None,
) -> None:
    units = decision.units_requested if units_used is None else units_used
    if decision.allowed:
        remaining = decision.remaining_total if decision.remaining_total is not None else "n/a"
        print(
            f"[resource] provider={decision.provider} stage={decision.stage} "
            f"operation={decision.operation} used={units} remaining={remaining}"
        )
    else:
        print(
            f"[resource] block provider={decision.provider} reason={decision.reason} "
            f"stage={decision.stage} operation={decision.operation}"
        )


def log_api_call(
    service: str,
    call_count: int = 1,
    cost_eur: float = 0.0,
    *,
    stage: str = "legacy",
    operation: str = "legacy_api_call",
):
    """
    Legacy compatibility wrapper.

    New code should use record_resource_usage() directly.
    """
    provider = "llm" if service == "anthropic" else service
    record_resource_usage(
        provider,
        stage=stage,
        operation=operation,
        units_used=call_count,
        unit_type="calls" if provider == "llm" else _resource_unit_type(provider),
        metadata={"legacy_cost_eur": cost_eur, "service": service},
    )


def check_daily_budget() -> bool:
    """Legacy EUR budget compatibility wrapper."""
    if RESOURCE_MODEL != "eur":
        return False

    today = _today_iso()
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT SUM(cost_today_eur) FROM api_usage WHERE date = ?",
        (today,),
    )
    total = cursor.fetchone()[0]
    conn.close()
    if total is None:
        return False
    return total >= DAILY_BUDGET_EUR


def check_api_cap(service: str) -> bool:
    """
    Legacy cap wrapper. In credits mode this maps to the active resource model.
    """
    if RESOURCE_MODEL == "eur":
        today = _today_iso()
        caps = {
            "lusha": LUSHA_DAILY_CAP,
            "anthropic": ANTHROPIC_DAILY_CAP,
        }
        if service not in caps:
            return False
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT calls_today FROM api_usage WHERE service = ? AND date = ?",
            (service, today),
        )
        row = cursor.fetchone()
        conn.close()
        if not row:
            return False
        return row[0] >= caps[service]

    if service == "lusha":
        return not check_resource_capacity(
            "lusha",
            stage="legacy",
            operation="legacy_api_call",
            units_requested=1,
            unit_type="credits",
        ).allowed
    if service == "anthropic":
        return not check_resource_capacity(
            "llm",
            stage="personalization",
            operation="email_generation",
            units_requested=1,
            unit_type="calls",
        ).allowed
    return False


def reset_daily_usage(target_date: Optional[str] = None, service: Optional[str] = None) -> int:
    """Reset legacy api_usage rows for a date."""
    date_value = target_date or _today_iso()
    conn = get_connection()
    cursor = conn.cursor()
    if service:
        cursor.execute(
            "DELETE FROM api_usage WHERE date = ? AND service = ?",
            (date_value, service),
        )
    else:
        cursor.execute(
            "DELETE FROM api_usage WHERE date = ?",
            (date_value,),
        )
    deleted = cursor.rowcount or 0
    conn.commit()
    conn.close()
    return deleted


def get_resource_summary(period: str = "today") -> dict:
    """Return stage-aware resource usage summary."""
    conn = get_connection()
    cursor = conn.cursor()

    if period == "today":
        date_filter = "date = ?"
        params = (_today_iso(),)
    elif period == "week":
        date_filter = "date >= ?"
        params = ((date.today() - timedelta(days=7)).isoformat(),)
    elif period == "month":
        date_filter = "date >= ?"
        params = (date.today().replace(day=1).isoformat(),)
    else:
        date_filter = "1=1"
        params = ()

    cursor.execute(
        f"""
        SELECT provider, stage, operation, unit_type, SUM(units_used)
        FROM resource_usage
        WHERE {date_filter}
        GROUP BY provider, stage, operation, unit_type
        ORDER BY provider, stage, operation
        """,
        params,
    )
    rows = cursor.fetchall()
    conn.close()

    providers: dict[str, dict] = {}
    for provider, stage, operation, unit_type, units_used in rows:
        bucket = providers.setdefault(
            provider,
            {
                "unit_type": unit_type,
                "used": 0,
                "today_used": 0,
                "today_cap": _stage_cap(provider, stage, operation),
                "total_used": 0,
                "total_cap": _total_cap(provider),
                "remaining_today": None,
                "remaining_total": None,
                "by_stage": {},
                "by_operation": {},
            },
        )
        bucket["used"] += int(units_used or 0)
        bucket["total_used"] += int(units_used or 0)
        bucket["by_stage"][stage] = bucket["by_stage"].get(stage, 0) + int(units_used or 0)
        bucket["by_operation"][operation] = bucket["by_operation"].get(operation, 0) + int(units_used or 0)

    for provider, bucket in providers.items():
        today_snapshot = get_resource_snapshot(provider)
        bucket["today_used"] = today_snapshot.used_today
        bucket["today_cap"] = today_snapshot.today_cap
        bucket["remaining_today"] = today_snapshot.remaining_today
        bucket["total_used"] = today_snapshot.used_total
        bucket["total_cap"] = today_snapshot.total_cap
        bucket["remaining_total"] = today_snapshot.remaining_total

    for provider in ("lusha", "llm"):
        providers.setdefault(
            provider,
            {
                "unit_type": _resource_unit_type(provider),
                "used": 0,
                "today_used": 0,
                "today_cap": get_resource_snapshot(provider).today_cap,
                "total_used": 0,
                "total_cap": get_resource_snapshot(provider).total_cap,
                "remaining_today": get_resource_snapshot(provider).remaining_today,
                "remaining_total": get_resource_snapshot(provider).remaining_total,
                "by_stage": {},
                "by_operation": {},
            },
        )

    return {
        "period": period,
        "providers": providers,
    }


def get_cost_summary(period: str = "today") -> dict:
    """
    Legacy cost summary kept for dashboards and digests.
    """
    conn = get_connection()
    cursor = conn.cursor()

    if period == "today":
        date_filter = f"DATE(date) = '{_today_iso()}'"
    elif period == "week":
        week_start = (date.today() - timedelta(days=7)).isoformat()
        date_filter = f"date >= '{week_start}'"
    elif period == "month":
        month_start = date.today().replace(day=1).isoformat()
        date_filter = f"date >= '{month_start}'"
    else:
        date_filter = "1=1"

    cursor.execute(
        f"""
        SELECT service, SUM(calls_today) as calls, SUM(cost_today_eur) as cost
        FROM api_usage
        WHERE {date_filter}
        GROUP BY service
        ORDER BY cost DESC
        """
    )

    results = cursor.fetchall()
    conn.close()

    summary = {
        "period": period,
        "by_service": [],
        "total_calls": 0,
        "total_cost": 0.0,
    }

    for service, calls, cost in results:
        summary["by_service"].append(
            {
                "service": service,
                "calls": calls,
                "cost": round(cost, 2) if cost else 0.0,
            }
        )
        summary["total_calls"] += calls
        summary["total_cost"] += (cost or 0.0)

    summary["total_cost"] = round(summary["total_cost"], 2)
    return summary


def estimate_monthly_cost() -> dict:
    """Estimate monthly cost based on weekly average (legacy)."""
    week_cost = get_cost_summary("week")
    daily_average = week_cost["total_cost"] / 7 if week_cost["total_cost"] else 0.0
    monthly_estimate = daily_average * 30
    return {
        "daily_average": round(daily_average, 2),
        "monthly_estimate": round(monthly_estimate, 2),
        "projection": "on_track" if monthly_estimate < MONTHLY_BUDGET_EUR else "over_budget",
    }


def resource_summary_line(provider: str, stage: str, operation: str) -> str:
    snapshot = get_resource_snapshot(provider, stage=stage, operation=operation)
    total_remaining = snapshot.remaining_total if snapshot.remaining_total is not None else "n/a"
    return (
        f"provider={provider} stage={stage} operation={operation} "
        f"today={snapshot.used_today}/{snapshot.today_cap or 'n/a'} "
        f"total_remaining={total_remaining}"
    )


if __name__ == "__main__":
    today_summary = get_resource_summary("today")
    print(today_summary)
