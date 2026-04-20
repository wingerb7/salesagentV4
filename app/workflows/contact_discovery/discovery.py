from __future__ import annotations

import uuid
from dataclasses import replace
from types import SimpleNamespace
from typing import Callable, Iterable, Tuple

import config
from config import (
    COMPANY_CONTACT_LIMIT,
    DB_PATH,
    LUSHA_API_KEY,
    get_active_countries,
)
from monitoring.cost_tracker import (
    LUSHA_CONTACT_ENRICH_CREDIT_COST,
    LUSHA_CONTACT_SEARCH_CREDIT_COST,
    PRICING,
    check_api_cap,
    check_daily_budget,
    get_cost_summary,
    get_resource_summary,
    check_stage_resource_capacity,
    log_api_call,
)
from app.domain.companies import signal_gate
from app.domain.companies.lusha_metadata import enrich_company_from_lusha
from app.domain.leads import reuse as lead_reuse
from app.domain.leads.contact_application import apply_contact
from app.domain.leads.contact_selection import select_best_contact
from app.domain.signals import linking as signal_linking
from app.integrations.lusha.contact_prospecting import LushaContactProspectingClient
from app.workflows.contact_discovery import diagnostics
from app.workflows.contact_discovery.company_queue import (
    evaluate_company_run_guard,
    evaluate_stop_condition,
    get_qualified_company_queue,
    has_pending_contact_discovery_work,
    normalize_contact_discovery_scope,
)

_STAGE_HARD_STOP_REASONS = {
    "lusha_enrich_unavailable",
    "lusha_hourly_rate_limit_exceeded",
    "lusha_rate_limit_exceeded",
}


def _contact_discovery_resource_checker() -> object:
    search_decision = check_stage_resource_capacity(
        "lusha",
        stage="contact_discovery",
        units_requested=LUSHA_CONTACT_SEARCH_CREDIT_COST,
        unit_type="credits",
    )
    if not search_decision.allowed:
        return replace(search_decision, operation="contact_search")

    enrich_decision = check_stage_resource_capacity(
        "lusha",
        stage="contact_discovery",
        units_requested=LUSHA_CONTACT_ENRICH_CREDIT_COST,
        unit_type="credits",
    )
    if not enrich_decision.allowed:
        return replace(enrich_decision, operation="contact_enrich")

    return search_decision


def _country_blocked_selection_result(company) -> SimpleNamespace:
    return SimpleNamespace(
        raw_domain=company.domain,
        canonical_domain=company.domain,
        lookup_domain=company.domain,
        domain_resolution_reason="country_blocked",
        suspicious_domain=False,
        raw_contacts_count=0,
        contacts_after_filter_count=0,
        selected_for_enrich_count=0,
        enrich_attempted_count=0,
        enrich_success_count=0,
        candidates_considered=0,
        matched_no_email_count=0,
        usable_contacts_found=0,
        top_contact_titles_seen=(),
        top_adjacent_titles_seen=(),
        top_contact_filter_reasons=(),
        matched_titles=(),
        primary_titles_matched=(),
        fallback_titles_matched=(),
        persona_match_type="",
        title_filter_primary_miss=False,
        fallback_persona_pass_used=False,
        fallback_used=False,
        stop_reason="",
        resource_block_reason="",
        request_id="",
        skip_reasons=(),
    )


def _missing_domain_selection_result(company) -> SimpleNamespace:
    return SimpleNamespace(
        raw_domain=company.domain,
        canonical_domain=company.domain,
        lookup_domain=company.domain,
        domain_resolution_reason="missing_invalid_domain",
        suspicious_domain=False,
        raw_contacts_count=0,
        contacts_after_filter_count=0,
        selected_for_enrich_count=0,
        enrich_attempted_count=0,
        enrich_success_count=0,
        candidates_considered=0,
        matched_no_email_count=0,
        usable_contacts_found=0,
        top_contact_titles_seen=(),
        top_adjacent_titles_seen=(),
        top_contact_filter_reasons=(),
        matched_titles=(),
        primary_titles_matched=(),
        fallback_titles_matched=(),
        persona_match_type="",
        title_filter_primary_miss=False,
        fallback_persona_pass_used=False,
        fallback_used=False,
        stop_reason="",
        resource_block_reason="",
        request_id="",
        skip_reasons=(),
    )


class ContactDiscoveryWorkflow:
    def __init__(
        self,
        *,
        db_path: str,
        lusha_key: str,
        title_priority: Iterable[Iterable[str]],
        active_outreach_statuses: Iterable[str],
        actionable_email_statuses: Iterable[str],
        actionable_review_statuses: Iterable[str],
        contact_limit: int,
        budget_checker: Callable[[], bool] | None = None,
        api_cap_checker: Callable[[str], bool] | None = None,
        cost_summary_getter: Callable[[str], dict] | None = None,
        resource_checker: Callable[[], object] | None = None,
        resource_summary_getter: Callable[[], dict] | None = None,
        enrich_company_from_lusha_fn: Callable[..., dict],
        log_api_call_fn: Callable[..., object],
        pricing: dict[str, float],
        prefer_current_run: bool | None = None,
    ):
        del db_path
        self.lusha_key = lusha_key
        self.title_priority = tuple(tuple(group) for group in title_priority)
        self.active_outreach_statuses = tuple(active_outreach_statuses)
        self.actionable_email_statuses = tuple(actionable_email_statuses)
        self.actionable_review_statuses = tuple(actionable_review_statuses)
        self.contact_limit = int(contact_limit)
        self.budget_checker = budget_checker
        self.api_cap_checker = api_cap_checker
        self.cost_summary_getter = cost_summary_getter or (lambda _period: {"total_cost": 0.0})
        self.resource_checker = resource_checker or _contact_discovery_resource_checker
        self.resource_summary_getter = resource_summary_getter or get_resource_summary
        self.enrich_company_from_lusha = enrich_company_from_lusha_fn
        self.contact_client = LushaContactProspectingClient(lusha_key)
        self.log_api_call = log_api_call_fn
        self.pricing = pricing
        self.prefer_current_run = bool(
            getattr(config, "CONTACT_DISCOVERY_PREFER_CURRENT_RUN", False)
            if prefer_current_run is None
            else prefer_current_run
        )
        self.contact_discovery_scope = normalize_contact_discovery_scope(
            getattr(config, "CONTACT_DISCOVERY_SCOPE", "current_run_first")
        )
        self.max_companies_per_run = max(
            0,
            int(getattr(config, "CONTACT_DISCOVERY_MAX_COMPANIES_PER_RUN", 10) or 0),
        )
        self.current_run_id = ""
        self.stats = {
            "companies_processed": 0,
            "contacts_found": 0,
            "contacts_skipped": 0,
            "duplicates": 0,
            "api_errors": 0,
            "stopped_by_resource": False,
            "stopped_by_budget": False,
            "skip_reasons": {},
            "processed_scope_counts": {"current_run": 0, "backlog": 0},
            "companies_processed_current_run": 0,
            "companies_processed_backlog": 0,
            "contacts_found_current_run": 0,
            "contacts_found_backlog": 0,
            "contacts_skipped_current_run": 0,
            "contacts_skipped_backlog": 0,
            "accepted_current_run_total": 0,
            "accepted_current_run_already_in_sequence": 0,
            "accepted_current_run_existing_draft_flow": 0,
            "accepted_current_run_contact_attemptable": 0,
            "accepted_current_run_contact_attempted": 0,
            "accepted_current_run_new_contact_found": 0,
            "accepted_current_run_reused_existing_contact": 0,
            "accepted_current_run_signal_ready": 0,
            "accepted_current_run_new_draft_created": 0,
            "accepted_current_run_queue_considered": 0,
            "accepted_current_run_queue_queued": 0,
            "accepted_current_run_queue_skipped": 0,
            "accepted_backlog_total": 0,
            "accepted_backlog_already_in_sequence": 0,
            "accepted_backlog_existing_draft_flow": 0,
            "accepted_backlog_contact_attemptable": 0,
            "accepted_backlog_contact_attempted": 0,
            "accepted_backlog_new_contact_found": 0,
            "accepted_backlog_reused_existing_contact": 0,
            "accepted_backlog_signal_ready": 0,
            "accepted_backlog_new_draft_created": 0,
            "activation_mode_signal_based": 0,
            "activation_mode_no_signal_fallback": 0,
            "queue_priority_bucket_counts": {},
            "queue_priority_class_counts": {},
            "enrich_attempts_total": 0,
            "enrich_attempts_usable_contact": 0,
            "enrich_attempts_matched_no_email": 0,
            "usable_contact_yield": 0.0,
        }
        self.debug_records: list[dict] = []

    def _refresh_commercial_funnel_stats(self) -> None:
        """Derive commercial funnel metrics from collected debug rows."""
        for scope in ("current_run", "backlog"):
            scope_records = [
                record
                for record in self.debug_records
                if record.get("company_source") == scope
            ]
            already_in_sequence = sum(
                1
                for record in scope_records
                if record.get("contact_queue_skipped_reason") == "already_in_active_sequence"
            )
            existing_draft_flow = sum(
                1
                for record in scope_records
                if record.get("contact_queue_skipped_reason") == "existing_draft_flow"
            )
            contact_attemptable = sum(1 for record in scope_records if record.get("contact_discovery_attempted"))
            contact_attempted = sum(
                1
                for record in scope_records
                if record.get("contact_discovery_attempted") and record.get("contact_application_status") != ""
            )
            new_contact_found = sum(
                1 for record in scope_records if record.get("contact_application_status") == "created"
            )
            reused_existing_contact = sum(
                1 for record in scope_records if record.get("contact_application_status") == "reused"
            )
            signal_ready = new_contact_found + reused_existing_contact

            self.stats[f"accepted_{scope}_total"] = len(scope_records)
            self.stats[f"accepted_{scope}_already_in_sequence"] = already_in_sequence
            self.stats[f"accepted_{scope}_existing_draft_flow"] = existing_draft_flow
            self.stats[f"accepted_{scope}_contact_attemptable"] = contact_attemptable
            self.stats[f"accepted_{scope}_contact_attempted"] = contact_attempted
            self.stats[f"accepted_{scope}_new_contact_found"] = new_contact_found
            self.stats[f"accepted_{scope}_reused_existing_contact"] = reused_existing_contact
            self.stats[f"accepted_{scope}_signal_ready"] = signal_ready
            self.stats[f"accepted_{scope}_new_draft_created"] = new_contact_found
            if scope == "current_run":
                self.stats["accepted_current_run_queue_considered"] = len(scope_records)
                self.stats["accepted_current_run_queue_queued"] = sum(
                    1 for record in scope_records if record.get("queued_for_contact_discovery")
                )
                self.stats["accepted_current_run_queue_skipped"] = sum(
                    1 for record in scope_records if not record.get("queued_for_contact_discovery")
                )

        activation_mode_signal_based = sum(
            1
            for record in self.debug_records
            if record.get("activation_mode") == "signal_based" and record.get("contact_discovery_attempted")
        )
        activation_mode_no_signal_fallback = sum(
            1
            for record in self.debug_records
            if record.get("activation_mode") == "no_signal_fallback" and record.get("contact_discovery_attempted")
        )
        enrich_attempts_total = sum(int(record.get("enrich_attempted_count", 0) or 0) for record in self.debug_records)
        matched_no_email = sum(int(record.get("matched_no_email_count", 0) or 0) for record in self.debug_records)
        usable_contact_found = sum(
            1
            for record in self.debug_records
            if record.get("contact_application_status") in {"created", "reused"}
        )

        self.stats["activation_mode_signal_based"] = activation_mode_signal_based
        self.stats["activation_mode_no_signal_fallback"] = activation_mode_no_signal_fallback
        self.stats["enrich_attempts_total"] = enrich_attempts_total
        self.stats["enrich_attempts_usable_contact"] = usable_contact_found
        self.stats["enrich_attempts_matched_no_email"] = matched_no_email
        self.stats["usable_contact_yield"] = (
            (usable_contact_found / enrich_attempts_total) if enrich_attempts_total else 0.0
        )

    @staticmethod
    def _queue_priority_class(queue_priority_bucket: str) -> str:
        if queue_priority_bucket in {"already_in_active_sequence", "existing_draft_flow"}:
            return "deprioritized_existing_flow"
        if queue_priority_bucket in {"new_attemptable", "backlog_reuse"}:
            return queue_priority_bucket
        return "unknown"

    def _record_queue_priority_bucket(self, queue_priority_bucket: str) -> None:
        bucket = queue_priority_bucket or "unknown"
        queue_priority_buckets = self.stats.setdefault("queue_priority_bucket_counts", {})
        queue_priority_buckets[bucket] = queue_priority_buckets.get(bucket, 0) + 1

        queue_priority_class = self._queue_priority_class(bucket)
        queue_priority_classes = self.stats.setdefault("queue_priority_class_counts", {})
        queue_priority_classes[queue_priority_class] = queue_priority_classes.get(queue_priority_class, 0) + 1

    @staticmethod
    def _contact_intake_reason(queue_priority_bucket: str, run_guard, company_domain: str) -> tuple[str, str]:
        if not str(company_domain or "").strip():
            return "skipped", "missing_invalid_domain"
        if not run_guard.should_process:
            return "skipped", run_guard.skip_reason or "unknown"
        if queue_priority_bucket == "backlog_reuse":
            return "queued", "backlog_reuse"
        if queue_priority_bucket == "new_attemptable":
            return "queued", "new_attemptable"
        return "queued", queue_priority_bucket or "queued"

    @staticmethod
    def _log_contact_intake(*, company_name: str, company_source: str, decision: str, reason: str) -> None:
        print(
            "contact_intake "
            f"company={company_name} source={company_source} "
            f"decision={decision} reason={reason}"
        )

    def has_pending_work(self) -> bool:
        return has_pending_contact_discovery_work(
            scope=self.contact_discovery_scope,
            limit=self.max_companies_per_run,
        )

    def process_qualified_companies(self) -> Tuple[int, int]:
        """
        Process all qualified companies to find contacts.
        """
        self.stats["processed_scope_counts"] = {"current_run": 0, "backlog": 0}
        active_countries = get_active_countries()
        repaired = lead_reuse.repair_stale_signal_ready_leads(
            actionable_email_statuses=self.actionable_email_statuses,
            actionable_review_statuses=self.actionable_review_statuses,
        )
        if repaired:
            print(f"  🧹 Repaired {repaired} stale signal_ready lead(s) with no actionable email sequence")

        backfilled = signal_linking.backfill_missing_signal_links()
        if backfilled:
            print(f"  🔗 Backfilled signal_id on {backfilled} existing contact_found leads")
        linked_synced = signal_linking.sync_signal_link_status()
        if linked_synced:
            print(f"  🔗 Synced signal status to linked for {linked_synced} signal(s)")

        for company in get_qualified_company_queue(
            limit=self.max_companies_per_run,
            scope=self.contact_discovery_scope,
            prefer_current_run=self.prefer_current_run,
        ):
            company_country = (company.country or "").strip().upper()
            company_source = (getattr(company, "company_source", "") or "unknown").strip().lower()
            queue_priority_bucket = (getattr(company, "queue_priority_bucket", "") or "unknown").strip().lower()
            queue_priority_class = self._queue_priority_class(queue_priority_bucket)
            self._record_queue_priority_bucket(queue_priority_bucket)
            scope_key = company_source if company_source in {"current_run", "backlog"} else "unknown"
            if company_source not in self.stats["processed_scope_counts"]:
                self.stats["processed_scope_counts"][company_source] = 0
            self.stats["processed_scope_counts"][company_source] += 1
            print(
                f"[queue] company={company.name} source={company_source} "
                f"queue_priority_bucket={queue_priority_bucket} "
                f"queue_priority_class={queue_priority_class}"
            )
            if company_source == "current_run":
                self.stats["accepted_current_run_queue_considered"] += 1
            stop_decision = evaluate_stop_condition(
                resource_checker=self.resource_checker,
                resource_summary_getter=self.resource_summary_getter,
            )
            if stop_decision.should_stop:
                print(stop_decision.message)
                self.stats["stopped_by_resource"] = True
                self.stats["stopped_by_budget"] = True
                self.stats["skip_reasons"][stop_decision.skip_reason] = (
                    self.stats["skip_reasons"].get(stop_decision.skip_reason, 0) + 1
                )
                break

            if not str(company.domain or "").strip():
                self.stats["contacts_skipped"] += 1
                if scope_key in {"current_run", "backlog"}:
                    self.stats[f"contacts_skipped_{scope_key}"] += 1
                self.stats["skip_reasons"]["missing_invalid_domain"] = (
                    self.stats["skip_reasons"].get("missing_invalid_domain", 0) + 1
                )
                if company_source == "current_run":
                    self.stats["accepted_current_run_queue_skipped"] += 1
                self._log_contact_intake(
                    company_name=company.name,
                    company_source=company_source,
                    decision="skipped",
                    reason="missing_invalid_domain",
                )
                self.debug_records.append(
                    self._build_debug_record(
                        company=company,
                        selection_result=_missing_domain_selection_result(company),
                        contact_outcome="skipped",
                        extra_skip_reasons=["missing_invalid_domain"],
                        activation_mode="domain_blocked",
                        contact_discovery_attempted=False,
                        queued_for_contact_discovery=False,
                        signal_source="none",
                        contact_queue_skipped_reason="missing_invalid_domain",
                        contact_application_status="missing_invalid_domain",
                        queue_priority_bucket=queue_priority_bucket,
                        queue_priority_class=queue_priority_class,
                    )
                )
                continue

            self.stats["companies_processed"] += 1
            if scope_key in {"current_run", "backlog"}:
                self.stats[f"companies_processed_{scope_key}"] += 1

            if active_countries is not None and company_country and company_country not in active_countries:
                self.stats["contacts_skipped"] += 1
                if scope_key in {"current_run", "backlog"}:
                    self.stats[f"contacts_skipped_{scope_key}"] += 1
                self.stats["skip_reasons"]["country_not_allowed"] = (
                    self.stats["skip_reasons"].get("country_not_allowed", 0) + 1
                )
                if company_source == "current_run":
                    self.stats["accepted_current_run_queue_skipped"] += 1
                self._log_contact_intake(
                    company_name=company.name,
                    company_source=company_source,
                    decision="skipped",
                    reason="country_not_allowed",
                )
                print(
                    f"[filter] skipped_country company={company.name} source={company_source} "
                    f"country={company_country} mode={config.OUTREACH_MODE}"
                )
                self.debug_records.append(
                    self._build_debug_record(
                        company=company,
                        selection_result=_country_blocked_selection_result(company),
                        contact_outcome="skipped",
                        extra_skip_reasons=["country_not_allowed"],
                        activation_mode="country_blocked",
                        contact_discovery_attempted=False,
                        queued_for_contact_discovery=False,
                        signal_source="none",
                        contact_queue_skipped_reason="country_not_allowed",
                        contact_application_status="country_not_allowed",
                        queue_priority_bucket=queue_priority_bucket,
                        queue_priority_class=queue_priority_class,
                    )
                )
                continue

            run_guard = evaluate_company_run_guard(
                company.company_id,
                active_outreach_statuses=self.active_outreach_statuses,
                actionable_email_statuses=self.actionable_email_statuses,
                actionable_review_statuses=self.actionable_review_statuses,
                contact_limit=self.contact_limit,
                company_name=company.name,
            )
            activation_mode = run_guard.activation_mode or ("signal_based" if run_guard.signal_id else "no_signal_fallback")
            signal_source = run_guard.signal_source or ("signal" if run_guard.signal_id else "none")
            print(
                f"[activation] company={company.name} source={company_source} "
                f"activation_mode={activation_mode} queued_for_contact={str(run_guard.should_process).lower()}"
            )
            if not run_guard.should_process:
                self.stats["contacts_skipped"] += 1
                if scope_key in {"current_run", "backlog"}:
                    self.stats[f"contacts_skipped_{scope_key}"] += 1
                self.stats["skip_reasons"][run_guard.skip_reason] = (
                    self.stats["skip_reasons"].get(run_guard.skip_reason, 0) + 1
                )
                if company_source == "current_run":
                    self.stats["accepted_current_run_queue_skipped"] += 1
                decision, reason = self._contact_intake_reason(queue_priority_bucket, run_guard, company.domain)
                self._log_contact_intake(
                    company_name=company.name,
                    company_source=company_source,
                    decision=decision,
                    reason=reason,
                )
                if run_guard.message:
                    print(run_guard.message)
                print(
                    f"[contact-discovery] company={company.name} source={company_source} attempted=false "
                    f"contact_queue_skipped_reason={run_guard.skip_reason}"
                )
                self.debug_records.append(
                    self._build_debug_record(
                        company=company,
                        selection_result=_country_blocked_selection_result(company)
                        if run_guard.skip_reason == "country_not_allowed"
                        else SimpleNamespace(
                            raw_domain=company.domain,
                            canonical_domain=company.domain,
                            lookup_domain=company.domain,
                            domain_resolution_reason="contact_queue_skipped",
                            suspicious_domain=False,
                            raw_contacts_count=0,
                            contacts_after_filter_count=0,
                            selected_for_enrich_count=0,
                            enrich_attempted_count=0,
                            enrich_success_count=0,
                            candidates_considered=0,
                            matched_no_email_count=0,
                            usable_contacts_found=0,
                            top_contact_titles_seen=(),
                            top_adjacent_titles_seen=(),
                            top_contact_filter_reasons=(),
                            matched_titles=(),
                            primary_titles_matched=(),
                            fallback_titles_matched=(),
                            persona_match_type="",
                            title_filter_primary_miss=False,
                            fallback_persona_pass_used=False,
                            fallback_used=False,
                            stop_reason="",
                            resource_block_reason="",
                            request_id="",
                            skip_reasons=(),
                        ),
                        contact_outcome="skipped",
                        extra_skip_reasons=[run_guard.skip_reason],
                        activation_mode=activation_mode,
                        contact_discovery_attempted=False,
                        queued_for_contact_discovery=run_guard.queued_for_contact_discovery,
                        signal_source=signal_source,
                        contact_queue_skipped_reason=run_guard.skip_reason,
                        contact_application_status=run_guard.skip_reason,
                        queue_priority_bucket=queue_priority_bucket,
                        queue_priority_class=queue_priority_class,
                    )
                )
                continue

            print(
                f"[contact-discovery] company={company.name} source={company_source} attempted=true "
                f"signal_source={signal_source}"
            )
            if company_source == "current_run":
                self.stats["accepted_current_run_queue_queued"] += 1
            decision, reason = self._contact_intake_reason(queue_priority_bucket, run_guard, company.domain)
            self._log_contact_intake(
                company_name=company.name,
                company_source=company_source,
                decision=decision,
                reason=reason,
            )

            selection_result = select_best_contact(
                company_id=company.company_id,
                company_domain=company.domain,
                company_name=company.name,
                lusha_key=self.lusha_key,
                title_priority=self.title_priority,
                contact_client=self.contact_client,
                enrich_company_from_lusha_fn=self.enrich_company_from_lusha,
                log_api_call_fn=self.log_api_call,
                pricing=self.pricing,
            )

            if selection_result.stop_reason:
                stage_hard_stop = (
                    selection_result.stop_reason in _STAGE_HARD_STOP_REASONS
                    or selection_result.resource_block_reason in _STAGE_HARD_STOP_REASONS
                )
                if stage_hard_stop:
                    self.stats["stopped_by_resource"] = True
                    self.stats["stopped_by_budget"] = True
                    self.stats["contacts_skipped"] += 1
                    if scope_key in {"current_run", "backlog"}:
                        self.stats[f"contacts_skipped_{scope_key}"] += 1
                    self.stats["skip_reasons"][selection_result.stop_reason] = (
                        self.stats["skip_reasons"].get(selection_result.stop_reason, 0) + 1
                    )
                    for category in selection_result.api_error_categories:
                        self.stats["api_errors"] += 1
                        self.stats["skip_reasons"][f"api_{category}"] = (
                            self.stats["skip_reasons"].get(f"api_{category}", 0) + 1
                        )
                    stop_detail = selection_result.resource_block_reason or selection_result.stop_reason
                    print(f"[contact-discovery] stopping stage due to hard resource block reason={stop_detail}")
                    self.debug_records.append(
                        self._build_debug_record(
                            company=company,
                            selection_result=selection_result,
                            contact_outcome="skipped",
                            extra_skip_reasons=list(selection_result.skip_reasons)
                            + [selection_result.stop_reason]
                            + ([selection_result.resource_block_reason] if selection_result.resource_block_reason else []),
                            activation_mode=activation_mode,
                            contact_discovery_attempted=True,
                            queued_for_contact_discovery=run_guard.queued_for_contact_discovery,
                            signal_source=signal_source,
                            contact_queue_skipped_reason=selection_result.stop_reason,
                            contact_application_status=selection_result.stop_reason,
                            queue_priority_bucket=queue_priority_bucket,
                            queue_priority_class=queue_priority_class,
                        )
                    )
                    break

                self.stats["contacts_skipped"] += 1
                if scope_key in {"current_run", "backlog"}:
                    self.stats[f"contacts_skipped_{scope_key}"] += 1
                self.stats["skip_reasons"][selection_result.stop_reason] = (
                    self.stats["skip_reasons"].get(selection_result.stop_reason, 0) + 1
                )
                for category in selection_result.api_error_categories:
                    self.stats["api_errors"] += 1
                    self.stats["skip_reasons"][f"api_{category}"] = (
                        self.stats["skip_reasons"].get(f"api_{category}", 0) + 1
                    )
                self.debug_records.append(
                    self._build_debug_record(
                        company=company,
                        selection_result=selection_result,
                        contact_outcome="skipped",
                        extra_skip_reasons=list(selection_result.skip_reasons)
                        + [selection_result.stop_reason]
                        + ([selection_result.resource_block_reason] if selection_result.resource_block_reason else []),
                        activation_mode=activation_mode,
                        contact_discovery_attempted=True,
                        queued_for_contact_discovery=run_guard.queued_for_contact_discovery,
                        signal_source=signal_source,
                        contact_queue_skipped_reason=selection_result.stop_reason,
                        contact_application_status=selection_result.stop_reason,
                        queue_priority_bucket=queue_priority_bucket,
                        queue_priority_class=queue_priority_class,
                    )
                )
                continue

            for category in selection_result.api_error_categories:
                self.stats["api_errors"] += 1
                self.stats["skip_reasons"][f"api_{category}"] = (
                    self.stats["skip_reasons"].get(f"api_{category}", 0) + 1
                )

            if not selection_result.contact:
                self.stats["contacts_skipped"] += 1
                if scope_key in {"current_run", "backlog"}:
                    self.stats[f"contacts_skipped_{scope_key}"] += 1
                self.stats["skip_reasons"]["no_contact_found"] = (
                    self.stats["skip_reasons"].get("no_contact_found", 0) + 1
                )
                self.debug_records.append(
                    self._build_debug_record(
                        company=company,
                        selection_result=selection_result,
                        contact_outcome="none" if selection_result.raw_contacts_count <= 0 else "skipped",
                        extra_skip_reasons=list(selection_result.skip_reasons) or ["no_contact_found"],
                        activation_mode=activation_mode,
                        contact_discovery_attempted=True,
                        queued_for_contact_discovery=run_guard.queued_for_contact_discovery,
                        signal_source=signal_source,
                        contact_queue_skipped_reason="",
                        contact_application_status="no_contact_found",
                        queue_priority_bucket=queue_priority_bucket,
                        queue_priority_class=queue_priority_class,
                    )
                )
                continue

            application_result = apply_contact(
                company_id=company.company_id,
                company_domain=selection_result.lookup_domain or company.domain,
                signal_id=run_guard.signal_id,
                contact=selection_result.contact,
                actionable_email_statuses=self.actionable_email_statuses,
                actionable_review_statuses=self.actionable_review_statuses,
            )
            if application_result.status == "created":
                self.stats["contacts_found"] += 1
                if scope_key in {"current_run", "backlog"}:
                    self.stats[f"contacts_found_{scope_key}"] += 1
                print(
                    f"  ✓ Found: {selection_result.contact['first_name']} "
                    f"{selection_result.contact['last_name']} "
                    f"({selection_result.contact['job_title']}) at {company.name}"
                )
                self.debug_records.append(
                    self._build_debug_record(
                        company=company,
                        selection_result=selection_result,
                        contact_outcome="found",
                        extra_skip_reasons=list(selection_result.skip_reasons),
                        activation_mode=activation_mode,
                        contact_discovery_attempted=True,
                        queued_for_contact_discovery=run_guard.queued_for_contact_discovery,
                        signal_source=signal_source,
                        contact_queue_skipped_reason="",
                        contact_application_status=application_result.status,
                        queue_priority_bucket=queue_priority_bucket,
                        queue_priority_class=queue_priority_class,
                    )
                )
                continue

            if application_result.status == "reused":
                self.stats["contacts_found"] += 1
                if scope_key in {"current_run", "backlog"}:
                    self.stats[f"contacts_found_{scope_key}"] += 1
                print(
                    f"  ↺ Reused: {selection_result.contact['first_name']} "
                    f"{selection_result.contact['last_name']} "
                    f"({selection_result.contact['job_title']}) at {company.name}"
                )
                self.debug_records.append(
                    self._build_debug_record(
                        company=company,
                        selection_result=selection_result,
                        contact_outcome="found",
                        extra_skip_reasons=list(selection_result.skip_reasons),
                        activation_mode=activation_mode,
                        contact_discovery_attempted=True,
                        queued_for_contact_discovery=run_guard.queued_for_contact_discovery,
                        signal_source=signal_source,
                        contact_queue_skipped_reason="",
                        contact_application_status=application_result.status,
                        queue_priority_bucket=queue_priority_bucket,
                        queue_priority_class=queue_priority_class,
                    )
                )
                continue

            if application_result.status in (
                "duplicate_email_active_sequence",
                "duplicate_email_other_company",
            ):
                self.stats["duplicates"] += 1
                self.stats["skip_reasons"][application_result.status] = (
                    self.stats["skip_reasons"].get(application_result.status, 0) + 1
                )
                self.debug_records.append(
                    self._build_debug_record(
                        company=company,
                        selection_result=selection_result,
                        contact_outcome="skipped",
                        extra_skip_reasons=list(selection_result.skip_reasons) + ["duplicate_contact"],
                        activation_mode=activation_mode,
                        contact_discovery_attempted=True,
                        queued_for_contact_discovery=run_guard.queued_for_contact_discovery,
                        signal_source=signal_source,
                        contact_queue_skipped_reason=application_result.status,
                        contact_application_status=application_result.status,
                        queue_priority_bucket=queue_priority_bucket,
                        queue_priority_class=queue_priority_class,
                    )
                )
                continue

            if application_result.status == "no_email_from_enrich":
                self.stats["contacts_skipped"] += 1
                if scope_key in {"current_run", "backlog"}:
                    self.stats[f"contacts_skipped_{scope_key}"] += 1
                self.stats["skip_reasons"]["no_email_from_enrich"] = (
                    self.stats["skip_reasons"].get("no_email_from_enrich", 0) + 1
                )
                self.debug_records.append(
                    self._build_debug_record(
                        company=company,
                        selection_result=selection_result,
                        contact_outcome="skipped",
                        extra_skip_reasons=list(selection_result.skip_reasons) + ["contact_missing_email"],
                        activation_mode=activation_mode,
                        contact_discovery_attempted=True,
                        queued_for_contact_discovery=run_guard.queued_for_contact_discovery,
                        signal_source=signal_source,
                        contact_queue_skipped_reason="no_email_from_enrich",
                        contact_application_status=application_result.status,
                        queue_priority_bucket=queue_priority_bucket,
                        queue_priority_class=queue_priority_class,
                    )
                )
                continue

            self.stats["contacts_skipped"] += 1
            if scope_key in {"current_run", "backlog"}:
                self.stats[f"contacts_skipped_{scope_key}"] += 1
            self.debug_records.append(
                self._build_debug_record(
                    company=company,
                    selection_result=selection_result,
                    contact_outcome="skipped",
                    extra_skip_reasons=list(selection_result.skip_reasons) or ["unknown"],
                    activation_mode=activation_mode,
                    contact_discovery_attempted=True,
                    queued_for_contact_discovery=run_guard.queued_for_contact_discovery,
                    signal_source=signal_source,
                    contact_queue_skipped_reason=application_result.status,
                    contact_application_status=application_result.status,
                    queue_priority_bucket=queue_priority_bucket,
                    queue_priority_class=queue_priority_class,
                )
            )

        self._refresh_commercial_funnel_stats()
        return self.stats["contacts_found"], self.stats["contacts_skipped"]

    def _build_debug_record(
        self,
        *,
        company,
        selection_result,
        contact_outcome: str,
        extra_skip_reasons: list[str],
        activation_mode: str,
        contact_discovery_attempted: bool,
        queued_for_contact_discovery: bool,
        signal_source: str,
        contact_queue_skipped_reason: str,
        contact_application_status: str,
        queue_priority_bucket: str,
        queue_priority_class: str,
    ) -> dict:
        target_persona_set = " ; ".join(
            " / ".join(group) for group in self.title_priority
        )
        matched_titles = "|".join(selection_result.matched_titles or ())
        primary_titles_matched = "|".join(selection_result.primary_titles_matched or ())
        fallback_titles_matched = "|".join(selection_result.fallback_titles_matched or ())
        skip_reasons = [reason for reason in extra_skip_reasons if reason]
        if contact_outcome == "found":
            skip_reasons = [reason for reason in skip_reasons if reason not in {"unknown"}]
        return {
            "run_id": self.current_run_id or "unknown",
            "company_id": company.company_id,
            "company_name": company.name,
            "company_source": getattr(company, "company_source", "") or "unknown",
            "domain": selection_result.raw_domain or company.domain,
            "raw_domain": selection_result.raw_domain or company.domain,
            "canonical_domain": selection_result.canonical_domain or selection_result.lookup_domain or company.domain,
            "domain_resolution_reason": selection_result.domain_resolution_reason or "unknown",
            "suspicious_domain": selection_result.suspicious_domain,
            "country": getattr(company, "country", "") or "",
            "target_persona_set": target_persona_set,
            "contacts_returned_raw_count": selection_result.raw_contacts_count,
            "contacts_after_filter_count": selection_result.contacts_after_filter_count,
            "selected_for_enrich_count": selection_result.selected_for_enrich_count,
            "enrich_attempted_count": selection_result.enrich_attempted_count,
            "enrich_success_count": selection_result.enrich_success_count,
            "candidates_considered": selection_result.candidates_considered,
            "matched_no_email_count": selection_result.matched_no_email_count,
            "usable_contacts_found": selection_result.usable_contacts_found,
            "top_contact_titles_seen": "|".join(selection_result.top_contact_titles_seen or ()),
            "top_adjacent_titles_seen": "|".join(selection_result.top_adjacent_titles_seen or ()),
            "top_contact_filter_reasons": "|".join(selection_result.top_contact_filter_reasons or ()),
            "contact_outcome": contact_outcome,
            "skip_reasons": skip_reasons,
            "matched_titles": matched_titles,
            "primary_titles_matched": primary_titles_matched,
            "fallback_titles_matched": fallback_titles_matched,
            "persona_match_type": selection_result.persona_match_type,
            "title_filter_primary_miss": selection_result.title_filter_primary_miss,
            "fallback_persona_pass_used": selection_result.fallback_persona_pass_used,
            "fallback_used": selection_result.fallback_used,
            "stop_reason": selection_result.stop_reason,
            "resource_block_reason": selection_result.resource_block_reason,
            "request_id": selection_result.request_id or "",
            "activation_mode": activation_mode,
            "contact_discovery_attempted": contact_discovery_attempted,
            "queued_for_contact_discovery": queued_for_contact_discovery,
            "signal_source": signal_source,
            "contact_queue_skipped_reason": contact_queue_skipped_reason,
            "contact_application_status": contact_application_status,
            "queue_priority_bucket": queue_priority_bucket,
            "queue_priority_class": queue_priority_class,
        }

    def run_discovery_pipeline(self):
        """Run the full contact discovery pipeline."""
        print(f"\n🚀 Starting Contact Discovery pipeline...")
        print(f"🔑 Lusha API: {'✅ Connected' if self.lusha_key else '❌ Not configured'}\n")
        print(f"[contact-discovery] mode={config.OUTREACH_MODE} active_countries={get_active_countries()}")
        print(
            f"[contact-discovery] scope={self.contact_discovery_scope} "
            f"max_companies={self.max_companies_per_run}"
        )
        if self.prefer_current_run:
            print("[contact-discovery] intake_priority=current_run_preferred")

        self.current_run_id = str(uuid.uuid4())[:8]
        self.debug_records = []
        self.process_qualified_companies()
        debug_rows = diagnostics.write_contact_debug_csv(self.debug_records)

        print(f"\n📊 Contact Discovery Statistics:")
        print(f"  ✓ Companies processed: {self.stats['companies_processed']}")
        print(f"  ✓ Companies processed current_run: {self.stats['companies_processed_current_run']}")
        print(f"  ✓ Companies processed backlog: {self.stats['companies_processed_backlog']}")
        print(f"  ✓ Contacts found: {self.stats['contacts_found']}")
        print(f"  ✓ Contacts found current_run: {self.stats['contacts_found_current_run']}")
        print(f"  ✓ Contacts found backlog: {self.stats['contacts_found_backlog']}")
        print(f"  ✓ Contacts skipped: {self.stats['contacts_skipped']}")
        print(f"  ✓ Contacts skipped current_run: {self.stats['contacts_skipped_current_run']}")
        print(f"  ✓ Contacts skipped backlog: {self.stats['contacts_skipped_backlog']}")
        print(f"  ✓ Duplicates: {self.stats['duplicates']}")
        print(f"  ✓ API errors: {self.stats['api_errors']}")
        print(f"  ✓ Stopped by resource: {self.stats['stopped_by_resource']}")
        print("  ✓ Commercial funnel current_run:")
        print(f"    - total: {self.stats['accepted_current_run_total']}")
        print(f"    - already_in_active_sequence: {self.stats['accepted_current_run_already_in_sequence']}")
        print(f"    - existing_draft_flow: {self.stats['accepted_current_run_existing_draft_flow']}")
        print(f"    - contact_attemptable: {self.stats['accepted_current_run_contact_attemptable']}")
        print(f"    - contact_attempted: {self.stats['accepted_current_run_contact_attempted']}")
        print(f"    - new_contact_found: {self.stats['accepted_current_run_new_contact_found']}")
        print(f"    - reused_existing_contact: {self.stats['accepted_current_run_reused_existing_contact']}")
        print(f"    - signal_ready: {self.stats['accepted_current_run_signal_ready']}")
        print(f"    - new_draft_created: {self.stats['accepted_current_run_new_draft_created']}")
        print("  ✓ Contact intake current_run:")
        print(f"    - considered: {self.stats['accepted_current_run_queue_considered']}")
        print(f"    - queued: {self.stats['accepted_current_run_queue_queued']}")
        print(f"    - skipped: {self.stats['accepted_current_run_queue_skipped']}")
        if self.stats["accepted_backlog_total"]:
            print("  ✓ Commercial funnel backlog:")
            print(f"    - total: {self.stats['accepted_backlog_total']}")
            print(f"    - already_in_active_sequence: {self.stats['accepted_backlog_already_in_sequence']}")
            print(f"    - existing_draft_flow: {self.stats['accepted_backlog_existing_draft_flow']}")
            print(f"    - contact_attemptable: {self.stats['accepted_backlog_contact_attemptable']}")
            print(f"    - contact_attempted: {self.stats['accepted_backlog_contact_attempted']}")
            print(f"    - new_contact_found: {self.stats['accepted_backlog_new_contact_found']}")
            print(f"    - reused_existing_contact: {self.stats['accepted_backlog_reused_existing_contact']}")
            print(f"    - signal_ready: {self.stats['accepted_backlog_signal_ready']}")
            print(f"    - new_draft_created: {self.stats['accepted_backlog_new_draft_created']}")
        print("  ✓ Contact discovery economics:")
        print(f"    - enrich_attempts_total: {self.stats['enrich_attempts_total']}")
        print(f"    - enrich_attempts_usable_contact: {self.stats['enrich_attempts_usable_contact']}")
        print(f"    - enrich_attempts_matched_no_email: {self.stats['enrich_attempts_matched_no_email']}")
        print(f"    - usable_contact_yield: {self.stats['usable_contact_yield']:.2f}")
        print("  ✓ Queue priority buckets:")
        for bucket, count in sorted(
            self.stats.get("queue_priority_bucket_counts", {}).items(),
            key=lambda item: item[0],
        ):
            print(f"    - {bucket}: {count}")
        print("  ✓ Queue priority classes:")
        for bucket, count in sorted(
            self.stats.get("queue_priority_class_counts", {}).items(),
            key=lambda item: item[0],
        ):
            print(f"    - {bucket}: {count}")
        print("  ✓ Processed scope counts:")
        for scope, count in self.stats.get("processed_scope_counts", {}).items():
            print(f"    - {scope}: {count}")

        if self.stats["skip_reasons"]:
            print(f"\n  Skip reasons:")
            for reason, count in self.stats["skip_reasons"].items():
                print(f"    - {reason}: {count}")

        diagnostics.print_contact_skip_summary(debug_rows)
        print(f"\n✅ Contact Discovery pipeline complete!\n")


class ContactDiscoveryAgent(ContactDiscoveryWorkflow):
    """Configured runtime owner for contact discovery."""

    TITLE_PRIORITY = [
        ["Chief Data Officer", "CDO"],
        ["Head of Analytics", "Head of Data", "Head Analytics"],
        ["Chief Technology Officer", "CTO"],
        ["Chief Operating Officer", "COO", "VP Strategy", "VP Operations"],
        ["Head of Operations", "Director of Operations"],
    ]
    ACTIVE_OUTREACH_STATUSES = signal_gate.CONTACT_CAP_ACTIVE_OUTREACH_STATUSES
    ACTIONABLE_EMAIL_STATUSES = ("draft", "queued", "sent")
    ACTIONABLE_REVIEW_STATUSES = (
        "pending",
        "pending_slack_review",
        "approved",
        "auto_approved",
        "auto_sent",
    )

    def __init__(self, *, prefer_current_run: bool | None = None):
        super().__init__(
            db_path=DB_PATH,
            lusha_key=LUSHA_API_KEY,
            title_priority=self.TITLE_PRIORITY,
            active_outreach_statuses=self.ACTIVE_OUTREACH_STATUSES,
            actionable_email_statuses=self.ACTIONABLE_EMAIL_STATUSES,
            actionable_review_statuses=self.ACTIONABLE_REVIEW_STATUSES,
            contact_limit=COMPANY_CONTACT_LIMIT,
            cost_summary_getter=get_cost_summary,
            resource_checker=_contact_discovery_resource_checker,
            resource_summary_getter=get_resource_summary,
            enrich_company_from_lusha_fn=enrich_company_from_lusha,
            log_api_call_fn=log_api_call,
            pricing=PRICING,
            prefer_current_run=prefer_current_run,
        )


if __name__ == "__main__":
    ContactDiscoveryAgent().run_discovery_pipeline()
