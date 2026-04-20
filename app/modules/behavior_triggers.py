"""
SalesAgent V4 — Behavior Triggers Module

Creates follow-up emails based on engagement triggers:
  - click     → same day, short "saw you clicked" follow-up
  - opens_3x  → Day 3, gentle check-in
  - silence_7d → breakup email (last attempt)

Max follow-ups: 3 per sequence (config: BEHAVIOR_CONFIG.max_follow_ups_per_sequence)
All follow-ups go to Mode 1 review (pending) — never auto-sent.

Execution: Called by SignalAgent (14:00 daily)
"""

import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from config import DB_PATH, BEHAVIOR_CONFIG, ANTHROPIC_API_KEY, ANTHROPIC_MODEL
from app.core.database import get_connection, db_connection
from app.domain.state_machine import LEAD_FOLLOW_UP_ELIGIBLE_STATUSES


# Follow-up templates — used as fallback if Claude is unavailable
_TEMPLATES = {
    "click": (
        "Aanvullende vraag over onze aanpak",
        (
            "Ik zag dat je eerder even gekeken hebt naar de informatie die ik had gestuurd.\n\n"
            "Heeft het je aan het denken gezet? Ik hoor graag of er vragen zijn of dat het ergens op aansluit."
        ),
    ),
    "opens_3x": (
        "Nog even terug",
        (
            "Ik stuur je nog een korte opvolging, want ik merk dat mijn vorige bericht in de buurt blijft.\n\n"
            "Is er een concreet vraagstuk waar ik mee kan helpen? Of is de timing gewoon niet goed?"
        ),
    ),
    "silence_7d": (
        "Ik laat het hierbij",
        (
            "Ik heb een paar keer contact gezocht maar nog niets terug gehoord — dat begrijp ik.\n\n"
            "Ik laat het hierbij voor nu. Mocht de behoefte veranderen, dan kun je me altijd bereiken."
        ),
    ),
}


class BehaviorTriggerEngine:
    """Determines which leads need follow-ups based on engagement."""

    def __init__(self):
        self.db_path = DB_PATH
        self.max_follow_ups = BEHAVIOR_CONFIG["max_follow_ups_per_sequence"]

    def should_skip_lead(self, lead_id: int) -> bool:
        """
        Return True if this lead should not receive a follow-up.

        Skips: in_conversation, unsubscribed, archived, or at max follow-ups.
        """
        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("SELECT status FROM leads WHERE id = ?", (lead_id,))
        row = cursor.fetchone()
        if not row or row["status"] not in LEAD_FOLLOW_UP_ELIGIBLE_STATUSES:
            conn.close()
            return True

        cursor.execute(
            "SELECT COUNT(*) FROM emails WHERE lead_id = ? AND trigger_type IS NOT NULL AND status NOT IN ('rejected', 'cancelled')",
            (lead_id,),
        )
        follow_up_count = cursor.fetchone()[0]
        conn.close()

        return follow_up_count >= self.max_follow_ups

    def _get_lead_context(self, lead_id: int) -> dict:
        """Fetch lead + company + original email for context."""
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT l.first_name, l.last_name, l.email, l.job_title,
                   c.name as company, c.country, c.industry,
                   e.subject as orig_subject, e.body_text as orig_body,
                   e.id as orig_email_id, e.signal_id,
                   e.sequence_step,
                   l.company_id
            FROM leads l
            JOIN companies c ON c.id = l.company_id
            JOIN emails e ON e.lead_id = l.id AND e.status = 'sent'
            WHERE l.id = ?
            ORDER BY e.sent_at DESC, e.id DESC
            LIMIT 1
            """,
            (lead_id,),
        )
        row = cursor.fetchone()
        conn.close()
        return dict(row) if row else {}

    def _generate_with_claude(
        self, lead: dict, trigger_type: str
    ) -> tuple[str, str] | None:
        """
        Try to generate a contextual follow-up via Claude.
        Returns (subject, body) or None if unavailable.
        """
        if not ANTHROPIC_API_KEY:
            return None

        try:
            import anthropic

            trigger_descriptions = {
                "click": "clicked a link in the email but did not reply",
                "opens_3x": "opened the email 3 or more times but did not reply",
                "silence_7d": "has not opened or replied after 7 days — this is the final breakup message",
            }

            prompt = f"""Write a short B2B follow-up email in {'Dutch' if lead.get('country') == 'NL' else 'English'}.

Context:
- Recipient: {lead['first_name']} {lead['last_name']}, {lead['job_title']} at {lead['company']}
- Trigger: They {trigger_descriptions.get(trigger_type, trigger_type)}
- Original email subject: {lead.get('orig_subject', 'N/A')}
- Sequence step: {(lead.get('sequence_step') or 1) + 1}

Rules:
- Max {'80' if trigger_type != 'silence_7d' else '60'} words
- No salutation ("Hi {lead['first_name']}," will be added automatically)
- No sign-off
- For silence_7d: make it a clear, kind breakup — no pressure, leave door open
- Return JSON only: {{"subject": "...", "body": "..."}}"""

            client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
            message = client.messages.create(
                model=ANTHROPIC_MODEL,
                max_tokens=300,
                messages=[{"role": "user", "content": prompt}],
            )

            import json, re
            text = message.content[0].text
            match = re.search(r'\{.*\}', text, re.DOTALL)
            if match:
                data = json.loads(match.group())
                return data.get("subject"), data.get("body")
        except Exception as e:
            print(f"  ⚠️  Claude follow-up generation failed: {e}")

        return None

    def create_follow_up_email(self, lead_id: int, trigger_type: str) -> int | None:
        """
        Create a follow-up email draft for a lead.

        Args:
            lead_id: Lead to follow up with
            trigger_type: 'click', 'opens_3x', or 'silence_7d'

        Returns:
            New email_id, or None if skipped
        """
        if self.should_skip_lead(lead_id):
            return None

        lead = self._get_lead_context(lead_id)
        if not lead:
            return None

        # Try Claude first, fall back to template
        result = self._generate_with_claude(lead, trigger_type)
        if result and result[0] and result[1]:
            subject, body = result
        else:
            subject, body = _TEMPLATES[trigger_type]

        parent_subject = str(lead.get("orig_subject") or "").strip()
        if parent_subject:
            subject = parent_subject

        next_step = (lead.get("sequence_step") or 1) + 1

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO emails (
                lead_id, company_id, signal_id,
                subject, body_text,
                sequence_step, trigger_type,
                status, review_status,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'draft', 'pending', ?, ?)
            """,
            (
                lead_id,
                lead["company_id"],
                lead.get("signal_id"),
                subject,
                body,
                next_step,
                trigger_type,
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
        email_id = cursor.lastrowid
        conn.commit()
        conn.close()

        print(f"  ✓ Follow-up created: lead {lead_id} ({trigger_type}) → email {email_id}")
        return email_id


if __name__ == "__main__":
    engine = BehaviorTriggerEngine()
