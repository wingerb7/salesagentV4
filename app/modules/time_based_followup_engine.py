from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from config import ANTHROPIC_API_KEY, ANTHROPIC_MODEL, BEHAVIOR_CONFIG
from app.core.database import db_connection
from app.domain.state_machine import LEAD_FOLLOW_UP_ELIGIBLE_STATUSES


@dataclass(frozen=True, slots=True)
class TimeBasedFollowUpRule:
    trigger_type: str
    source_sequence_step: int
    next_sequence_step: int
    delay_days: int
    subject: str
    body: str
    max_words: int


TIME_BASED_FOLLOW_UP_RULES: dict[str, TimeBasedFollowUpRule] = {
    "silence_4d": TimeBasedFollowUpRule(
        trigger_type="silence_4d",
        source_sequence_step=1,
        next_sequence_step=2,
        delay_days=BEHAVIOR_CONFIG["time_based_follow_up_delays_days"]["silence_4d"],
        subject="Quick follow-up",
        body=(
            "Just checking whether the timing was off, or if this is something "
            "I should revisit later."
        ),
        max_words=80,
    ),
    "silence_9d": TimeBasedFollowUpRule(
        trigger_type="silence_9d",
        source_sequence_step=2,
        next_sequence_step=3,
        delay_days=BEHAVIOR_CONFIG["time_based_follow_up_delays_days"]["silence_9d"],
        subject="Still worth a conversation?",
        body=(
            "I wanted to follow up once more in case this got buried. "
            "If the timing is not right, I can close the loop here."
        ),
        max_words=80,
    ),
    "silence_21d": TimeBasedFollowUpRule(
        trigger_type="silence_21d",
        source_sequence_step=3,
        next_sequence_step=4,
        delay_days=BEHAVIOR_CONFIG["time_based_follow_up_delays_days"]["silence_21d"],
        subject="Closing the loop",
        body=(
            "I have not heard back, so I will leave this here for now. "
            "If the timing changes later, feel free to reach out."
        ),
        max_words=60,
    ),
}


class TimeBasedFollowUpEngine:
    """Evaluate silence triggers and create follow-up drafts from database state."""

    def __init__(
        self,
        *,
        db_connection_factory=db_connection,
        copy_builder_fn: Callable[[dict, TimeBasedFollowUpRule], tuple[str, str]] | None = None,
        rules: dict[str, TimeBasedFollowUpRule] | None = None,
        max_follow_ups_per_sequence: int | None = None,
    ):
        self.db_connection_factory = db_connection_factory
        self.copy_builder_fn = copy_builder_fn
        self.rules = dict(rules or TIME_BASED_FOLLOW_UP_RULES)
        self.max_follow_ups_per_sequence = (
            max_follow_ups_per_sequence or BEHAVIOR_CONFIG["max_follow_ups_per_sequence"]
        )

    @staticmethod
    def _normalize(value: object) -> str:
        return str(value or "").strip().lower()

    def _candidate_rows(self, rule: TimeBasedFollowUpRule) -> list[dict]:
        with self.db_connection_factory() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT
                    l.id AS lead_id,
                    l.status AS lead_status,
                    l.first_name,
                    l.last_name,
                    l.job_title,
                    l.email AS lead_email,
                    l.company_id,
                    c.name AS company_name,
                    c.country,
                    e.id AS source_email_id,
                    e.subject AS source_subject,
                    e.sent_at,
                    e.sequence_step AS source_sequence_step,
                    e.trigger_type AS source_trigger_type
                FROM emails e
                JOIN leads l ON l.id = e.lead_id
                JOIN companies c ON c.id = l.company_id
                WHERE e.status = 'sent'
                  AND e.sequence_step = ?
                  AND e.sent_at IS NOT NULL
                  AND e.sent_at <= datetime('now', ?)
                ORDER BY e.sent_at ASC, e.id ASC
                """,
                (rule.source_sequence_step, f"-{rule.delay_days} days"),
            )
            return [dict(row) for row in cursor.fetchall()]

    def _existing_follow_up_exists(self, lead_id: int, rule: TimeBasedFollowUpRule) -> bool:
        with self.db_connection_factory() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT 1
                FROM emails
                WHERE lead_id = ?
                  AND trigger_type = ?
                  AND sequence_step = ?
                  AND status NOT IN ('rejected', 'cancelled')
                LIMIT 1
                """,
                (lead_id, rule.trigger_type, rule.next_sequence_step),
            )
            return cursor.fetchone() is not None

    def _active_follow_up_count(self, lead_id: int) -> int:
        with self.db_connection_factory() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT COUNT(*)
                FROM emails
                WHERE lead_id = ?
                  AND trigger_type IS NOT NULL
                  AND status NOT IN ('rejected', 'cancelled')
                """,
                (lead_id,),
            )
            row = cursor.fetchone()
            return int(row[0] or 0) if row else 0

    def _has_reply(self, lead_id: int) -> bool:
        with self.db_connection_factory() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT 1 FROM replies WHERE lead_id = ? LIMIT 1",
                (lead_id,),
            )
            return cursor.fetchone() is not None

    def _has_unsubscribe(self, lead_id: int) -> bool:
        with self.db_connection_factory() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT 1 FROM unsubscribe_log WHERE lead_id = ? LIMIT 1",
                (lead_id,),
            )
            if cursor.fetchone() is not None:
                return True

            cursor.execute(
                "SELECT status FROM leads WHERE id = ?",
                (lead_id,),
            )
            row = cursor.fetchone()
            return bool(row and self._normalize(row[0]) == "unsubscribed")

    def _has_bounce(self, lead_id: int) -> bool:
        with self.db_connection_factory() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT 1
                FROM events
                WHERE lead_id = ?
                  AND event_type IN ('bounce', 'hard_bounce', 'soft_bounce')
                LIMIT 1
                """,
                (lead_id,),
            )
            return cursor.fetchone() is not None

    def _stop_reason(self, lead: dict, rule: TimeBasedFollowUpRule) -> str | None:
        lead_status = self._normalize(lead.get("lead_status"))
        lead_id = int(lead["lead_id"])

        if lead_status not in LEAD_FOLLOW_UP_ELIGIBLE_STATUSES:
            return f"lead_status={lead_status or 'unknown'}"

        if self._has_reply(lead_id):
            return "reply_exists"

        if self._has_unsubscribe(lead_id):
            return "unsubscribe_state"

        if self._has_bounce(lead_id):
            return "bounce_recorded"

        if self._existing_follow_up_exists(lead_id, rule):
            return f"{rule.trigger_type}_already_exists"

        if self._active_follow_up_count(lead_id) >= self.max_follow_ups_per_sequence:
            return "max_follow_ups_reached"

        return None

    def _build_copy(self, lead: dict, rule: TimeBasedFollowUpRule) -> tuple[str, str]:
        if self.copy_builder_fn is not None:
            return self.copy_builder_fn(lead, rule)

        if ANTHROPIC_API_KEY:
            try:
                import anthropic
                import json
                import re

                language = "Dutch" if self._normalize(lead.get("country")) == "nl" else "English"
                prompt = f"""Write a short B2B follow-up email in {language}.

Context:
- Recipient: {lead.get('first_name')} {lead.get('last_name')}, {lead.get('job_title')} at {lead.get('company_name')}
- Trigger: {rule.trigger_type}
- Last sent sequence step: {rule.source_sequence_step}
- Next sequence step: {rule.next_sequence_step}

Rules:
- Max {rule.max_words} words
- No salutation
- No sign-off
- Keep it calm and direct
- Return JSON only: {{"subject": "...", "body": "..."}}"""

                client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
                message = client.messages.create(
                    model=ANTHROPIC_MODEL,
                    max_tokens=300,
                    messages=[{"role": "user", "content": prompt}],
                )
                text = message.content[0].text
                match = re.search(r"\{.*\}", text, re.DOTALL)
                if match:
                    data = json.loads(match.group())
                    subject = data.get("subject")
                    body = data.get("body")
                    if subject and body:
                        return subject, body
            except Exception as exc:
                print(f"  ⚠️  Follow-up generation failed for {rule.trigger_type}: {exc}")

        return rule.subject, rule.body

    def _persist_follow_up(self, lead: dict, rule: TimeBasedFollowUpRule) -> int:
        generated_subject, body = self._build_copy(lead, rule)
        parent_subject = str(lead.get("source_subject") or "").strip()
        subject = parent_subject or generated_subject
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        with self.db_connection_factory() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO emails (
                    lead_id, company_id, signal_id,
                    subject, body_text,
                    sequence_step, trigger_type,
                    status, review_status,
                    created_at, updated_at
                ) VALUES (?, ?, NULL, ?, ?, ?, ?, 'draft', 'pending', ?, ?)
                """,
                (
                    lead["lead_id"],
                    lead["company_id"],
                    subject,
                    body,
                    rule.next_sequence_step,
                    rule.trigger_type,
                    now,
                    now,
                ),
            )
            return int(cursor.lastrowid)

    def _load_single_candidate(self, lead_id: int, rule: TimeBasedFollowUpRule) -> dict | None:
        with self.db_connection_factory() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT
                    l.id AS lead_id,
                    l.status AS lead_status,
                    l.first_name,
                    l.last_name,
                    l.job_title,
                    l.email AS lead_email,
                    l.company_id,
                    c.name AS company_name,
                    c.country,
                    e.id AS source_email_id,
                    e.subject AS source_subject,
                    e.sent_at,
                    e.sequence_step AS source_sequence_step
                FROM emails e
                JOIN leads l ON l.id = e.lead_id
                JOIN companies c ON c.id = l.company_id
                WHERE l.id = ?
                  AND e.status = 'sent'
                  AND e.sequence_step = ?
                  AND e.sent_at IS NOT NULL
                  AND e.sent_at <= datetime('now', ?)
                ORDER BY e.sent_at DESC, e.id DESC
                LIMIT 1
                """,
                (lead_id, rule.source_sequence_step, f"-{rule.delay_days} days"),
            )
            row = cursor.fetchone()
        return dict(row) if row else None

    def create_follow_up_email(self, lead_id: int, trigger_type: str) -> int | None:
        rule = self.rules.get(trigger_type)
        if not rule:
            return None

        row = self._load_single_candidate(lead_id, rule)
        if not row:
            return None

        lead = row
        if self._stop_reason(lead, rule):
            return None

        return self._persist_follow_up(lead, rule)

    def run_trigger(
        self,
        trigger_type: str,
        *,
        dry_run: bool = False,
        limit: int | None = None,
    ) -> list[int]:
        rule = self.rules.get(trigger_type)
        if not rule:
            return []

        eligible_lead_ids: list[int] = []
        skipped: list[tuple[int, str]] = []

        for lead in self._candidate_rows(rule):
            if limit is not None and len(eligible_lead_ids) >= limit:
                break

            reason = self._stop_reason(lead, rule)
            if reason:
                skipped.append((int(lead["lead_id"]), reason))
                print(f"      ↷ lead {lead['lead_id']} skipped for {trigger_type}: {reason}")
                continue

            if dry_run:
                eligible_lead_ids.append(int(lead["lead_id"]))
                print(
                    f"      ✓ lead {lead['lead_id']} eligible for {trigger_type} "
                    f"→ dry-run only"
                )
            else:
                email_id = self._persist_follow_up(lead, rule)
                eligible_lead_ids.append(int(lead["lead_id"]))
                print(
                    f"      ✓ lead {lead['lead_id']} eligible for {trigger_type} "
                    f"→ draft email {email_id}"
                )

        print(
            f"[follow-up] {trigger_type} eligible={len(eligible_lead_ids)} "
            f"skipped={len(skipped)} created={0 if dry_run else len(eligible_lead_ids)}"
        )
        return eligible_lead_ids

    def run_all_triggers(
        self,
        *,
        dry_run: bool = False,
        limit: int | None = None,
    ) -> dict[str, list[int]]:
        results: dict[str, list[int]] = {}
        remaining = limit
        for trigger_type in ("silence_4d", "silence_9d", "silence_21d"):
            if remaining is not None and remaining <= 0:
                results[trigger_type] = []
                continue

            trigger_limit = remaining
            trigger_results = self.run_trigger(
                trigger_type,
                dry_run=dry_run,
                limit=trigger_limit,
            )
            results[trigger_type] = trigger_results
            if remaining is not None:
                remaining -= len(trigger_results)
        return results
