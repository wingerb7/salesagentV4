from __future__ import annotations

import json
from typing import Dict, List


def _default_classification(reasoning: str, confidence: float) -> Dict:
    return {
        "classification": "other",
        "sentiment": "neutral",
        "confidence": confidence,
        "reasoning": reasoning,
    }


class ReplyClassifier:
    """Claude-backed reply classification and extraction helpers."""

    MODEL = "claude-3-5-sonnet-20241022"

    def __init__(self, client):
        self.client = client

    def _invoke_text(self, *, prompt: str, max_tokens: int) -> str:
        response = self.client.messages.create(
            model=self.MODEL,
            max_tokens=max_tokens,
            messages=[{"role": "user", "content": prompt}],
        )
        return response.content[0].text

    @staticmethod
    def _extract_json_object(result_text: str):
        start = result_text.find("{")
        end = result_text.rfind("}") + 1
        if start >= 0 and end > start:
            return json.loads(result_text[start:end])
        raise ValueError("No JSON object found")

    @staticmethod
    def _extract_json_array(result_text: str):
        start = result_text.find("[")
        end = result_text.rfind("]") + 1
        if start >= 0 and end > start:
            return json.loads(result_text[start:end])
        raise ValueError("No JSON array found")

    def classify_reply(self, email_body: str, lead: Dict, email_record: Dict) -> Dict:
        """
        Classify inbound reply via Claude AI.

        Args:
            email_body: Raw reply email text
            lead: Lead data for context
            email_record: Original outbound email

        Returns:
            Classification data (category, sentiment, confidence, reasoning)
        """
        prompt = f"""Classify this email reply into ONE category and analyze sentiment.

Email reply:
{email_body}

Context:
- Prospect: {lead.get('first_name')} {lead.get('last_name')} @ {lead.get('company_name')}
- Original email subject: {email_record.get('subject', 'N/A')}

Categories:
1. interested - Wants to discuss, asks questions, requests call/demo
2. not_now - Interested but wrong timing (revisit later)
3. out_of_office - Auto-reply with return date
4. wrong_person - Not right contact, refers to someone else
5. unsubscribe - Wants off list, opts out
6. referral - Refers another company/person
7. other - Unclear, ambiguous, needs human review

Respond JSON:
{{
  "classification": "<one of above>",
  "sentiment": "positive|neutral|negative",
  "confidence": 0.0-1.0,
  "reasoning": "1-2 sentences why"
}}"""

        try:
            result_text = self._invoke_text(prompt=prompt, max_tokens=300)
            try:
                return self._extract_json_object(result_text)
            except Exception:
                return _default_classification(
                    "Parse error — manual review needed",
                    0.5,
                )
        except Exception as exc:
            print(f"❌ Classification failed: {exc}")
            return _default_classification(f"API error: {str(exc)}", 0.0)

    def analyze_sentiment(self, email_body: str) -> str:
        """
        Analyze sentiment of reply (positive/neutral/negative).

        Args:
            email_body: Reply text

        Returns:
            Sentiment label
        """
        prompt = f"""Analyze sentiment of this email (one word: positive, neutral, or negative):

{email_body}

Respond with ONLY one word: positive, neutral, or negative"""

        try:
            sentiment = self._invoke_text(prompt=prompt, max_tokens=10).strip().lower()
            if sentiment in ["positive", "neutral", "negative"]:
                return sentiment
            return "neutral"
        except Exception as exc:
            print(f"❌ Sentiment analysis failed: {exc}")
            return "neutral"

    def extract_referrals(self, email_body: str) -> List[Dict]:
        """
        Extract referenced person/company if classification = 'referral'.

        Args:
            email_body: Reply text

        Returns:
            List of referrals (name, email, company if available)
        """
        prompt = f"""Extract any person/company referrals from this email. 
Return JSON array with each referral.

Email:
{email_body}

Return JSON (empty array if no referrals):
[{{"name": "...", "email": "...", "company": "...", "title": "..."}}]

Only extract actual referrals (names + emails or companies mentioned).
Respond with ONLY the JSON array."""

        try:
            result_text = self._invoke_text(prompt=prompt, max_tokens=500).strip()
            return self._extract_json_array(result_text)
        except Exception as exc:
            print(f"❌ Referral extraction failed: {exc}")
            return []
