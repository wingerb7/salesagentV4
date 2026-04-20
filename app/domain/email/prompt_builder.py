from __future__ import annotations

from typing import Dict


class EmailPromptBuilder:
    """Own prompt construction and prompt-related selection helpers."""

    def __init__(self, *, country_email_language: dict, normalize_signal_summary_fn):
        self.country_email_language = country_email_language
        self.normalize_signal_summary_fn = normalize_signal_summary_fn

    def normalize_signal_summary(
        self,
        signal_type: str,
        signal_summary: str,
        company_name: str,
        job_title: str,
    ) -> str:
        return self.normalize_signal_summary_fn(
            signal_type=signal_type,
            signal_summary=signal_summary,
            company_name=company_name,
            job_title=job_title,
        )

    def get_email_language(self, country: str) -> str:
        """Return the email language for a given country code."""
        return self.country_email_language.get((country or "").upper(), "English")

    @staticmethod
    def determine_tier(signal_type: str) -> int:
        """Determine tier from signal type."""
        if signal_type in ["icp_match", "no_signal_fallback"]:
            return 2
        if signal_type in ["website_observation"]:
            return 3
        return 1

    def build_prompt(self, lead: Dict, signal: Dict, company: Dict, language: str = "English") -> str:
        tier = self.determine_tier(signal.get("type", ""))
        if tier == 1:
            return self.build_prompt_tier_1(lead, signal, company, language)
        if tier == 2:
            return self.build_prompt_tier_2(lead, company, language)
        return self.build_prompt_tier_3(lead, company, language)

    @staticmethod
    def build_prompt_tier_1(
        lead: Dict,
        signal: Dict,
        company: Dict,
        language: str = "English",
    ) -> str:
        """Build Claude prompt for Tier 1 (hard signal)."""
        return f"""
Generate a professional outreach email for:

Prospect: {lead['first_name']} {lead['last_name']}, {lead['job_title']} at {company['name']}
Company: {company['name']} ({company['employees']} employees, {company['industry']}, {company['country']})
Signal: {signal['type']} — {signal['summary']}
Language: Write the entire email (subject and body) in {language}.

About AnalytixPower:
We help large companies (250+ employees) build and implement data platforms and AI platforms \
that actually work in production — not just strategy, but hands-on execution and delivery.

Proof point (do NOT quote verbatim — reference in one clause only if relevant): \
A Head of Advanced Business Analytics at Nationale Nederlanden said they could not have \
realized their data vision without AnalytixPower's execution support.

Our sweet spot: CDOs, Heads of Analytics, CTOs who have the ambition to modernize \
their data or AI platform but lack the execution capacity to get it done.

Instructions:
1. Start with the signal (1 sentence, make it specific to this signal)
2. Connect their specific situation to what AnalytixPower does: building and implementing \
data platforms and AI platforms. Focus on the execution gap — the difference between having \
a vision and actually delivering it. Never use vague terms like "tooling overhead", \
"pipeline impact", or "measurable ROI". (1 sentence maximum)
3. One CTA: 15 minute conversation
4. Tone: direct, human, no buzzwords
5. Max 120 words, subject max 8 words
6. Do not include a sign-off or closing (e.g. "Best,", "Kind regards,", a name). The email signature is added automatically.
7. Never invent statistics, percentages, or performance claims (e.g. "40% faster", "cut costs by X"). Only use proof points that are explicitly provided.
8. Do not include a salutation at the start (e.g. "Hi {lead['first_name']},"). Greeting is added later by the sender.
11. Maximum 3 short paragraphs. No more.
12. First paragraph: one specific observation about their company or role (not generic).
13. Second paragraph: one sentence max on what AnalytixPower does — execution, not strategy.
14. Third paragraph: CTA only.
15. If using the proof point, reference it briefly in one clause, not as a full quote block. \
Example: "...as we did for the Head of Advanced Business Analytics at Nationale Nederlanden."

Forbidden words (never use): synergy, leverage, deep dive, reach out, touch base, game-changer, innovative, seamless, holistic, scalable

Return ONLY valid JSON with no markdown:
{{"subject": "...", "body": "..."}}
"""

    @staticmethod
    def build_prompt_tier_2(lead: Dict, company: Dict, language: str = "English") -> str:
        """Build Claude prompt for Tier 2 (ICP match fallback)."""
        return f"""
Generate a professional outreach email for:

Prospect: {lead['first_name']} {lead['last_name']}, {lead['job_title']} at {company['name']}
Company: {company['name']} ({company['employees']} employees, {company['industry']}, {company['country']})
Language: Write the entire email (subject and body) in {language}.

About AnalytixPower:
We help large companies (250+ employees) build and implement data platforms and AI platforms \
that actually work in production — not just strategy, but hands-on execution and delivery.

Proof point (do NOT quote verbatim — reference in one clause only if relevant): \
A Head of Advanced Business Analytics at Nationale Nederlanden said they could not have \
realized their data vision without AnalytixPower's execution support.

Our sweet spot: CDOs, Heads of Analytics, CTOs who have the ambition to modernize \
their data or AI platform but lack the execution capacity to get it done.

Instructions:
1. Open with observation about their sector/scale (no external news—internal reasoning)
2. Connect their specific situation to what AnalytixPower does: building and implementing \
data platforms and AI platforms. Focus on the execution gap — the difference between having \
a vision and actually delivering it. Never use vague terms like "tooling overhead", \
"pipeline impact", or "measurable ROI". Tone: direct, human—NOT "I wanted to reach out". (1 sentence maximum)
3. One CTA: 15 minute conversation
4. Max 120 words, subject max 8 words
5. Do not include a sign-off or closing (e.g. "Best,", "Kind regards,", a name). The email signature is added automatically.
6. Never invent statistics, percentages, or performance claims (e.g. "40% faster", "cut costs by X"). Only use proof points that are explicitly provided.
7. Do not include a salutation at the start (e.g. "Hi {lead['first_name']},"). Greeting is added later by the sender.
11. Maximum 3 short paragraphs. No more.
12. First paragraph: one specific observation about their company or role (not generic).
13. Second paragraph: one sentence max on what AnalytixPower does — execution, not strategy.
14. Third paragraph: CTA only.
15. If using the proof point, reference it briefly in one clause, not as a full quote block. \
Example: "...as we did for the Head of Advanced Business Analytics at Nationale Nederlanden."

Forbidden words: synergy, leverage, deep dive, reach out, touch base, game-changer, innovative, seamless, holistic, scalable

Return ONLY valid JSON with no markdown:
{{"subject": "...", "body": "..."}}
"""

    @staticmethod
    def build_prompt_tier_3(lead: Dict, company: Dict, language: str = "English") -> str:
        """Build Claude prompt for Tier 3 (website observation)."""
        description = (company.get("website_summary") or company.get("description") or "")[:300]

        return f"""
Generate a professional outreach email for:

Prospect: {lead['first_name']} {lead['last_name']}, {lead['job_title']} at {company['name']}
Company Website Summary: {description}
Language: Write the entire email (subject and body) in {language}.

About AnalytixPower:
We help large companies (250+ employees) build and implement data platforms and AI platforms \
that actually work in production — not just strategy, but hands-on execution and delivery.

Proof point (do NOT quote verbatim — reference in one clause only if relevant): \
A Head of Advanced Business Analytics at Nationale Nederlanden said they could not have \
realized their data vision without AnalytixPower's execution support.

Our sweet spot: CDOs, Heads of Analytics, CTOs who have the ambition to modernize \
their data or AI platform but lack the execution capacity to get it done.

Instructions:
1. Open with something specific from their website/industry (be concrete)
2. Connect their specific situation to what AnalytixPower does: building and implementing \
data platforms and AI platforms. Focus on the execution gap — the difference between having \
a vision and actually delivering it. Never use vague terms like "tooling overhead", \
"pipeline impact", or "measurable ROI". Tone: direct, curious, no assumptions. (1 sentence maximum)
3. One CTA: 15 minute conversation
4. Max 120 words, subject max 8 words
5. Do not include a sign-off or closing (e.g. "Best,", "Kind regards,", a name). The email signature is added automatically.
6. Never invent statistics, percentages, or performance claims (e.g. "40% faster", "cut costs by X"). Only use proof points that are explicitly provided.
7. Do not include a salutation at the start (e.g. "Hi {lead['first_name']},"). Greeting is added later by the sender.
11. Maximum 3 short paragraphs. No more.
12. First paragraph: one specific observation about their company or role (not generic).
13. Second paragraph: one sentence max on what AnalytixPower does — execution, not strategy.
14. Third paragraph: CTA only.
15. If using the proof point, reference it briefly in one clause, not as a full quote block. \
Example: "...as we did for the Head of Advanced Business Analytics at Nationale Nederlanden."

Forbidden words: synergy, leverage, deep dive, reach out, touch base, game-changer, innovative, seamless, holistic, scalable

Return ONLY valid JSON with no markdown:
{{"subject": "...", "body": "..."}}
"""
