"""
Pure-logic tests for shared ICP taxonomy policy and downstream consumers.

Run:
  pytest tests/domain/test_icp_policy.py
"""

from __future__ import annotations

import os
import sys
import unittest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from app.domain.companies import signal_gate
from app.domain.icp import policy as icp_policy
from app.domain.leads import priority_scoring


class TestSharedIcpPolicy(unittest.TestCase):
    def test_expands_configured_industries_once(self):
        self.assertEqual(
            icp_policy.build_icp_industry_keywords(
                ["manufacturing", "retail/e-commerce", "custom_industry", "custom_industry"]
            ),
            ["manufacturing", "retail", "e-commerce", "ecommerce", "custom industry"],
        )

    def test_old_owners_delegate_to_shared_builder(self):
        industries = ["healthcare", "financial_services", "custom_industry"]

        self.assertEqual(
            signal_gate.build_target_industry_keywords(industries),
            icp_policy.build_icp_industry_keywords(industries),
        )
        self.assertEqual(
            priority_scoring.build_icp_industry_keywords(industries),
            icp_policy.build_icp_industry_keywords(industries),
        )

    def test_shared_matcher_is_used_for_admission_and_scoring_fallbacks(self):
        keywords = icp_policy.build_icp_industry_keywords(["financial_services"])

        self.assertTrue(icp_policy.industry_matches_icp_keywords("Financial Services", keywords))
        self.assertTrue(
            signal_gate.legacy_company_admission_fallback(
                {
                    "country": "NL",
                    "industry": "Financial Services",
                    "employee_count": 500,
                    "name": "Acme",
                },
                icp_config={
                    "target_countries": ["NL"],
                    "target_industries": keywords,
                    "min_employees": 250,
                    "exclude_keywords": ["government"],
                },
            )[0]
        )
        self.assertEqual(
            priority_scoring.calculate_rank_support_icp_fallback(
                {
                    "employee_count": 500,
                    "industry": "Financial Services",
                    "country": "NL",
                },
                icp_countries={"NL"},
                icp_industry_keywords=keywords,
            ),
            60,
        )

    def test_shared_matcher_handles_remapped_raw_industries(self):
        keywords = icp_policy.build_icp_industry_keywords(
            ["financial_services", "technology", "software", "retail/e-commerce"]
        )

        self.assertTrue(
            icp_policy.industry_matches_icp_keywords(
                "Financial Transactions Processing, Reserve, and Clearinghouse Activities",
                keywords,
            )
        )
        self.assertTrue(
            icp_policy.industry_matches_icp_keywords(
                "Custom Computer Programming Services",
                keywords,
            )
        )
        self.assertTrue(
            icp_policy.industry_matches_icp_keywords(
                "Department Stores",
                keywords,
            )
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
