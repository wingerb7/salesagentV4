"""
Pure-logic tests for outreach signal helpers, email template helpers, and
the personalization quality-check gate.

No DB required. PersonalizationAgent() only sets self.db_path in __init__;
quality_check() is a pure string-validation method.

Run:
  python3 tests/outreach/test_signal_helpers.py
  pytest tests/outreach/test_signal_helpers.py
"""

import sys
import os
import unittest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from mailing.generate_outreach import (
    SAFE_GENERIC_SIGNAL_HOOK,
    _build_prompt,
    _company_segment,
    _fallback_email,
    _signal_hook,
    prepare_signal_hook_input,
    validate_email,
)
from app.agents.personalization_agent import PersonalizationAgent


class TestSignalHookHelpers(unittest.TestCase):

    def test_ignores_short_name_substring_false_positive(self):
        hook = _signal_hook(
            signal={
                "type": "acquisition_merge",
                "summary": "I noticed Proxima Fusion: Münchner Start-up plant Fusionskraftwerk in Gundremmingen - spiegel.de.",
            },
            company={"name": "ING"},
        )
        self.assertNotIn("Proxima Fusion", hook)
        self.assertIn("Given your role at ING", hook)

    def test_prepare_signal_hook_input_uses_shared_personalization_contract(self):
        lead = {
            "first_name": "Tor",
            "last_name": "Jansen",
            "job_title": "Head of Data",
            "email": "tor@example.com",
        }
        company = {"name": "ING", "country": "NL", "description": "", "website_summary": ""}

        prepared_hook = prepare_signal_hook_input(
            signal={
                "type": "acquisition_merge",
                "summary": "Proxima Fusion: Münchner Start-up plant Fusionskraftwerk in Gundremmingen - spiegel.de.",
            },
            company=company,
            lead=lead,
        )

        self.assertNotIn("Proxima Fusion", prepared_hook)
        self.assertIn("ING", prepared_hook)
        self.assertEqual(
            _signal_hook(
                signal={"type": "acquisition_merge", "summary": prepared_hook},
                company=company,
                lead=lead,
            ),
            prepared_hook,
        )


class TestSignalValidation(unittest.TestCase):

    def test_accepts_safe_hook_paraphrase(self):
        subject = "Quick idea for ING"
        body = (
            "Given your role at ING, reliable data foundations and execution remain an ongoing priority.\n\n"
            "We help teams build and implement data platforms that actually work in production.\n\n"
            "Open to a focused 15-minute call next week?"
        )
        lead = {"first_name": "Tor"}
        signal = {"type": "acquisition_merge", "summary": SAFE_GENERIC_SIGNAL_HOOK}

        self.assertTrue(
            PersonalizationAgent().quality_check(
                subject=subject, body=body, lead=lead, signal=signal, max_words=120,
            )
        )
        self.assertTrue(validate_email(subject, body, lead, signal))

    def test_rejects_weak_overlap_consistently(self):
        subject = "Quick idea for ING"
        body = (
            "We help teams build data platforms that work in production.\n\n"
            "Open to a focused 15-minute call next week?"
        )
        lead = {"first_name": "Tor"}
        signal = {"type": "acquisition_merge", "summary": "ING acquired a specialist analytics platform team."}

        self.assertFalse(
            PersonalizationAgent().quality_check(
                subject=subject, body=body, lead=lead, signal=signal, max_words=120,
            )
        )
        self.assertFalse(validate_email(subject, body, lead, signal))


class TestEmailTemplateHelpers(unittest.TestCase):

    _lead = {
        "first_name": "Alex",
        "last_name": "Meyer",
        "job_title": "Chief Data Officer",
        "email": "alex.meyer@example.com",
    }
    _signal = {"type": "icp_match", "summary": ""}

    def test_segment_aware_prompt_uses_distinct_problem_frames(self):
        mid_prompt = _build_prompt(
            lead=self._lead,
            signal=self._signal,
            company={"name": "MidCo", "industry": "Financial Services", "country": "DE", "employees": 700, "icp_segment": "mid_market"},
            tier=2,
        )
        enterprise_prompt = _build_prompt(
            lead=self._lead,
            signal=self._signal,
            company={"name": "EnterpriseCo", "industry": "Financial Services", "country": "DE", "employees": 8000, "icp_segment": "multinational"},
            tier=2,
        )

        self.assertIn("ICP segment: mid_market", mid_prompt)
        self.assertIn("spreadsheet-heavy work", mid_prompt)
        self.assertIn("pragmatic first step", mid_prompt)
        self.assertIn("ICP segment: multinational", enterprise_prompt)
        self.assertIn("governance across domains, business units, or countries", enterprise_prompt)
        self.assertIn("platform operating model", enterprise_prompt)
        self.assertNotEqual(mid_prompt, enterprise_prompt)

    def test_fallback_email_differs_by_segment(self):
        mid_subject, mid_body = _fallback_email(
            self._lead,
            self._signal,
            {"name": "MidCo", "industry": "Financial Services", "country": "DE", "employees": 700, "icp_segment": "mid_market"},
        )
        ent_subject, ent_body = _fallback_email(
            self._lead,
            self._signal,
            {"name": "EnterpriseCo", "industry": "Financial Services", "country": "DE", "employees": 8000, "icp_segment": "multinational"},
        )

        self.assertEqual(mid_subject, "Data foundations at MidCo")
        self.assertEqual(ent_subject, "Data governance at EnterpriseCo")
        self.assertIn("fragmented reporting and manual work", mid_body)
        self.assertIn("pragmatic first step", mid_body)
        self.assertIn("governance, ownership, and platform operating models", ent_body)
        self.assertIn("across domains without central bottlenecks", ent_body)

    def test_outreach_prefers_icp_segment_column_over_legacy_notes(self):
        company = {
            "name": "Priority Test Co",
            "employees": 5000,
            "icp_segment": "mid_market",
            "notes": "icp_segment=multinational; lookalike_score=99",
        }
        self.assertEqual(_company_segment(company), "mid_market")


if __name__ == "__main__":
    unittest.main(verbosity=2)
