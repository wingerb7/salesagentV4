"""
Lusha company search and enrich wrappers for prospecting_v2.

This module is intentionally thin: it owns the HTTP wrapper and the two public
helpers used by the prospecting flow, search() and enrich().
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import time
from typing import Any, Optional

import requests

from app.pipeline_v2.common.result import EnrichResult, SearchResult
from app.pipeline_v2.prospecting.company_search_filters import (
    CompanySearchPlanningError,
    build_company_search_payload,
    plan_company_search_request,
)
from monitoring.cost_tracker import (
    LUSHA_COMPANY_ENRICH_CREDIT_COST,
    LUSHA_COMPANY_SEARCH_CREDIT_COST,
    check_resource_capacity,
    log_resource_event,
    record_resource_usage,
)

LUSHA_COMPANY_SEARCH_URL = "https://api.lusha.com/prospecting/company/search"
LUSHA_COMPANY_ENRICH_URL = "https://api.lusha.com/prospecting/company/enrich"
LUSHA_CONTACT_SEARCH_URL = "https://api.lusha.com/prospecting/contact/search"
LUSHA_CONTACT_ENRICH_URL = "https://api.lusha.com/prospecting/contact/enrich"
DEFAULT_COMPANY_SEARCH_TIMEOUT_SECONDS = 20
DEFAULT_COMPANY_ENRICH_TIMEOUT_SECONDS = 20


@dataclass(slots=True)
class CompanySearchResponse:
    request_id: str = ""
    companies: list[dict] = field(default_factory=list)
    credits: int = 0
    shape_summary: dict[str, Any] = field(default_factory=dict)
    variant_probes: list[dict[str, Any]] = field(default_factory=list)
    error_category: str = ""
    status_code: Optional[int] = None
    response_text: str = ""
    response_json: Optional[dict] = None


@dataclass(slots=True)
class CompanyEnrichResponse:
    enriched: dict[str, dict] = field(default_factory=dict)
    raw_companies: list[dict] = field(default_factory=list)
    credits: int = 0
    error_category: str = ""
    status_code: Optional[int] = None
    response_text: str = ""
    response_json: Optional[dict] = None


class LushaCompanyClient:
    _TRANSIENT_5XX_RETRY_ATTEMPTS = 2
    _TRANSIENT_RETRY_BACKOFF_SECONDS = 1.0

    def __init__(self, api_key: str):
        self.api_key = api_key

    @staticmethod
    def build_headers(api_key: str) -> dict:
        return {"api_key": api_key, "Content-Type": "application/json"}

    def headers(self) -> dict:
        return self.build_headers(self.api_key)

    @staticmethod
    def classify_request_error(exc: requests.exceptions.RequestException) -> str:
        if isinstance(exc, requests.exceptions.Timeout):
            return "timeout"
        if isinstance(exc, requests.exceptions.ConnectionError):
            return "network"
        if isinstance(exc, requests.exceptions.HTTPError):
            status_code = exc.response.status_code if exc.response is not None else None
            if status_code in (401, 403):
                return "auth"
            if status_code == 429:
                return "rate_limit"
            if status_code and 500 <= status_code <= 599:
                return "upstream_5xx"
            return "http_error"
        return "request_error"

    @staticmethod
    def _log_credits(data: dict):
        billed = (data.get("billing") or {}).get("creditsCharged", 0) or data.get("creditsCharged", 0)
        try:
            credits = int(billed)
        except (TypeError, ValueError):
            credits = 0
        return credits

    @staticmethod
    def _should_retry_http_error(exc: requests.exceptions.RequestException) -> bool:
        if not isinstance(exc, requests.exceptions.HTTPError):
            return False
        response = getattr(exc, "response", None)
        status_code = response.status_code if response is not None else None
        return status_code is not None and 500 <= status_code <= 599

    def _post_json_with_retry(
        self,
        *,
        url: str,
        payload: dict,
        headers: dict,
        timeout: int,
        requests_module,
        retry_label: str,
    ):
        last_exc = None
        for attempt in range(self._TRANSIENT_5XX_RETRY_ATTEMPTS):
            try:
                response = requests_module.post(
                    url,
                    json=payload,
                    headers=headers,
                    timeout=timeout,
                )
                response.raise_for_status()
                return response
            except requests_module.HTTPError as exc:
                last_exc = exc
                if not self._should_retry_http_error(exc) or attempt >= self._TRANSIENT_5XX_RETRY_ATTEMPTS - 1:
                    raise

                response = getattr(exc, "response", None)
                status_code = response.status_code if response is not None else None
                print(
                    f"Lusha {retry_label} transient 5xx for retry "
                    f"({status_code}); retrying once in {self._TRANSIENT_RETRY_BACKOFF_SECONDS:.1f}s"
                )
                time.sleep(self._TRANSIENT_RETRY_BACKOFF_SECONDS)
            except requests_module.RequestException:
                raise

        if last_exc is not None:
            raise last_exc

    def search_companies(
        self,
        payload: dict,
        *,
        page: int = 0,
        requests_module=requests,
        summarize_response_shape_fn=None,
        capture_success_fn=None,
        capture_empty_fn=None,
        capture_failure_fn=None,
        probe_variants: Optional[list[tuple[str, dict]]] = None,
    ) -> CompanySearchResponse:
        decision = check_resource_capacity(
            "lusha",
            stage="prospecting",
            operation="company_search",
            units_requested=LUSHA_COMPANY_SEARCH_CREDIT_COST,
            unit_type="credits",
        )
        if not decision.allowed:
            log_resource_event(decision)
            if decision.stage == "prospecting":
                print(f"[prospecting] stopped_due_to_credit_cap used={decision.used_today}")
            return CompanySearchResponse(error_category=decision.reason)

        try:
            response = self._post_json_with_retry(
                url=LUSHA_COMPANY_SEARCH_URL,
                payload=payload,
                headers=self.headers(),
                timeout=DEFAULT_COMPANY_SEARCH_TIMEOUT_SECONDS,
                requests_module=requests_module,
                retry_label="company search",
            )
            data = response.json()
            shape_summary = summarize_response_shape_fn(data) if summarize_response_shape_fn else {}
            companies = data.get("companies") or data.get("data") or data.get("results") or []
            if companies and capture_success_fn is not None:
                capture_success_fn(
                    endpoint=LUSHA_COMPANY_SEARCH_URL,
                    payload=payload,
                    page=page,
                    response_json=data,
                    source="prospecting.search_companies",
                )
            elif not companies and capture_empty_fn is not None:
                capture_empty_fn(
                    endpoint=LUSHA_COMPANY_SEARCH_URL,
                    payload=payload,
                    page=page,
                    response_json=data,
                    source="prospecting.search_companies",
                )
            credits = self._log_credits(data)
            variant_probes: list[dict[str, Any]] = []
            if not companies and probe_variants:
                variant_probes = self.probe_search_variants(
                    probe_variants,
                    requests_module=requests_module,
                    summarize_response_shape_fn=summarize_response_shape_fn,
                )
            result = CompanySearchResponse(
                request_id=str(data.get("requestId") or "").strip(),
                companies=companies,
                credits=credits,
                shape_summary=shape_summary,
                variant_probes=variant_probes,
                response_json=data,
            )
            if credits > 0:
                snapshot = record_resource_usage(
                    "lusha",
                    stage="prospecting",
                    operation="company_search",
                    units_used=credits,
                    unit_type="credits",
                    metadata={"request_id": result.request_id, "page": page},
                )
                print(
                    f"[resource] provider=lusha stage=prospecting operation=company_search "
                    f"used={credits} remaining={snapshot.remaining_total if snapshot.remaining_total is not None else 'n/a'}"
                )
            return result
        except requests_module.HTTPError as exc:
            response_text = exc.response.text if exc.response is not None else str(exc)
            response_json = None
            status_code = exc.response.status_code if exc.response is not None else None
            if exc.response is not None:
                try:
                    response_json = exc.response.json()
                except Exception:
                    response_json = None
            if (
                capture_failure_fn is not None
                and status_code is not None
                and 500 <= status_code <= 599
            ):
                capture_failure_fn(
                    payload=payload,
                    page=page,
                    http_status=status_code,
                    response_text=response_text,
                    response_json=response_json,
                    source="prospecting.search_companies",
                )
            return CompanySearchResponse(
                error_category=self.classify_request_error(exc),
                status_code=status_code,
                response_text=response_text,
                response_json=response_json,
            )
        except requests_module.RequestException as exc:
            return CompanySearchResponse(
                error_category=self.classify_request_error(exc),
                response_text=str(exc),
            )

    def probe_search_variants(
        self,
        variants: list[tuple[str, dict]],
        *,
        requests_module=requests,
        summarize_response_shape_fn=None,
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for label, payload in variants:
            decision = check_resource_capacity(
                "lusha",
                stage="prospecting",
                operation="company_search",
                units_requested=LUSHA_COMPANY_SEARCH_CREDIT_COST,
                unit_type="credits",
            )
            if not decision.allowed:
                log_resource_event(decision)
                results.append(
                    {
                        "label": label,
                        "http_status": "blocked",
                        "result_count": 0,
                        "shape_summary": {},
                        "response_text": decision.reason,
                    }
                )
                continue
            try:
                response = requests_module.post(
                    LUSHA_COMPANY_SEARCH_URL,
                    json=payload,
                    headers=self.headers(),
                    timeout=DEFAULT_COMPANY_SEARCH_TIMEOUT_SECONDS,
                )
                status_code = response.status_code
                response_json = None
                response_text = ""
                try:
                    response_json = response.json()
                except Exception:
                    response_text = response.text[:1000]
                shape_summary = (
                    summarize_response_shape_fn(response_json)
                    if summarize_response_shape_fn and response_json is not None
                    else {}
                )
                result_count = shape_summary.get("result_count", 0) if shape_summary else 0
                credits = self._log_credits(response_json or {})
                if credits > 0:
                    snapshot = record_resource_usage(
                        "lusha",
                        stage="prospecting",
                        operation="company_search",
                        units_used=credits,
                        unit_type="credits",
                        metadata={"request_id": str((response_json or {}).get("requestId") or "").strip(), "probe_label": label},
                    )
                    print(
                        f"[resource] provider=lusha stage=prospecting operation=company_search "
                        f"used={credits} remaining={snapshot.remaining_total if snapshot.remaining_total is not None else 'n/a'}"
                    )
                results.append(
                    {
                        "label": label,
                        "http_status": status_code,
                        "result_count": result_count,
                        "shape_summary": shape_summary,
                        "response_text": response_text,
                    }
                )
            except requests_module.RequestException:
                results.append(
                    {
                        "label": label,
                        "http_status": "error",
                        "result_count": 0,
                        "shape_summary": {},
                        "response_text": "",
                    }
                )
        return results

    def enrich_companies(
        self,
        request_id: str,
        company_ids: list[str],
        *,
        requests_module=requests,
        capture_success_fn=None,
        capture_failure_fn=None,
        extract_company_id_fn=None,
    ) -> CompanyEnrichResponse:
        decision = check_resource_capacity(
            "lusha",
            stage="prospecting",
            operation="company_enrich",
            units_requested=LUSHA_COMPANY_ENRICH_CREDIT_COST,
            unit_type="credits",
        )
        if not decision.allowed:
            log_resource_event(decision)
            if decision.stage == "prospecting":
                print(f"[prospecting] stopped_due_to_credit_cap used={decision.used_today}")
            return CompanyEnrichResponse(error_category=decision.reason)

        clean_ids = [str(company_id).strip() for company_id in company_ids if str(company_id).strip()]
        if not request_id or not clean_ids:
            return CompanyEnrichResponse()

        payload = {"requestId": request_id, "companiesIds": clean_ids[:100]}
        try:
            response = self._post_json_with_retry(
                url=LUSHA_COMPANY_ENRICH_URL,
                payload=payload,
                headers=self.headers(),
                timeout=DEFAULT_COMPANY_ENRICH_TIMEOUT_SECONDS,
                requests_module=requests_module,
                retry_label="company enrich",
            )
            data = response.json()
            raw_companies = data.get("companies") or []
            if raw_companies and capture_success_fn is not None:
                capture_success_fn(
                    endpoint=LUSHA_COMPANY_ENRICH_URL,
                    payload=payload,
                    response_json=data,
                    source="prospecting.search_companies.enrich",
                )
            credits = self._log_credits(data)
            if credits > 0:
                snapshot = record_resource_usage(
                    "lusha",
                    stage="prospecting",
                    operation="company_enrich",
                    units_used=credits,
                    unit_type="credits",
                    metadata={"request_id": request_id, "company_ids": clean_ids[:100]},
                )
                print(
                    f"[resource] provider=lusha stage=prospecting operation=company_enrich "
                    f"used={credits} remaining={snapshot.remaining_total if snapshot.remaining_total is not None else 'n/a'}"
                )
            enriched = {}
            for item in raw_companies:
                company_id = (
                    extract_company_id_fn(
                        item.get("companyId"),
                        item.get("id"),
                        (item.get("company") or {}).get("companyId"),
                        (item.get("company") or {}).get("id"),
                    )
                    if extract_company_id_fn is not None
                    else str(item.get("companyId") or item.get("id") or "").strip()
                )
                if company_id:
                    enriched[company_id] = item
            return CompanyEnrichResponse(
                enriched=enriched,
                raw_companies=raw_companies,
                credits=credits,
                response_json=data,
            )
        except requests_module.HTTPError as exc:
            response_text = exc.response.text if exc.response is not None else str(exc)
            response_json = None
            status_code = exc.response.status_code if exc.response is not None else None
            if exc.response is not None:
                try:
                    response_json = exc.response.json()
                except Exception:
                    response_json = None
            if (
                capture_failure_fn is not None
                and status_code is not None
                and 500 <= status_code <= 599
            ):
                capture_failure_fn(
                    payload=payload,
                    page=0,
                    http_status=status_code,
                    response_text=response_text,
                    response_json=response_json,
                    source="prospecting.search_companies.enrich",
                )
            return CompanyEnrichResponse(
                error_category=self.classify_request_error(exc),
                status_code=status_code,
                response_text=response_text,
                response_json=response_json,
            )
        except requests_module.RequestException as exc:
            return CompanyEnrichResponse(
                error_category=self.classify_request_error(exc),
                response_text=str(exc),
            )


def _build_search_payload(profile: dict, variant: dict, page: int, *, api_key: str | None = None) -> dict:
    return build_company_search_payload(profile, variant, page, api_key=api_key)


def search(profile: dict, variant: dict, page: int, *, api_key: str) -> SearchResult:
    """Search Lusha for companies matching a profile variant."""
    client = LushaCompanyClient(api_key)
    plan = plan_company_search_request(profile, variant, page, api_key=api_key)
    if plan.skip_reason:
        print(
            f"[prospecting-v2:debug] lusha_company_search_skipped "
            f"profile={profile.get('name', '')} "
            f"variant={variant.get('label', '')} "
            f"search_mode={plan.search_mode} "
            f"filters={plan.filters_summary} "
            f"size_resolution={plan.size_resolution_summary or 'none'} "
            f"location_resolution={plan.location_resolution_summary or 'none'} "
            f"industry_resolution={plan.industry_resolution_summary or 'none'} "
            f"industry_resolution_succeeded={str(plan.industry_resolution_succeeded).lower()} "
            f"emitted=none "
            f"skip_reason={plan.skip_reason}"
        )
        return SearchResult(error=plan.skip_reason)

    if plan.payload is None:
        raise CompanySearchPlanningError("company_search_payload_unavailable", plan=plan)

    payload = plan.payload
    payload_log = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    print(
        f"[prospecting-v2:debug] lusha_company_search_request "
        f"profile={profile.get('name', '')} "
        f"variant={variant.get('label', '')} "
        f"search_mode={plan.search_mode} "
        f"filters={plan.filters_summary} "
        f"size_resolution={plan.size_resolution_summary or 'none'} "
        f"location_resolution={plan.location_resolution_summary or 'none'} "
        f"industry_resolution={plan.industry_resolution_summary or 'none'} "
        f"industry_resolution_succeeded={str(plan.industry_resolution_succeeded).lower()} "
        f"emitted={','.join(plan.emitted_fields) if plan.emitted_fields else 'none'} "
        f"payload={payload_log}"
    )
    resp = client.search_companies(payload, page=page)
    response_excerpt = " ".join((resp.response_text or "").split())[:200]
    if resp.error_category:
        print(
            f"[prospecting-v2:debug] lusha_company_search_failed "
            f"profile={profile.get('name', '')} "
            f"variant={variant.get('label', '')} "
            f"page={page} "
            f"status={resp.status_code or 'n/a'} "
            f"error={resp.error_category} "
            f"response={response_excerpt or 'n/a'}"
        )
    else:
        print(
            f"[prospecting-v2:debug] lusha_company_search_ok "
            f"profile={profile.get('name', '')} "
            f"variant={variant.get('label', '')} "
            f"page={page} "
            f"raw_results={len(resp.companies)} "
            f"request_id={resp.request_id or 'n/a'}"
        )
    return SearchResult(
        request_id=resp.request_id,
        companies=resp.companies,
        error=resp.error_category,
    )


def enrich(request_id: str, company_ids: list[str], *, api_key: str) -> EnrichResult:
    """Enrich a batch of companies from a prior search."""
    client = LushaCompanyClient(api_key)
    resp = client.enrich_companies(request_id, company_ids)
    return EnrichResult(
        enriched=resp.enriched,
        error=resp.error_category,
    )
