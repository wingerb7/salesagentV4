"""
Pure-logic tests for qualification ICP score calculation.

QualificationAgent.__init__ only stores self.db_path — no DB calls.
calculate_icp_score() is pure.

Run:
  python3 tests/qualification/test_icp_scoring.py
  pytest tests/qualification/test_icp_scoring.py
"""

import sys
import os
import unittest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from app.workflows.lead_qualification.qualification import QualificationAgent


class TestICPScoring(unittest.TestCase):

    def setUp(self):
        self.agent = QualificationAgent()

    def test_prefers_stored_icp_score_before_fallback(self):
        self.assertEqual(
            self.agent.calculate_icp_score({
                "employee_count": 900,
                "industry": "Unknown",
                "country": "US",
                "icp_score": 42,
            }),
            42,
        )

    def test_uses_ranking_fallback_when_upstream_icp_score_missing(self):
        self.assertEqual(
            self.agent.calculate_icp_score({
                "employee_count": 900,
                "industry": "Manufacturing",
                "country": "NL",
                "icp_score": None,
            }),
            60,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
