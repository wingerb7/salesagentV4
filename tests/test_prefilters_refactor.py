import unittest

from app.pipeline_v2.prospecting import prefilters


class TestPrefiltersRefactor(unittest.TestCase):
    def test_passes_hard_icp_assigns_segment_and_accepts_valid_candidate(self):
        candidate = {
            "company_name": "Acme Bank",
            "description": "Regional banking platform with strong data governance focus.",
            "country": "NL",
            "industry": "Financial Services",
            "employee_count": 1200,
        }

        result = prefilters.passes_hard_icp(candidate)

        self.assertTrue(result.accepted)
        self.assertEqual(candidate["icp_segment"], "mid_market")
        self.assertEqual(candidate["icp_segment_source"], "employee_count")

    def test_shortlist_candidates_for_enrich_ranks_by_score_then_match_count(self):
        profile = {"max_enrich_candidates": 2}
        candidates = [
            {
                "raw_search": {"companyId": "b", "companyName": "Beta", "fqdn": "beta.nl", "companyDescription": "desc"},
                "theme_match_score": 0.50,
                "theme_match_keywords": ["governance"],
            },
            {
                "raw_search": {"companyId": "a", "companyName": "Alpha", "fqdn": "alpha.nl", "companyDescription": "desc"},
                "theme_match_score": 0.80,
                "theme_match_keywords": ["data"],
            },
            {
                "raw_search": {"companyId": "c", "companyName": "Gamma", "fqdn": "gamma.nl", "companyDescription": "desc"},
                "theme_match_score": 0.80,
                "theme_match_keywords": ["data", "platform"],
            },
        ]

        shortlisted = prefilters.shortlist_candidates_for_enrich(candidates, profile)

        self.assertEqual(len(shortlisted), 2)
        self.assertEqual(shortlisted[0]["raw_search"]["companyId"], "c")
        self.assertEqual(shortlisted[1]["raw_search"]["companyId"], "a")


if __name__ == "__main__":
    unittest.main(verbosity=2)
