"""
SalesAgent V4 — Personalization Agent

Owns email-generation orchestration for already-routed leads: path selection,
retries, and draft persistence. It should not become the source of truth for
company validity or broad signal validity upstream.

Three email generation modes based on signal tier:

Tier 1 (hard signal - opening with external event):
  "We saw you just raised Series B funding..."

Tier 2 (ICP fallback - opening with industry observation):
  "As a 500+ person retailer, data infrastructure at your scale..."

Tier 3 (website fallback - opening with website observation):
  "I noticed you recently launched a new checkout experience..."

Quality checks:
  - Signal present in body? (else regenerate)
  - Length <= max_words? (else shorten)
  - No forbidden words? (else regenerate)
  - Opening not repeated from last 20 emails? (else regenerate)

Output: Email draft persisted with downstream review metadata

Execution: Daily at 09:00
"""

import os
import sys
import uuid
from datetime import datetime
from typing import Dict, Optional, Tuple

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from config import (
    DB_PATH,
    ANTHROPIC_API_KEY,
    COUNTRY_EMAIL_LANGUAGE,
    TEST_MODE,
    OUTREACH_MODE,
    get_active_countries,
)
from monitoring.cost_tracker import (
    check_api_cap,
    check_daily_budget,
    check_resource_capacity,
    get_resource_summary,
    record_resource_usage,
)
from app.core.database import get_connection
from app.domain.email.email_store import EmailDraftStore
from app.workflows.email_generation import diagnostics as email_generation_diagnostics
from app.domain.email.prompt_builder import EmailPromptBuilder
from app.domain.email.quality_validator import EmailQualityValidator
from app.workflows.email_generation.generation_orchestrator import (
    EmailGenerationOrchestrator,
    EmailGenerationOutcome,
)
from mailing.generate_outreach import (
    generate_email as generate_outreach_email,
    prepare_signal_hook_input,
    validate_email as validate_generated_email,
)
from mailing.signal_copy_helpers import (
    has_signal_mention as shared_has_signal_mention,
    normalize_signal_summary as shared_normalize_signal_summary,
)


class PersonalizationAgent:
    """Orchestrates signal-based email generation for already-routed leads."""

    # Forbidden words
    FORBIDDEN_WORDS = [
        "synergy",
        "leverage",
        "deep dive",
        "reach out",
        "touch base",
        "game-changer",
        "innovative",
        "seamless",
        "holistic",
        "scalable",
        "paradigm shift",
        "best practice",
        "40% faster",
        "cut costs by",
    ]

    # Quality thresholds
    TIER_1_MAX_WORDS = 120
    TIER_2_MAX_WORDS = 120
    TIER_3_MAX_WORDS = 120
    MAX_SUBJECT_WORDS = 8
    MAX_RETRIES = 2
    NUMERIC_CLAIM_PATTERNS = (
        r"\b\d+(?:\.\d+)?\s?%",  # percentages
        r"\b\d+(?:\.\d+)?x\b",  # x-multipliers
        r"\b(?:increase|decrease|improve|improved|boost|reduce|reduced|cut|save|saved)\b.{0,30}\b\d+",
        r"\b\d+.{0,20}\b(?:faster|slower|better|cheaper|more efficient|lower cost|higher roi)\b",
    )
    ACTIONABLE_EMAIL_STATUSES = ("draft", "queued", "sent")
    ACTIONABLE_REVIEW_STATUSES = (
        "pending",
        "pending_slack_review",
        "approved",
        "auto_approved",
        "auto_sent",
    )

    def __init__(self):
        """Initialize personalization agent."""
        self.db_path = DB_PATH
        self.stats = {
            "generation_attempted_count": 0,
            "generation_completed_count": 0,
            "generation_blocked_resource_count": 0,
            "generation_blocked_country_count": 0,
            "generation_blocked_budget_count": 0,
            "generation_blocked_missing_data_count": 0,
            "generation_blocked_quality_count": 0,
            "quality_passed_count": 0,
            "quality_failed_count": 0,
            "quality_not_run_count": 0,
            "draft_store_attempted_count": 0,
            "draft_store_success_count": 0,
            "draft_store_failed_count": 0,
            "draft_store_duplicate_count": 0,
            "pending_review_created_count": 0,
            "emails_generated": 0,
            "emails_quality_passed": 0,
            "emails_quality_failed": 0,
            "emails_stored": 0,
            "tier_1_generated": 0,
            "tier_2_generated": 0,
            "tier_3_generated": 0,
        }
        self.current_run_id = ""
        self.debug_records: list[dict] = []
        self.prompt_builder = EmailPromptBuilder(
            country_email_language=COUNTRY_EMAIL_LANGUAGE,
            normalize_signal_summary_fn=shared_normalize_signal_summary,
        )
        self.quality_validator = EmailQualityValidator(
            forbidden_words=self.FORBIDDEN_WORDS,
            max_subject_words=self.MAX_SUBJECT_WORDS,
            numeric_claim_patterns=self.NUMERIC_CLAIM_PATTERNS,
            has_signal_mention_fn=shared_has_signal_mention,
        )
        self.email_store = EmailDraftStore(get_connection_fn=get_connection)
        self.generation_orchestrator = EmailGenerationOrchestrator(
            get_connection_fn=get_connection,
            prompt_builder=self.prompt_builder,
            quality_validator=self.quality_validator,
            email_store=self.email_store,
            stats=self.stats,
            max_retries=self.MAX_RETRIES,
            tier_1_max_words=self.TIER_1_MAX_WORDS,
            tier_2_max_words=self.TIER_2_MAX_WORDS,
            tier_3_max_words=self.TIER_3_MAX_WORDS,
            actionable_email_statuses=self.ACTIONABLE_EMAIL_STATUSES,
            actionable_review_statuses=self.ACTIONABLE_REVIEW_STATUSES,
        )

    def _reset_run_state(self):
        self.current_run_id = self.current_run_id or str(uuid.uuid4())[:8]
        self.debug_records = []
        for key in self.stats:
            self.stats[key] = 0

    def _sync_summary_stats(self):
        self.stats["emails_generated"] = self.stats["generation_completed_count"]
        self.stats["emails_quality_passed"] = self.stats["quality_passed_count"]
        self.stats["emails_quality_failed"] = self.stats["quality_failed_count"]
        self.stats["emails_stored"] = self.stats["draft_store_success_count"]
        self.stats["generation_blocked_budget_count"] = self.stats["generation_blocked_resource_count"]

    @staticmethod
    def _signal_check_failed(checks: list[tuple[str, bool]]) -> bool:
        """Return True when the failing quality gate is specifically signal mention."""
        return any(name == "Signal mentioned" and not passed for name, passed in checks)

    def _should_use_icp_fallback_first(
        self,
        signal_type: str,
        raw_signal_summary: str,
        company_name: str,
    ) -> bool:
        """
        Use ICP fallback immediately when the Tier 1 signal is missing or not clearly
        about the target company.
        """
        return self.generation_orchestrator._should_use_icp_fallback_first(
            signal_type,
            raw_signal_summary,
            company_name,
        )

    def generate_email_with_trace(self, lead_id: int) -> EmailGenerationOutcome:
        return self.generation_orchestrator.generate_email_with_trace(
            lead_id,
            prepare_signal_hook_input_fn=self._prepare_signal_hook_input,
            generate_outreach_email_fn=self._generate_outreach_email,
            quality_check_fn=self.quality_check,
            validate_generated_email_fn=self._validate_generated_email,
            check_daily_budget_fn=self._check_daily_budget,
            check_api_cap_fn=self._check_api_cap,
            log_api_call_fn=self._log_api_call,
            test_mode=TEST_MODE,
            anthropic_api_key=ANTHROPIC_API_KEY,
        )

    def _attempt_generation_path(
        self,
        lead_data: Dict,
        signal_data: Dict,
        company_data: Dict,
        tier: int,
        max_words: int,
        generation_path: str,
        stored_signal_type: str,
    ) -> tuple[Optional[Dict], Optional[str]]:
        """
        Try one personalization path and return either email data or a fallback reason.
        """
        return self.generation_orchestrator._attempt_generation_path(
            lead_data=lead_data,
            signal_data=signal_data,
            company_data=company_data,
            tier=tier,
            max_words=max_words,
            generation_path=generation_path,
            stored_signal_type=stored_signal_type,
            generate_outreach_email_fn=self._generate_outreach_email,
            quality_check_fn=self.quality_check,
            validate_generated_email_fn=self._validate_generated_email,
            check_daily_budget_fn=self._check_daily_budget,
            check_api_cap_fn=self._check_api_cap,
            log_api_call_fn=self._log_api_call,
            test_mode=TEST_MODE,
            anthropic_api_key=ANTHROPIC_API_KEY,
        )

    def generate_email(self, lead_id: int) -> Optional[Dict]:
        """
        Generate personalized email for lead based on signal.

        Args:
            lead_id: Lead to generate email for

        Returns:
            Email data (subject, body, signal_type) or None
        """
        outcome = self.generate_email_with_trace(lead_id)
        return outcome.email_data if outcome.quality_status == "passed" else None

    @staticmethod
    def _normalize_signal_summary(
        signal_type: str,
        signal_summary: str,
        company_name: str,
        job_title: str,
    ) -> str:
        """
        Backwards-compatible wrapper around the shared outreach signal contract.
        """
        builder = EmailPromptBuilder(
            country_email_language=COUNTRY_EMAIL_LANGUAGE,
            normalize_signal_summary_fn=shared_normalize_signal_summary,
        )
        return builder.normalize_signal_summary(
            signal_type=signal_type,
            signal_summary=signal_summary,
            company_name=company_name,
            job_title=job_title,
        )

    def _get_email_language(self, country: str) -> str:
        """Return the email language for a given country code."""
        return self.prompt_builder.get_email_language(country)

    def _determine_tier(self, signal_type: str) -> int:
        """Determine tier from signal type."""
        return self.prompt_builder.determine_tier(signal_type)

    def build_prompt_tier_1(self, lead: Dict, signal: Dict, company: Dict, language: str = "English") -> str:
        """Build Claude prompt for Tier 1 (hard signal)."""
        return self.prompt_builder.build_prompt_tier_1(lead, signal, company, language)

    def build_prompt_tier_2(self, lead: Dict, company: Dict, language: str = "English") -> str:
        """Build Claude prompt for Tier 2 (ICP match fallback)."""
        return self.prompt_builder.build_prompt_tier_2(lead, company, language)

    def build_prompt_tier_3(self, lead: Dict, company: Dict, language: str = "English") -> str:
        """Build Claude prompt for Tier 3 (website observation)."""
        return self.prompt_builder.build_prompt_tier_3(lead, company, language)

    def quality_check(
        self,
        subject: str,
        body: str,
        lead: Dict,
        signal: Dict,
        max_words: int,
        return_checks: bool = False,
    ) -> bool | tuple[bool, list[tuple[str, bool]]]:
        """
        Run quality checks on generated email.

        Args:
            subject: Email subject
            body: Email body
            lead: Lead data
            signal: Signal data
            max_words: Max allowed words in body

        Returns:
            True if passes all checks
        """
        return self.quality_validator.quality_check(
            subject,
            body,
            lead,
            signal,
            max_words,
            return_checks=return_checks,
        )

    def _has_signal_mention(self, signal_type: str, signal_summary: str, body_text: str) -> bool:
        return self.quality_validator.has_signal_mention(signal_type, signal_summary, body_text)

    @classmethod
    def _contains_unverified_numeric_claim(cls, text: str) -> bool:
        """
        Detect likely fabricated numeric performance claims.
        Allows neutral scheduling numbers (e.g. 15-minute call) but blocks claims.
        """
        return EmailQualityValidator.contains_unverified_numeric_claim(
            text,
            numeric_claim_patterns=cls.NUMERIC_CLAIM_PATTERNS,
        )

    def store_email_draft(
        self, lead_id: int, signal_id: int | None, email_data: Dict
    ) -> Optional[int]:
        """Store generated email as draft in database."""
        outcome = self.store_email_draft_with_status(lead_id, signal_id, email_data)
        return outcome.email_id if outcome.status.startswith("stored_") else None

    def store_email_draft_with_status(
        self,
        lead_id: int,
        signal_id: int | None,
        email_data: Dict,
    ):
        return self.email_store.store_email_draft_with_status(lead_id, signal_id, email_data)

    def process_signal_ready_leads(self) -> Tuple[int, int]:
        """
        Generate emails for all signal_ready leads.

        Returns:
            (emails_generated, emails_stored)
        """
        self._reset_run_state()

        lead_rows = self.generation_orchestrator._get_signal_ready_leads()
        active_countries = get_active_countries()
        for lead_id, first_name, company_name, country in lead_rows:
            first_name = (first_name or "").strip()
            country = (country or "").strip().upper()
            if active_countries is not None and country and country not in active_countries:
                self.stats["generation_blocked_country_count"] += 1
                self.stats["quality_not_run_count"] += 1
                print(
                    f"[personalization] lead={lead_id} blocked_country=true "
                    f"reason=outreach_country_blocked company={company_name or 'unknown'} "
                    f"country={country} mode={OUTREACH_MODE}"
                )
                self.debug_records.append(
                    self._build_generation_debug_record(
                        outcome=EmailGenerationOutcome(
                            lead_id=lead_id,
                            company_id=0,
                            company_name=company_name or "",
                            activation_mode="signal_based",
                            signal_source="unknown",
                            signal_type="",
                            generation_attempted=False,
                            generation_completed=False,
                            quality_status="not_run",
                            failure_reason="outreach_country_blocked",
                        ),
                        draft_store_attempted=False,
                        draft_store_status="store_skipped_country",
                        review_status="",
                    )
                )
                continue

            if not first_name:
                self.stats["generation_blocked_missing_data_count"] += 1
                self.stats["quality_not_run_count"] += 1
                outcome = EmailGenerationOutcome(
                    lead_id=lead_id,
                    company_id=0,
                    company_name="",
                    activation_mode="signal_based",
                    signal_source="unknown",
                    signal_type="",
                    generation_attempted=False,
                    generation_blocked_missing_data=True,
                    quality_status="not_run",
                    failure_reason="missing_first_name",
                )
                self.debug_records.append(
                    self._build_generation_debug_record(
                        outcome=outcome,
                        draft_store_attempted=False,
                        draft_store_status="store_skipped_missing_data",
                        review_status="",
                    )
                )
                print(f"[personalization] lead={lead_id} blocked_missing_data missing_first_name=true")
                continue

            self.stats["generation_attempted_count"] += 1
            outcome = self.generate_email_with_trace(lead_id)

            if outcome.generation_blocked_budget:
                self.stats["generation_blocked_resource_count"] += 1
                self.stats["generation_blocked_budget_count"] += 1
                self.stats["quality_not_run_count"] += 1
                print(
                    f"[personalization] lead={lead_id} blocked_by_resource before_generation=true "
                    f"reason={outcome.resource_block_reason or outcome.failure_reason or 'llm_daily_personalization_cap_exceeded'} "
                    f"activation_mode={outcome.activation_mode} signal_source={outcome.signal_source}"
                )
                self.debug_records.append(
                    self._build_generation_debug_record(
                        outcome=outcome,
                        draft_store_attempted=False,
                        draft_store_status="store_skipped_resource",
                        review_status="",
                    )
                )
                continue

            if outcome.generation_blocked_missing_data:
                self.stats["generation_blocked_missing_data_count"] += 1
                self.stats["quality_not_run_count"] += 1
                print(
                    f"[personalization] lead={lead_id} blocked_missing_data=true "
                    f"failure_reason={outcome.failure_reason or 'missing_context'}"
                )
                self.debug_records.append(
                    self._build_generation_debug_record(
                        outcome=outcome,
                        draft_store_attempted=False,
                        draft_store_status="store_skipped_missing_data",
                        review_status="",
                    )
                )
                continue

            if outcome.generation_completed:
                self.stats["generation_completed_count"] += 1
                if outcome.tier == 1:
                    self.stats["tier_1_generated"] += 1
                elif outcome.tier == 2:
                    self.stats["tier_2_generated"] += 1
                elif outcome.tier == 3:
                    self.stats["tier_3_generated"] += 1

            draft_store_attempted = False
            draft_store_status = "not_attempted"
            review_status = ""

            if outcome.quality_status == "passed" and outcome.email_data:
                self.stats["quality_passed_count"] += 1
                self.stats["draft_store_attempted_count"] += 1
                draft_store_attempted = True
                signal_id = self.generation_orchestrator._get_signal_id_for_lead(lead_id)
                store_outcome = self.store_email_draft_with_status(lead_id, signal_id, outcome.email_data)
                draft_store_status = store_outcome.status
                if draft_store_status == "duplicate_existing_draft":
                    draft_store_status = "store_skipped_duplicate_existing_draft"
                review_status = store_outcome.review_status
                if store_outcome.status.startswith("stored_"):
                    self.stats["draft_store_success_count"] += 1
                    if store_outcome.status == "stored_pending_review":
                        self.stats["pending_review_created_count"] += 1
                    print(
                        f"[personalization] lead={lead_id} generation_completed=true "
                        f"quality_status=passed draft_store_success=true "
                        f"draft_store_status={store_outcome.status}"
                    )
                else:
                    self.stats["draft_store_failed_count"] += 1
                    if store_outcome.status == "duplicate_existing_draft":
                        self.stats["draft_store_duplicate_count"] += 1
                        outcome.failure_reason = "duplicate_existing_draft"
                    else:
                        outcome.failure_reason = store_outcome.error_message or outcome.failure_reason
                    print(
                        f"[personalization] lead={lead_id} generation_completed=true "
                        f"quality_status=passed draft_store_success=false "
                        f"draft_store_status={draft_store_status}"
                    )
            elif outcome.quality_status == "failed":
                self.stats["quality_failed_count"] += 1
                self.stats["generation_blocked_quality_count"] += 1
                draft_store_status = "store_skipped_quality"
                print(
                    f"[personalization] lead={lead_id} generation_completed=true "
                    f"quality_status=failed draft_store_success=false"
                )
            else:
                self.stats["quality_not_run_count"] += 1
                draft_store_status = (
                    "store_skipped_resource"
                    if outcome.generation_blocked_budget
                    else "store_skipped_missing_data"
                )
                print(
                    f"[personalization] lead={lead_id} generation_completed={str(outcome.generation_completed).lower()} "
                    f"quality_status={outcome.quality_status}"
                )

            self.debug_records.append(
                self._build_generation_debug_record(
                    outcome=outcome,
                    draft_store_attempted=draft_store_attempted,
                    draft_store_status=draft_store_status,
                    review_status=review_status,
                )
            )

        self._sync_summary_stats()
        email_generation_diagnostics.write_email_debug_csv(self.debug_records)
        return (self.stats["generation_completed_count"], self.stats["draft_store_success_count"])

    def _build_generation_debug_record(
        self,
        *,
        outcome: EmailGenerationOutcome,
        draft_store_attempted: bool,
        draft_store_status: str,
        review_status: str,
    ) -> dict:
        return {
            "run_id": self.current_run_id or "unknown",
            "lead_id": outcome.lead_id,
            "company_id": outcome.company_id,
            "company_name": outcome.company_name,
            "activation_mode": outcome.activation_mode,
            "signal_source": outcome.signal_source,
            "signal_type": outcome.signal_type,
            "generation_attempted": outcome.generation_attempted,
            "generation_completed": outcome.generation_completed,
            "generation_blocked_budget": outcome.generation_blocked_budget,
            "generation_blocked_missing_data": outcome.generation_blocked_missing_data,
            "generation_blocked_quality": outcome.generation_blocked_quality,
            "quality_status": outcome.quality_status,
            "quality_not_run": outcome.quality_status == "not_run",
            "draft_store_attempted": draft_store_attempted,
            "draft_store_status": draft_store_status,
            "review_status": review_status,
            "failure_reason": outcome.failure_reason,
            "created_at": outcome.created_at,
        }

    def run_personalization_pipeline(self):
        """Run the full personalization pipeline."""
        self.current_run_id = str(uuid.uuid4())[:8]
        print(f"\n🚀 Starting Personalization pipeline...")
        print(f"🤖 LLM: {self.generation_orchestrator.email_model()}\n")

        # Process all signal_ready leads
        generated, stored = self.process_signal_ready_leads()

        # Print stats
        print(f"📊 Personalization Statistics:")
        print(f"  ✓ Emails generated: {self.stats['emails_generated']}")
        print(f"  ✓ Generation attempted: {self.stats['generation_attempted_count']}")
        print(f"  ✓ Resource blocked: {self.stats['generation_blocked_resource_count']}")
        print(f"  ✓ Country blocked: {self.stats['generation_blocked_country_count']}")
        print(f"  ✓ Missing data blocked: {self.stats['generation_blocked_missing_data_count']}")
        print(f"  ✓ Quality passed: {self.stats['emails_quality_passed']}")
        print(f"  ✓ Quality failed: {self.stats['emails_quality_failed']}")
        print(f"  ✓ Quality not run: {self.stats['quality_not_run_count']}")
        print(f"  ✓ Draft stores attempted: {self.stats['draft_store_attempted_count']}")
        print(f"  ✓ Draft stores succeeded: {self.stats['draft_store_success_count']}")
        print(f"  ✓ Pending review created: {self.stats['pending_review_created_count']}")
        print(f"  ✓ Tier 1: {self.stats['tier_1_generated']}")
        print(f"  ✓ Tier 2: {self.stats['tier_2_generated']}")
        print(f"  ✓ Tier 3: {self.stats['tier_3_generated']}")
        resource_summary = get_resource_summary("today")
        llm = resource_summary.get("providers", {}).get("llm", {})
        print(
            "  ✓ LLM calls today: "
            f"{llm.get('today_used', 0)} / {llm.get('today_cap', 'n/a')} "
            f"(remaining_total={llm.get('remaining_total', 'n/a')})"
        )
        print(f"\n✅ Personalization pipeline complete!\n")
        return self.debug_records

    @staticmethod
    def _prepare_signal_hook_input(*, signal: Dict, company: Dict, lead: Dict) -> str:
        return prepare_signal_hook_input(signal=signal, company=company, lead=lead)

    @staticmethod
    def _generate_outreach_email(*, lead: Dict, signal: Dict, company: Dict, tier: int):
        return generate_outreach_email(lead=lead, signal=signal, company=company, tier=tier)

    @staticmethod
    def _validate_generated_email(subject: str, body: str, lead: Dict, signal: Dict) -> bool:
        return validate_generated_email(subject, body, lead, signal)

    @staticmethod
    def _check_daily_budget():
        return check_resource_capacity(
            "llm",
            stage="personalization",
            operation="email_generation",
            units_requested=1,
            unit_type="calls",
        )

    @staticmethod
    def _check_api_cap(api_name: str) -> bool:
        if api_name == "anthropic":
            return not check_resource_capacity(
                "llm",
                stage="personalization",
                operation="email_generation",
                units_requested=1,
                unit_type="calls",
            ).allowed
        return False

    @staticmethod
    def _log_api_call(service: str, *, call_count: int, cost_eur: float):
        provider = "llm" if service == "anthropic" else service
        return record_resource_usage(
            provider,
            stage="personalization",
            operation="email_generation",
            units_used=call_count,
            unit_type="calls" if provider == "llm" else "credits",
            metadata={"legacy_cost_eur": cost_eur, "service": service},
        )


if __name__ == "__main__":
    agent = PersonalizationAgent()
    agent.run_personalization_pipeline()
