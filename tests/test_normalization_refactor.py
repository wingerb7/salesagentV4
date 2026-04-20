from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from app.pipeline_v2.prospecting.company_normalizer import (
    normalize_company_candidate,
    resolve_company_segment,
)
from app.domain.companies.domain_resolution import resolve_company_domain
from app.domain.icp.industry_mapping import normalize_industry_bucket
from app.pipeline_v2.prospecting.field_extractors import parse_employee_count


class TestFieldExtractors(unittest.TestCase):
    def test_parse_employee_count_preserves_existing_formats(self):
        self.assertEqual(parse_employee_count("1,001-5,000"), 1001)
        self.assertEqual(parse_employee_count("2.500+"), 2500)
        self.assertEqual(parse_employee_count(1200), 1200)
        self.assertIsNone(parse_employee_count(""))


class TestCompanyNormalizer(unittest.TestCase):
    def test_normalize_company_candidate_preserves_nested_fallbacks(self):
        raw_search = {
            "company": {
                "name": "Fallback Search Name",
                "domain": "search.example.nl",
                "description": "Search description",
                "employeeCount": "300",
            },
            "companyCountry": "Netherlands",
        }
        raw_enrich = {
            "data": {
                "company": {
                    "id": "nested-123",
                    "name": "Nested Enrich Name",
                    "companyLocations": [{"countryIso2": "DE"}],
                    "companySize": {"employeesInLinkedIn": "1,250"},
                }
            },
            "industryPrimaryGroupDetails": {
                "naics": [{"description": "Financial Services"}],
            },
            "summary": "Nested enrich summary",
        }

        normalized = normalize_company_candidate(raw_search, raw_enrich)

        self.assertEqual(normalized["company_id"], "nested-123")
        self.assertEqual(normalized["company_name"], "Nested Enrich Name")
        self.assertEqual(normalized["company_domain"], "example.nl")
        self.assertEqual(normalized["raw_company_domain"], "search.example.nl")
        self.assertEqual(normalized["country"], "NL")
        self.assertEqual(normalized["industry"], "financial_services")
        self.assertEqual(normalized["industry_raw"], "Financial Services")
        self.assertEqual(normalized["employee_count"], 1250)
        self.assertEqual(normalized["description"], "Nested enrich summary")

    def test_resolve_company_segment_keeps_default_on_unknown_classifier_output(self):
        company = {
            "company_name": "Acme",
            "description": "No strong segment evidence",
        }
        with mock.patch(
            "app.pipeline_v2.prospecting.prefilters.classify_candidate_segment",
            return_value=("unknown", "unknown_missing_data"),
        ):
            self.assertEqual(resolve_company_segment(company, default_segment="mid_market"), "mid_market")


class TestDomainResolution(unittest.TestCase):
    def test_root_domain_fallback_handles_careers_and_jobs_subdomains(self):
        self.assertEqual(resolve_company_domain("jobs.company.com").lookup_domain, "company.com")
        self.assertEqual(resolve_company_domain("careers.company.com").lookup_domain, "company.com")

    def test_concatenated_careers_prefix_uses_company_name_hint(self):
        resolution = resolve_company_domain("careerskruidvat.com", company_name="Kruidvat")
        self.assertEqual(resolution.lookup_domain, "kruidvat.com")
        self.assertTrue(resolution.suspicious_domain)
        self.assertEqual(resolution.reason, "bad_subdomain_domain")

    def test_vendor_domain_is_flagged(self):
        resolution = resolve_company_domain("company.workdayjobs.com", company_name="Company")
        self.assertTrue(resolution.suspicious_vendor_domain)
        self.assertTrue(resolution.suspicious_domain)
        self.assertEqual(resolution.lookup_domain, "workdayjobs.com")


class TestIndustryMapping(unittest.TestCase):
    def test_obvious_broken_examples_map_into_icp_buckets(self):
        cases = {
            "Other Electric Power Generation": "energy",
            "Software Publishers": "software",
            "Custom Computer Programming Services": "technology",
            "Financial Transactions Processing, Reserve, and Clearinghouse Activities": "financial_services",
            "Catalog and mail-order houses": "retail/e-commerce",
            "Department Stores": "retail/e-commerce",
        }
        for raw_industry, expected_bucket in cases.items():
            with self.subTest(raw_industry=raw_industry):
                self.assertEqual(normalize_industry_bucket(raw_industry).bucket, expected_bucket)


if __name__ == "__main__":
    unittest.main(verbosity=2)
