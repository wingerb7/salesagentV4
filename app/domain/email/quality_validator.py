from __future__ import annotations

import re
from typing import Dict


class EmailQualityValidator:
    """Validate generated outreach drafts against local guardrails."""

    def __init__(
        self,
        *,
        forbidden_words: list[str],
        max_subject_words: int,
        numeric_claim_patterns: tuple[str, ...],
        has_signal_mention_fn,
    ):
        self.forbidden_words = list(forbidden_words)
        self.max_subject_words = max_subject_words
        self.numeric_claim_patterns = tuple(numeric_claim_patterns)
        self.has_signal_mention_fn = has_signal_mention_fn

    def quality_check(
        self,
        subject: str,
        body: str,
        lead: Dict,
        signal: Dict,
        max_words: int,
        return_checks: bool = False,
    ) -> bool | tuple[bool, list[tuple[str, bool]]]:
        """Run quality checks on generated email."""
        checks = []

        word_count = len(body.split())
        within_limit = word_count <= max_words
        checks.append((f"Word count ({word_count}/{max_words})", within_limit))

        subject_words = len(subject.split())
        subject_ok = subject_words <= self.max_subject_words
        checks.append((f"Subject words ({subject_words}/{self.max_subject_words})", subject_ok))

        text_lower = (subject + " " + body).lower()
        no_forbidden = True
        for forbidden in self.forbidden_words:
            if forbidden.lower() in text_lower:
                no_forbidden = False
                break
        checks.append(("No forbidden words", no_forbidden))

        no_made_up_stats = not self.contains_unverified_numeric_claim(
            text_lower,
            numeric_claim_patterns=self.numeric_claim_patterns,
        )
        checks.append(("No invented stats/claims", no_made_up_stats))

        signal_type = (signal.get("type") or "").lower()
        is_tier1 = signal_type not in ("icp_match", "website_observation", "no_signal_fallback")
        if is_tier1:
            signal_relevant = self.has_signal_mention(
                signal_type=signal_type,
                signal_summary=(signal.get("summary") or ""),
                body_text=(body or ""),
            )
        else:
            signal_relevant = True
        checks.append(("Signal mentioned", signal_relevant))

        all_passed = all(check[1] for check in checks)

        if not all_passed:
            print(f"  ⚠️  Quality checks for {lead['first_name']}:")
            for check_name, passed in checks:
                status = "✓" if passed else "✗"
                print(f"     {status} {check_name}")

        if return_checks:
            return all_passed, checks
        return all_passed

    def has_signal_mention(self, signal_type: str, signal_summary: str, body_text: str) -> bool:
        return self.has_signal_mention_fn(signal_type, signal_summary, body_text)

    @classmethod
    def contains_unverified_numeric_claim(
        cls,
        text: str,
        *,
        numeric_claim_patterns: tuple[str, ...],
    ) -> bool:
        """
        Detect likely fabricated numeric performance claims.
        Allows neutral scheduling numbers (e.g. 15-minute call) but blocks claims.
        """
        lowered = (text or "").lower()

        if not re.search(r"\d", lowered):
            return False

        cleaned = re.sub(r"\b15[-\s]?minute\b", "", lowered)

        for pattern in numeric_claim_patterns:
            if re.search(pattern, cleaned, flags=re.IGNORECASE):
                return True
        return False
