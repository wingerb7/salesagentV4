"""
Focused regression tests for the local prospecting_v2 modules.

These tests cover the modules that were ported out of app.pipeline so we can
catch accidental regressions in the migration layer itself.
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from app.pipeline_v2.common.models import Candidate
from app.pipeline_v2.prospecting import (
    company_search_filters,
    normalization,
    prefilters,
    rules,
    search_profiles,
    seed_profile,
    segment_mix,
)


class TestNormalization(unittest.TestCase):
    def test_candidate_from_raw_and_enrich_merge(self):
        raw_search = {
            "companyId": "lusha-001",
            "companyName": "Acme Bank NL",
            "fqdn": "https://acmebank.nl",
            "companyMainIndustry": "Financial Services",
            "companyCountryIso": "NL",
            "companyEmployeesCount": "1200",
            "companyDescription": "Enterprise banking platform",
        }
        raw_enrich = {
            "name": "Acme Bank Nederland",
            "website": "https://www.acmebank.nl",
            "employeesCount": "1250",
            "countryIso": "NL",
        }

        candidate = normalization.candidate_from_raw(raw_search)
        self.assertIsNotNone(candidate)
        assert candidate is not None
        self.assertEqual(candidate.company_id, "lusha-001")
        self.assertEqual(candidate.company_name, "Acme Bank NL")
        self.assertEqual(candidate.company_domain, "acmebank.nl")

        normalization.update_candidate_from_enrich(candidate, raw_search, raw_enrich)
        self.assertEqual(candidate.company_name, "Acme Bank Nederland")
        self.assertEqual(candidate.employee_count, 1250)
        self.assertEqual(candidate.website, "https://www.acmebank.nl")

    def test_company_candidate_dedupe_key_prefers_id_then_domain(self):
        self.assertEqual(
            normalization.company_candidate_dedupe_key({"companyId": "abc", "companyName": "Name"}),
            "id:abc",
        )
        self.assertEqual(
            normalization.company_candidate_dedupe_key({"companyName": "Name", "domain": "example.nl"}),
            "domain:example.nl",
        )


class TestPrefiltersAndRules(unittest.TestCase):
    def test_service_firm_exclusion_triggers_hard_reject(self):
        candidate = {
            "company_name": "Consulting Co",
            "description": "We provide consulting and advisory services to clients",
        }
        rejected, matches, override = prefilters.service_firm_exclusion(candidate)
        self.assertTrue(rejected)
        self.assertTrue(matches)
        self.assertFalse(override)

    def test_theme_and_lookalike_reason_are_local(self):
        candidate = {
            "companyName": "Acme Bank NL",
            "companyDescription": "Enterprise banking operations data governance platform",
            "companyMainIndustry": "Financial Services",
            "employee_count": 1200,
            "icp_segment": "mid_market",
        }
        profile = {
            "theme": "data governance for financial services",
            "search_text_ideas": ("banking governance data platform",),
        }
        score, keywords, filtered = prefilters.evaluate_theme_match(candidate, profile)
        self.assertGreater(score, 0.0)
        self.assertFalse(filtered)
        self.assertTrue(keywords)

        seed_profile_dict = {
            "seed_count": 2,
            "employee_preferred_min": 500,
            "employee_preferred_max": 2000,
            "employee_median": 1000,
            "keywords": ["banking", "governance", "platform", "data"],
        }
        candidate["strong_icp_override_matches"] = rules.strong_icp_override_matches(candidate)
        lookalike_score, matches, component_scores = rules.score_lookalike(candidate, seed_profile_dict)
        candidate["matched_seed_keywords"] = matches
        candidate["lookalike_component_scores"] = component_scores
        reason = rules.build_lookalike_reason(candidate)

        self.assertGreater(lookalike_score, 0)
        self.assertIn("Seed similarity accepted", reason)
        self.assertIn("components:", reason)


class TestSearchAndSeedProfiles(unittest.TestCase):
    def test_search_profiles_and_seed_profile_load_locally(self):
        profiles = search_profiles.load_search_profiles({})
        self.assertEqual(len(profiles), 8)
        self.assertEqual(profiles[0]["name"], "nl_finserv_enterprise")
        profile_names = {profile["name"] for profile in profiles}
        self.assertIn("dach_industrial_midmarket", profile_names)
        self.assertIn("nordics_enterprise_governance", profile_names)

        nl_finserv = next(profile for profile in profiles if profile["name"] == "nl_finserv_enterprise")
        nl_consumer = next(profile for profile in profiles if profile["name"] == "nl_consumer_midmarket")
        nl_industrial = next(profile for profile in profiles if profile["name"] == "nl_industrial_midmarket")
        nl_energy = next(profile for profile in profiles if profile["name"] == "nl_energy_enterprise")
        nl_logistics = next(profile for profile in profiles if profile["name"] == "nl_logistics_midmarket")
        nl_healthcare = next(profile for profile in profiles if profile["name"] == "nl_healthcare_midmarket")
        self.assertEqual(company_search_filters.profile_search_mode(nl_finserv), "filter_only_structured")
        self.assertEqual(company_search_filters.profile_search_mode(nl_consumer), "filter_only_structured")
        self.assertEqual(company_search_filters.profile_search_mode(nl_industrial), "filter_only_structured")
        self.assertEqual(company_search_filters.profile_search_mode(nl_logistics), "filter_only_structured")
        self.assertEqual(
            nl_finserv["search_filters"]["company_size_ranges"],
            (
                {"min": 201, "max": 500},
                {"min": 501, "max": 1000},
                {"min": 1001, "max": 5000},
            ),
        )
        self.assertEqual(nl_finserv["search_filters"]["industries"], ("Finance",))
        self.assertEqual(nl_consumer["search_filters"]["industries"], ("Retail & Wholesale Trade",))
        self.assertEqual(nl_industrial["search_filters"]["industries"], ("Manufacturing",))
        self.assertEqual(nl_logistics["search_filters"]["industries"], ("Transportation & Logistics",))
        self.assertEqual(nl_energy["search_filters"]["industries"], ("Utilities",))
        self.assertEqual(nl_healthcare["search_filters"]["industries"], ("Healthcare",))
        self.assertIn("search_filters", nl_finserv)
        self.assertIn("company_size_ranges", nl_finserv["search_filters"])
        self.assertIn("search_filters", nl_consumer)
        self.assertIn("search_filters", nl_industrial)
        self.assertIn("industries", nl_logistics["search_filters"])
        self.assertNotIn("search_text_ideas", nl_finserv)
        self.assertNotIn("search_text_ideas", nl_consumer)
        self.assertNotIn("search_text_ideas", nl_industrial)
        self.assertNotIn("search_text_ideas", nl_logistics)
        self.assertNotIn("search_text_ideas", next(profile for profile in profiles if profile["name"] == "nl_energy_enterprise"))
        self.assertNotIn("search_text_ideas", next(profile for profile in profiles if profile["name"] == "nl_healthcare_midmarket"))
        self.assertNotIn("revenue_ranges", nl_finserv["search_filters"])
        self.assertNotIn("revenue_ranges", nl_consumer["search_filters"])
        self.assertNotIn("revenue_ranges", nl_industrial["search_filters"])
        self.assertNotIn("revenue_ranges", nl_logistics["search_filters"])
        self.assertNotIn("revenue_ranges", next(profile for profile in profiles if profile["name"] == "nl_energy_enterprise")["search_filters"])
        self.assertNotIn("revenue_ranges", next(profile for profile in profiles if profile["name"] == "nl_healthcare_midmarket")["search_filters"])
        self.assertNotIn("query_variants", nl_finserv)
        self.assertNotIn("query_variants", nl_consumer)
        self.assertNotIn("query_variants", nl_industrial)
        self.assertNotIn("query_variants", nl_logistics)
        self.assertNotIn("naics_codes", nl_logistics["search_filters"])
        self.assertNotIn("sic_codes", nl_logistics["search_filters"])

        seeds = [
            {
                "name": "ING",
                "domain": "ing.nl",
                "description": "Dutch banking enterprise with data governance",
                "industry": "Financial Services",
                "country": "NL",
                "employee_count": 1500,
            },
            {
                "name": "Rabobank",
                "domain": "rabobank.nl",
                "description": "Dutch multinational banking enterprise",
                "industry": "Financial Services",
                "country": "NL",
                "employee_count": 2000,
            },
            {
                "name": "ABN AMRO",
                "domain": "abnamro.nl",
                "description": "Dutch banking enterprise with data governance",
                "industry": "Financial Services",
                "country": "NL",
                "employee_count": 3000,
            },
        ]
        profile = seed_profile.build_seed_profile(seeds)
        self.assertEqual(profile["seed_count"], 3)
        self.assertGreaterEqual(profile["employee_median"], 1500)
        self.assertTrue(profile["keywords"])


class TestSegmentMix(unittest.TestCase):
    def test_prioritize_candidates_by_segment_mix_balances_segments(self):
        candidates = [
            {"company_domain": "a.nl", "icp_segment": "mid_market", "lookalike_score": 90},
            {"company_domain": "b.nl", "icp_segment": "multinational", "lookalike_score": 80},
            {"company_domain": "c.nl", "icp_segment": "mid_market", "lookalike_score": 70},
        ]
        selected = segment_mix.prioritize_candidates_by_segment_mix(
            candidates,
            slot_limit=2,
            accepted_by_segment={},
        )
        self.assertEqual(len(selected), 2)
        self.assertEqual({item["icp_segment"] for item in selected}, {"mid_market", "multinational"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
