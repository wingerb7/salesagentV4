from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Optional, Tuple

import config
from monitoring.cost_tracker import PRICING
from mailing.generate_outreach import EMAIL_MODEL
from mailing.signal_copy_helpers import summary_mentions_company


@dataclass(slots=True)
class GenerationPathOutcome:
    email_data: Optional[Dict] = None
    generation_completed: bool = False
    quality_status: str = "not_run"
    failure_reason: str = ""
    generation_path: str = ""
    tier: int = 0
    signal_type: str = ""


@dataclass(slots=True)
class EmailGenerationOutcome:
    lead_id: int
    company_id: int
    company_name: str
    activation_mode: str
    signal_source: str
    signal_type: str
    generation_attempted: bool = False
    generation_completed: bool = False
    generation_blocked_budget: bool = False
    resource_block_reason: str = ""
    generation_blocked_missing_data: bool = False
    generation_blocked_api_cap: bool = False
    generation_blocked_quality: bool = False
    quality_status: str = "not_run"
    draft_store_attempted: bool = False
    draft_store_status: str = "not_attempted"
    review_status: str = ""
    failure_reason: str = ""
    generation_path: str = ""
    tier: int = 0
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())
    email_data: Optional[Dict] = None


class EmailGenerationOrchestrator:
    """Coordinate email generation, fallback paths, and lead processing."""

    def __init__(
        self,
        *,
        get_connection_fn,
        prompt_builder,
        quality_validator,
        email_store,
        stats: Dict,
        max_retries: int,
        tier_1_max_words: int,
        tier_2_max_words: int,
        tier_3_max_words: int,
        actionable_email_statuses: tuple[str, ...],
        actionable_review_statuses: tuple[str, ...],
    ):
        self.get_connection = get_connection_fn
        self.prompt_builder = prompt_builder
        self.quality_validator = quality_validator
        self.email_store = email_store
        self.stats = stats
        self.max_retries = max_retries
        self.tier_1_max_words = tier_1_max_words
        self.tier_2_max_words = tier_2_max_words
        self.tier_3_max_words = tier_3_max_words
        self.actionable_email_statuses = tuple(actionable_email_statuses)
        self.actionable_review_statuses = tuple(actionable_review_statuses)

    @staticmethod
    def _signal_check_failed(checks: list[tuple[str, bool]]) -> bool:
        return any(name == "Signal mentioned" and not passed for name, passed in checks)

    @staticmethod
    def _should_use_icp_fallback_first(
        signal_type: str,
        raw_signal_summary: str,
        company_name: str,
    ) -> bool:
        normalized_type = (signal_type or "").strip().lower()
        if normalized_type in ("icp_match", "website_observation"):
            return False
        if normalized_type == "no_signal_fallback":
            return True

        summary = (raw_signal_summary or "").strip()
        if not summary:
            return True

        return not summary_mentions_company(summary, company_name)

    @staticmethod
    def _resource_decision_allowed(decision_or_bool) -> tuple[bool, str]:
        if hasattr(decision_or_bool, "allowed"):
            return bool(decision_or_bool.allowed), str(getattr(decision_or_bool, "reason", "") or "")
        allowed = not bool(decision_or_bool)
        return allowed, "" if allowed else "resource_limit_exceeded"

    def _attempt_generation_path(
        self,
        *,
        lead_data: Dict,
        signal_data: Dict,
        company_data: Dict,
        tier: int,
        max_words: int,
        generation_path: str,
        stored_signal_type: str,
        generate_outreach_email_fn,
        quality_check_fn,
        validate_generated_email_fn,
        check_daily_budget_fn,
        check_api_cap_fn,
        log_api_call_fn,
        test_mode: bool,
        anthropic_api_key: str,
    ) -> GenerationPathOutcome:
        """
        Try one personalization path and return either email data or a fallback reason.
        """
        generated_content_seen = False
        last_generated_email_data: Optional[Dict] = None
        for attempt in range(self.max_retries + 1):
            try:
                resource_allowed, resource_reason = self._resource_decision_allowed(
                    check_daily_budget_fn()
                )
                if not resource_allowed:
                    print(
                        f"[resource] block provider=llm reason={resource_reason or 'llm_daily_generation_cap_exceeded'} "
                        f"stage=personalization operation=email_generation"
                    )
                    return GenerationPathOutcome(
                        generation_completed=generated_content_seen,
                        quality_status="not_run",
                        failure_reason=resource_reason or "llm_daily_generation_cap_exceeded",
                        generation_path=generation_path,
                        tier=tier,
                        signal_type=stored_signal_type,
                    )

                subject, body = generate_outreach_email_fn(
                    lead=lead_data,
                    signal=signal_data,
                    company=company_data,
                    tier=tier,
                )

                if subject and body and not test_mode and anthropic_api_key:
                    log_api_call_fn(
                        "anthropic",
                        call_count=1,
                        cost_eur=PRICING["anthropic"],
                    )

                generated_content_seen = True
                last_generated_email_data = {
                    "subject": subject,
                    "body": body,
                    "signal_type": stored_signal_type,
                    "tier": tier,
                    "generation_path": generation_path,
                }
                passes_quality, checks = quality_check_fn(
                    subject,
                    body,
                    lead_data,
                    signal_data,
                    max_words,
                    return_checks=True,
                )
                passes_structured_validation = validate_generated_email_fn(
                    subject,
                    body,
                    lead_data,
                    signal_data,
                )

                if passes_quality and passes_structured_validation:
                    print(f"  ✓ Lead {lead_data['id']} → {generation_path}")
                    return GenerationPathOutcome(
                        email_data=last_generated_email_data,
                        generation_completed=True,
                        quality_status="passed",
                        failure_reason="",
                        generation_path=generation_path,
                        tier=tier,
                        signal_type=stored_signal_type,
                    )

                if generation_path == "signal_path" and self._signal_check_failed(checks):
                    return GenerationPathOutcome(
                        email_data=last_generated_email_data,
                        generation_completed=True,
                        quality_status="failed",
                        failure_reason="signal_validation_failed",
                        generation_path=generation_path,
                        tier=tier,
                        signal_type=stored_signal_type,
                    )
            except Exception as exc:
                print(
                    f"Error generating email for lead {lead_data['id']} via {generation_path} "
                    f"(attempt {attempt + 1}): {exc}"
                )

        return GenerationPathOutcome(
            email_data=last_generated_email_data if generated_content_seen else None,
            generation_completed=generated_content_seen,
            quality_status="failed" if generated_content_seen else "not_run",
            failure_reason="quality_validation_failed" if generated_content_seen else "generation_error",
            generation_path=generation_path,
            tier=tier,
            signal_type=stored_signal_type,
        )

    def _load_generation_context(self, lead_id: int):
        conn = self.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT l.id, l.first_name, l.last_name, l.job_title, l.email,
                   s.id,
                   COALESCE(s.signal_type, 'no_signal_fallback'),
                   COALESCE(s.signal_summary, ''),
                   COALESCE(s.detected_at, l.found_via_lusha_at, c.created_at, datetime('now')),
                   c.id, c.name, c.industry, c.employee_count, c.country,
                   c.description, c.website, c.website_summary,
                   c.icp_segment, c.lookalike_score, c.lookalike_reason, c.notes
            FROM leads l
            LEFT JOIN signals s ON l.signal_id = s.id
            JOIN companies c ON l.company_id = c.id
            WHERE l.id = ?
            """,
            (lead_id,),
        )
        result = cursor.fetchone()
        conn.close()
        return result

    def _build_generation_context(self, lead_id: int, prepare_signal_hook_input_fn):
        result = self._load_generation_context(lead_id)
        if not result:
            return None

        (
            loaded_lead_id,
            first_name,
            last_name,
            job_title,
            email,
            signal_id,
            signal_type,
            signal_summary,
            signal_date,
            company_id,
            company_name,
            industry,
            employees,
            country,
            description,
            website,
            website_summary,
            company_icp_segment,
            company_lookalike_score,
            company_lookalike_reason,
            company_notes,
        ) = result

        lead_data = {
            "id": loaded_lead_id,
            "first_name": first_name,
            "last_name": last_name,
            "job_title": job_title,
            "email": email,
        }
        raw_signal_summary = signal_summary or ""

        company_data = {
            "id": company_id,
            "name": company_name,
            "industry": industry,
            "employees": employees,
            "country": country,
            "description": description,
            "website": website,
            "website_summary": website_summary,
            "icp_segment": company_icp_segment,
            "lookalike_score": company_lookalike_score,
            "lookalike_reason": company_lookalike_reason,
            "notes": company_notes,
        }

        prepared_signal_summary = prepare_signal_hook_input_fn(
            signal={"type": signal_type, "summary": signal_summary},
            company=company_data,
            lead=lead_data,
        )

        signal_data = {
            "id": signal_id,
            "type": signal_type,
            "summary": prepared_signal_summary,
            "date": signal_date,
        }

        return {
            "lead_data": lead_data,
            "signal_data": signal_data,
            "company_data": company_data,
            "raw_signal_summary": raw_signal_summary,
            "signal_type": signal_type,
            "signal_id": signal_id,
            "signal_date": signal_date,
            "company_name": company_name,
        }

    def generate_email_with_trace(
        self,
        lead_id: int,
        *,
        prepare_signal_hook_input_fn,
        generate_outreach_email_fn,
        quality_check_fn,
        validate_generated_email_fn,
        check_daily_budget_fn,
        check_api_cap_fn,
        log_api_call_fn,
        test_mode: bool,
        anthropic_api_key: str,
        activation_mode: str = "",
        signal_source: str = "",
    ) -> EmailGenerationOutcome:
        """Generate personalized email for a lead and return a structured trace."""
        context = self._build_generation_context(lead_id, prepare_signal_hook_input_fn)
        outcome = EmailGenerationOutcome(
            lead_id=lead_id,
            company_id=0,
            company_name="",
            activation_mode=activation_mode,
            signal_source=signal_source,
            signal_type="",
        )
        if not context:
            outcome.generation_attempted = True
            outcome.generation_blocked_missing_data = True
            outcome.quality_status = "not_run"
            outcome.failure_reason = "missing_context"
            return outcome

        lead_data = context["lead_data"]
        signal_data = context["signal_data"]
        company_data = context["company_data"]
        signal_type = context["signal_type"]
        raw_signal_summary = context["raw_signal_summary"]
        signal_id = context["signal_id"]
        signal_date = context["signal_date"]
        company_name = context["company_name"]

        outcome.company_id = company_data.get("id", 0) or 0
        outcome.company_name = company_name
        outcome.signal_type = signal_type
        outcome.activation_mode = activation_mode or ("no_signal_fallback" if signal_type == "no_signal_fallback" else "signal_based")
        outcome.signal_source = signal_source or ("none" if signal_type == "no_signal_fallback" else "signal")
        outcome.generation_attempted = True

        resource_allowed, resource_reason = self._resource_decision_allowed(check_daily_budget_fn())
        if not resource_allowed:
            print(
                f"[resource] block provider=llm reason={resource_reason or 'llm_daily_personalization_cap_exceeded'} "
                f"stage=personalization operation=email_generation"
            )
            print(f"[personalization] lead={lead_id} blocked_by_resource before_generation=true")
            outcome.generation_blocked_budget = True
            outcome.quality_status = "not_run"
            outcome.resource_block_reason = resource_reason or "llm_daily_personalization_cap_exceeded"
            outcome.failure_reason = outcome.resource_block_reason
            return outcome

        tier = self.prompt_builder.determine_tier(signal_type)
        outcome.tier = tier
        if tier == 1:
            max_words = self.tier_1_max_words
        elif tier == 2:
            max_words = self.tier_2_max_words
        else:
            max_words = self.tier_3_max_words

        def _apply_path_result(path_result: GenerationPathOutcome) -> EmailGenerationOutcome:
            outcome.email_data = path_result.email_data
            outcome.generation_completed = path_result.generation_completed
            outcome.quality_status = path_result.quality_status
            outcome.failure_reason = path_result.failure_reason
            outcome.generation_path = path_result.generation_path
            outcome.resource_block_reason = path_result.failure_reason
            if path_result.failure_reason.startswith("llm_"):
                outcome.generation_blocked_budget = True
            if path_result.quality_status == "failed":
                outcome.generation_blocked_quality = True
            return outcome

        if not self._should_use_icp_fallback_first(signal_type, raw_signal_summary, company_name):
            path_result = self._attempt_generation_path(
                lead_data=lead_data,
                signal_data=signal_data,
                company_data=company_data,
                tier=tier,
                max_words=max_words,
                generation_path="signal_path",
                stored_signal_type=signal_type,
                generate_outreach_email_fn=generate_outreach_email_fn,
                quality_check_fn=quality_check_fn,
                validate_generated_email_fn=validate_generated_email_fn,
                check_daily_budget_fn=check_daily_budget_fn,
                check_api_cap_fn=check_api_cap_fn,
                log_api_call_fn=log_api_call_fn,
                test_mode=test_mode,
                anthropic_api_key=anthropic_api_key,
            )
            if path_result.email_data and path_result.quality_status == "passed":
                return _apply_path_result(path_result)
            if path_result.failure_reason.startswith("llm_"):
                return _apply_path_result(path_result)
            fallback_reason = path_result.failure_reason or "weak_signal_context"
        else:
            fallback_reason = "no_signal_fallback" if signal_type == "no_signal_fallback" else "weak_signal_context"

        print(f"  ↺ Lead {lead_id} → fallback_icp_path ({fallback_reason})")

        fallback_signal_type = "no_signal_fallback" if signal_type == "no_signal_fallback" else "icp_match"
        fallback_signal_data = {
            "id": signal_id,
            "type": fallback_signal_type,
            "summary": prepare_signal_hook_input_fn(
                signal={"type": fallback_signal_type, "summary": ""},
                company=company_data,
                lead=lead_data,
            ),
            "date": signal_date,
        }
        path_result = self._attempt_generation_path(
            lead_data=lead_data,
            signal_data=fallback_signal_data,
            company_data=company_data,
            tier=2,
            max_words=self.tier_2_max_words,
            generation_path="fallback_icp_path",
            stored_signal_type=signal_type,
            generate_outreach_email_fn=generate_outreach_email_fn,
            quality_check_fn=quality_check_fn,
            validate_generated_email_fn=validate_generated_email_fn,
            check_daily_budget_fn=check_daily_budget_fn,
            check_api_cap_fn=check_api_cap_fn,
            log_api_call_fn=log_api_call_fn,
            test_mode=test_mode,
            anthropic_api_key=anthropic_api_key,
        )
        if path_result.email_data and path_result.quality_status == "passed":
            return _apply_path_result(path_result)
        if path_result.failure_reason.startswith("llm_"):
            return _apply_path_result(path_result)

        if path_result.generation_completed:
            outcome.email_data = path_result.email_data
            outcome.generation_completed = True
            outcome.quality_status = "failed"
            outcome.generation_blocked_quality = True
            outcome.failure_reason = path_result.failure_reason or "quality_validation_failed"
            outcome.generation_path = path_result.generation_path
        else:
            outcome.quality_status = "not_run"
            outcome.failure_reason = path_result.failure_reason or "generation_error"
            outcome.generation_path = path_result.generation_path
        return outcome

    def generate_email(
        self,
        lead_id: int,
        *,
        prepare_signal_hook_input_fn,
        generate_outreach_email_fn,
        quality_check_fn,
        validate_generated_email_fn,
        check_daily_budget_fn,
        check_api_cap_fn,
        log_api_call_fn,
        test_mode: bool,
        anthropic_api_key: str,
    ) -> Optional[Dict]:
        """Generate personalized email for a lead based on signal."""
        outcome = self.generate_email_with_trace(
            lead_id,
            prepare_signal_hook_input_fn=prepare_signal_hook_input_fn,
            generate_outreach_email_fn=generate_outreach_email_fn,
            quality_check_fn=quality_check_fn,
            validate_generated_email_fn=validate_generated_email_fn,
            check_daily_budget_fn=check_daily_budget_fn,
            check_api_cap_fn=check_api_cap_fn,
            log_api_call_fn=log_api_call_fn,
            test_mode=test_mode,
            anthropic_api_key=anthropic_api_key,
        )
        return outcome.email_data if outcome.quality_status == "passed" else None

    def _get_signal_ready_leads(self):
        conn = self.get_connection()
        cursor = conn.cursor()
        email_placeholders = ", ".join("?" for _ in self.actionable_email_statuses)
        review_placeholders = ", ".join("?" for _ in self.actionable_review_statuses)
        cursor.execute(
            f"""
            SELECT l.id, l.first_name, COALESCE(c.name, ''), COALESCE(c.country, '')
            FROM leads l
            JOIN companies c ON c.id = l.company_id
            WHERE l.status = 'signal_ready'
              AND l.email IS NOT NULL
              AND TRIM(l.email) != ''
              AND NOT EXISTS (
                    SELECT 1
                    FROM emails e
                    WHERE e.lead_id = l.id
                      AND (
                            e.status IN ({email_placeholders})
                            OR e.review_status IN ({review_placeholders})
                        )
                )
            LIMIT 50
            """,
            (*self.actionable_email_statuses, *self.actionable_review_statuses),
        )
        lead_rows = cursor.fetchall()
        conn.close()
        return lead_rows

    def _get_signal_id_for_lead(self, lead_id: int) -> Optional[int]:
        conn = self.get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT signal_id FROM leads WHERE id = ?", (lead_id,))
        row = cursor.fetchone()
        conn.close()
        if not row:
            return None
        return row[0]

    def process_signal_ready_leads(
        self,
        *,
        generate_email_fn,
        store_email_draft_fn,
    ) -> Tuple[int, int]:
        """Generate emails for all signal_ready leads."""
        generated_count = 0
        stored_count = 0
        active_countries = config.get_active_countries()
        for lead_id, first_name, company_name, country in self._get_signal_ready_leads():
            country = (country or "").strip().upper()
            if active_countries is not None and country and country not in active_countries:
                print(
                    f"[filter] skipped_country company={company_name or 'unknown'} "
                    f"country={country} mode={config.OUTREACH_MODE}"
                )
                if "generation_blocked_country_count" in self.stats:
                    self.stats["generation_blocked_country_count"] += 1
                continue
            if not (first_name or "").strip():
                print(f"  ⚠️  Skipping lead {lead_id}: no first name in Lusha data")
                continue

            email_result = generate_email_fn(lead_id)
            email_data = email_result.email_data if hasattr(email_result, "email_data") else email_result

            if not email_data:
                continue

            generated_count += 1
            signal_id = self._get_signal_id_for_lead(lead_id)
            store_result = store_email_draft_fn(lead_id, signal_id, email_data)
            if hasattr(store_result, "status"):
                stored_ok = str(getattr(store_result, "status", "")).startswith("stored_")
                email_id = getattr(store_result, "email_id", None)
            else:
                stored_ok = bool(store_result)
                email_id = store_result if stored_ok else None

            if stored_ok:
                stored_count += 1
                print(
                    f"  ✓ Lead {lead_id} → draft {email_id} saved to review queue "
                    f"({email_data.get('generation_path', 'unknown_path')})"
                )

        self.stats["emails_generated"] = generated_count
        self.stats["emails_stored"] = stored_count
        return generated_count, stored_count

    @staticmethod
    def email_model() -> str:
        return EMAIL_MODEL
