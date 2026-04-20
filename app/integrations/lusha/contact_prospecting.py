from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Optional

import requests

from app.pipeline_v2.prospecting.client import (
    LUSHA_CONTACT_ENRICH_URL,
    LUSHA_CONTACT_SEARCH_URL,
    LushaCompanyClient,
)
from monitoring.cost_tracker import (
    LUSHA_CONTACT_ENRICH_CREDIT_COST,
    LUSHA_CONTACT_SEARCH_CREDIT_COST,
    check_stage_resource_capacity,
    log_resource_event,
    record_resource_usage,
)


@dataclass(slots=True)
class ContactSearchResponse:
    request_id: str = ""
    contacts: list[dict] = field(default_factory=list)
    billed_calls: int = 0
    error_category: str = ""
    status_code: Optional[int] = None
    response_text: str = ""
    response_json: Optional[dict] = None


@dataclass(slots=True)
class ContactEnrichResponse:
    contacts: dict[str, dict] = field(default_factory=dict)
    billed_calls: int = 0
    error_category: str = ""
    status_code: Optional[int] = None
    response_text: str = ""
    response_json: Optional[dict] = None


class LushaContactProspectingClient:
    _TRANSIENT_5XX_RETRY_ATTEMPTS = 2
    _TRANSIENT_RETRY_BACKOFF_SECONDS = 1.0
    _HOURLY_RATE_LIMIT_MARKERS = (
        "hourly api rate limit exceeded",
        "hourly rate limit exceeded",
    )
    _REVEAL_EMAILS = True
    _REVEAL_PHONES = False

    def __init__(self, api_key: str):
        self.api_key = api_key

    @staticmethod
    def build_headers(api_key: str) -> dict:
        return LushaCompanyClient.build_headers(api_key)

    @staticmethod
    def classify_request_error(exc: requests.exceptions.RequestException) -> str:
        if isinstance(exc, requests.exceptions.HTTPError):
            response = getattr(exc, "response", None)
            status_code = response.status_code if response is not None else None
            if status_code == 429:
                response_text = ""
                if response is not None:
                    try:
                        response_json = response.json()
                    except Exception:
                        response_json = None
                    else:
                        response_text = " ".join(
                            str(response_json.get(key) or "")
                            for key in ("message", "error", "detail")
                        )
                if not response_text and response is not None:
                    response_text = getattr(response, "text", "") or ""
                normalized_text = response_text.lower()
                if any(marker in normalized_text for marker in LushaContactProspectingClient._HOURLY_RATE_LIMIT_MARKERS):
                    return "hourly_rate_limit_exceeded"
                return "rate_limit_exceeded"
        return LushaCompanyClient.classify_request_error(exc)

    @classmethod
    def _should_retry_http_error(cls, exc: requests.exceptions.RequestException) -> bool:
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

    @staticmethod
    def _normalize_job_titles(job_title: str | Iterable[str]) -> list[str]:
        if isinstance(job_title, str):
            candidates = [job_title]
        else:
            candidates = [str(item) for item in job_title]

        normalized: list[str] = []
        seen: set[str] = set()
        for candidate in candidates:
            clean = candidate.strip()
            if not clean or clean in seen:
                continue
            seen.add(clean)
            normalized.append(clean)
        return normalized

    @staticmethod
    def _extract_credits_charged(data: dict) -> int:
        billed = (data.get("billing") or {}).get("creditsCharged")
        if billed is None:
            billed = data.get("creditsCharged")
        try:
            return int(billed) if billed is not None else 0
        except Exception:
            return 0

    @staticmethod
    def _extract_credit_charge_details(data: dict) -> tuple[int, str]:
        billing = data.get("billing") or {}
        if billing and billing.get("creditsCharged") is not None:
            return LushaContactProspectingClient._extract_credits_charged(data), "billing.creditsCharged"
        if data.get("creditsCharged") is not None:
            return LushaContactProspectingClient._extract_credits_charged(data), "response.creditsCharged"
        if billing:
            return 0, "billing.present_without_creditsCharged"
        return 0, "provider_credits_unknown"

    def search(
        self,
        company_domain: str,
        job_title: str | Iterable[str],
        *,
        log_api_call_fn=None,
        pricing: Optional[dict[str, float]] = None,
        capture_search_failure_context_fn=None,
        requests_module=requests,
    ) -> ContactSearchResponse:
        job_titles = self._normalize_job_titles(job_title)
        if not job_titles:
            return ContactSearchResponse()

        decision = check_stage_resource_capacity(
            "lusha",
            stage="contact_discovery",
            units_requested=LUSHA_CONTACT_SEARCH_CREDIT_COST,
            unit_type="credits",
        )
        if not decision.allowed:
            log_resource_event(replace(decision, operation="contact_search"))
            return ContactSearchResponse(error_category=decision.reason)

        payload = {
            "pages": {"page": 0, "size": 10},
            "filters": {
                "contacts": {"include": {"jobTitles": job_titles}},
                "companies": {"include": {"domains": [company_domain]}},
            },
        }
        try:
            response = self._post_json_with_retry(
                url=LUSHA_CONTACT_SEARCH_URL,
                payload=payload,
                headers=self.build_headers(self.api_key),
                timeout=15,
                requests_module=requests_module,
                retry_label=f"search for {company_domain} ({' | '.join(job_titles[:4])})",
            )
            data = response.json()
            billed = ((data.get("billing") or {}).get("creditsCharged"))
            try:
                billed_calls = int(billed) if billed is not None else 1
            except Exception:
                billed_calls = 1
            if billed_calls > 0:
                snapshot = record_resource_usage(
                    "lusha",
                    stage="contact_discovery",
                    operation="contact_search",
                    units_used=billed_calls,
                    unit_type="credits",
                    metadata={"request_id": str(data.get("requestId") or "").strip(), "company_domain": company_domain},
                )
                print(
                    f"[resource] provider=lusha stage=contact_discovery operation=contact_search "
                    f"used={billed_calls} remaining={snapshot.remaining_total if snapshot.remaining_total is not None else 'n/a'}"
                )
            return ContactSearchResponse(
                request_id=str(data.get("requestId") or "").strip(),
                contacts=data.get("data") or [],
                billed_calls=billed_calls,
                response_json=data,
            )
        except requests_module.RequestException as exc:
            status_code = exc.response.status_code if getattr(exc, "response", None) is not None else None
            response_text = exc.response.text if getattr(exc, "response", None) is not None else str(exc)
            response_json = None
            if getattr(exc, "response", None) is not None:
                try:
                    response_json = exc.response.json()
                except Exception:
                    response_json = None
            if (
                capture_search_failure_context_fn is not None
                and isinstance(exc, requests_module.HTTPError)
                and status_code is not None
                and 500 <= status_code <= 599
            ):
                capture_search_failure_context_fn(
                    payload=payload,
                    page=payload.get("pages", {}).get("page", 0),
                    http_status=status_code,
                    response_text=response_text,
                    response_json=response_json,
                    source="contact_discovery.lusha_search",
                )
            return ContactSearchResponse(
                error_category=self.classify_request_error(exc),
                status_code=status_code,
                response_text=response_text,
                response_json=response_json,
            )

    def enrich(
        self,
        request_id: str,
        contact_ids: list[str],
        *,
        log_api_call_fn=None,
        pricing: Optional[dict[str, float]] = None,
        company_name: str = "",
        enrich_attempts: int = 0,
        requests_module=requests,
    ) -> ContactEnrichResponse:
        decision = check_stage_resource_capacity(
            "lusha",
            stage="contact_discovery",
            units_requested=LUSHA_CONTACT_ENRICH_CREDIT_COST,
            unit_type="credits",
        )
        if not decision.allowed:
            print(
                f"[contact-discovery][enrich] endpoint={LUSHA_CONTACT_ENRICH_URL} "
                f"company={company_name or 'unknown'} request_id={request_id} "
                f"requested_contact_ids_count={len(contact_ids)} "
                f"reveal_emails={str(self._REVEAL_EMAILS).lower()} "
                f"reveal_phones={str(self._REVEAL_PHONES).lower()} "
                f"response_contacts_count=0 "
                f"tracker_units_recorded=0 enrich_attempts={enrich_attempts} "
                f"provider_reported_credits_charged=0 pricing_basis=blocked:{decision.reason} "
                f"blocked_reason={decision.reason}"
            )
            log_resource_event(replace(decision, operation="contact_enrich"))
            return ContactEnrichResponse(error_category=decision.reason)

        if not request_id or not contact_ids:
            return ContactEnrichResponse()

        reveal_emails = self._REVEAL_EMAILS
        reveal_phones = self._REVEAL_PHONES
        # Lusha contact-enrich supports per-datapoint reveals on Unified Credits.
        # We request email-only here so phone data is not revealed when the plan honors the flags.
        payload = {
            "requestId": request_id,
            "contactIds": contact_ids,
            "revealEmails": reveal_emails,
            "revealPhones": reveal_phones,
        }
        try:
            response = self._post_json_with_retry(
                url=LUSHA_CONTACT_ENRICH_URL,
                payload=payload,
                headers=self.build_headers(self.api_key),
                timeout=20,
                requests_module=requests_module,
                retry_label=f"enrich for {request_id}",
            )
            data = response.json()
            billed_calls, pricing_basis = self._extract_credit_charge_details(data)
            response_contacts = data.get("contacts") or []
            response_contacts_count = len(response_contacts)
            tracker_units_recorded = 0
            tracker_used_total_after_call = None
            if billed_calls > 0:
                snapshot = record_resource_usage(
                    "lusha",
                    stage="contact_discovery",
                    operation="contact_enrich",
                    units_used=billed_calls,
                    unit_type="credits",
                    metadata={
                        "request_id": request_id,
                        "company_name": company_name,
                        "requested_contact_ids_count": len(contact_ids),
                        "response_contacts_count": response_contacts_count,
                        "provider_reported_credits_charged": billed_calls,
                        "pricing_basis": pricing_basis,
                        "enrich_attempts": enrich_attempts,
                        "reveal_emails": reveal_emails,
                        "reveal_phones": reveal_phones,
                    },
                )
                tracker_units_recorded = snapshot.units_used
                tracker_used_total_after_call = snapshot.used_total
                print(
                    f"[resource] provider=lusha stage=contact_discovery operation=contact_enrich "
                    f"tracker_units_recorded={tracker_units_recorded} "
                    f"tracker_used_total_after_call={tracker_used_total_after_call} "
                    f"remaining={snapshot.remaining_total if snapshot.remaining_total is not None else 'n/a'}"
                )
            pricing_note = pricing_basis if billed_calls > 0 else f"{pricing_basis or 'provider_credits_unknown'}"
            if billed_calls == 0 and response_contacts_count > 0:
                pricing_note = f"{pricing_note}|contacts_returned_without_charge"
            print(
                f"[contact-discovery][enrich] endpoint={LUSHA_CONTACT_ENRICH_URL} "
                f"company={company_name or 'unknown'} request_id={request_id} "
                f"requested_contact_ids_count={len(contact_ids)} "
                f"reveal_emails={str(reveal_emails).lower()} "
                f"reveal_phones={str(reveal_phones).lower()} "
                f"response_contacts_count={response_contacts_count} "
                f"tracker_units_recorded={tracker_units_recorded} tracker_used_total_after_call={tracker_used_total_after_call or 0} "
                f"enrich_attempts={enrich_attempts} provider_reported_credits_charged={billed_calls} "
                f"pricing_basis={pricing_note}"
            )

            contacts = {}
            for contact in response_contacts:
                contact_id = str(contact.get("id") or "").strip()
                if contact_id:
                    contacts[contact_id] = contact

            return ContactEnrichResponse(
                contacts=contacts,
                billed_calls=billed_calls,
                response_json=data,
            )
        except requests_module.RequestException as exc:
            status_code = exc.response.status_code if getattr(exc, "response", None) is not None else None
            response_text = exc.response.text if getattr(exc, "response", None) is not None else str(exc)
            response_json = None
            if getattr(exc, "response", None) is not None:
                try:
                    response_json = exc.response.json()
                except Exception:
                    response_json = None
            print(
                f"[contact-discovery][enrich] endpoint={LUSHA_CONTACT_ENRICH_URL} "
                f"company={company_name or 'unknown'} request_id={request_id} "
                f"requested_contact_ids_count={len(contact_ids)} "
                f"reveal_emails={str(reveal_emails).lower()} "
                f"reveal_phones={str(reveal_phones).lower()} "
                f"response_contacts_count=0 "
                f"tracker_units_recorded=0 tracker_used_total_after_call=0 enrich_attempts={enrich_attempts} "
                f"provider_reported_credits_charged=0 pricing_basis=error_response "
                f"error_category={self.classify_request_error(exc)}"
            )
            return ContactEnrichResponse(
                error_category=self.classify_request_error(exc),
                status_code=status_code,
                response_text=response_text,
                response_json=response_json,
            )

    @staticmethod
    def extract_email(enriched_contact: dict) -> str:
        """Extract first work email from /prospecting/contact/enrich response."""
        data = (enriched_contact or {}).get("data") or {}
        addresses = data.get("emailAddresses") or []
        for item in addresses:
            email_value = (item.get("email") or "").strip().lower()
            if email_value:
                return email_value
        return ""
