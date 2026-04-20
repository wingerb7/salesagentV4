"""
Pure-logic tests for the Lusha debug capture module (file I/O, no DB).

Tests verify one-shot sampling behaviour: only the first call writes a file;
subsequent calls are no-ops.

Run:
  python3 tests/prospecting/test_lusha_debug_capture.py
  pytest tests/prospecting/test_lusha_debug_capture.py
"""

import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import app.debug.lusha_capture as lusha_debug_capture_module
import app.pipeline_v2.prospecting.client as prospecting_client_module

_MISSING = "/nonexistent/missing.csv"


class TestLushaDebugCaptureSearch(unittest.TestCase):

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.output_dir = os.path.join(self.tmpdir.name, "lusha_debug")
        lusha_debug_capture_module.reset_debug_capture_state(output_dir=self.output_dir)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_writes_one_success_and_one_failure_sample(self):
        success_payload = {"pages": {"page": 0, "size": 10}}
        success_response = {
            "requestId": "req-123",
            "data": [{"name": "Alice Example", "company": {"employeeCount": "700"}}],
            "billing": {"creditsCharged": 0},
        }

        wrote_success = lusha_debug_capture_module.capture_search_success_sample(
            payload=success_payload, page=0, response_json=success_response,
            source="prospecting.search_contacts",
        )
        wrote_success_again = lusha_debug_capture_module.capture_search_success_sample(
            payload=success_payload, page=1, response_json=success_response,
            source="prospecting.search_contacts",
        )

        success_path = os.path.join(self.output_dir, "lusha_search_success_sample.json")
        self.assertTrue(wrote_success)
        self.assertFalse(wrote_success_again)
        self.assertTrue(os.path.exists(success_path))
        with open(success_path, encoding="utf-8") as f:
            content = f.read()
        self.assertIn('"source": "prospecting.search_contacts"', content)
        self.assertIn('"page": 0', content)
        self.assertIn('"requestId": "req-123"', content)

        failure_payload = {
            "pages": {"page": 0, "size": 10},
            "filters": {"companies": {"include": {"domains": ["ing.com"]}}},
        }
        wrote_failure = lusha_debug_capture_module.capture_search_failure_context(
            payload=failure_payload, page=0, http_status=500,
            response_text="Internal Server Error",
            source="contact_discovery.lusha_search",
            response_json={"error": "Internal Server Error"},
        )
        wrote_failure_again = lusha_debug_capture_module.capture_search_failure_context(
            payload=failure_payload, page=0, http_status=502,
            response_text="Bad Gateway",
            source="contact_discovery.lusha_search",
        )

        failure_path = os.path.join(self.output_dir, "lusha_search_failure_context.json")
        self.assertTrue(wrote_failure)
        self.assertFalse(wrote_failure_again)
        self.assertTrue(os.path.exists(failure_path))
        with open(failure_path, encoding="utf-8") as f:
            content = f.read()
        self.assertIn('"http_status": 500', content)
        self.assertIn('"source": "contact_discovery.lusha_search"', content)


class TestLushaDebugCaptureCompanySearch(unittest.TestCase):

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.output_dir = os.path.join(self.tmpdir.name, "lusha_company_debug")
        lusha_debug_capture_module.reset_debug_capture_state(output_dir=self.output_dir)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_summarizes_companies_container_and_writes_empty_sample(self):
        response_json = {
            "requestId": "company-req-123",
            "currentPage": 0,
            "pageLength": 10,
            "totalResults": 0,
            "companies": [],
        }
        shape = lusha_debug_capture_module.summarize_response_shape(response_json)
        self.assertEqual(shape["result_container"], "companies")
        self.assertEqual(shape["result_count"], 0)

        wrote_empty = lusha_debug_capture_module.capture_company_search_empty_sample(
            endpoint="https://api.lusha.com/prospecting/company/search",
            payload={"pages": {"page": 0, "size": 10}},
            page=0,
            response_json=response_json,
            source="prospecting.search_companies",
        )
        wrote_empty_again = lusha_debug_capture_module.capture_company_search_empty_sample(
            endpoint="https://api.lusha.com/prospecting/company/search",
            payload={"pages": {"page": 1, "size": 10}},
            page=1,
            response_json=response_json,
            source="prospecting.search_companies",
        )

        empty_path = os.path.join(self.output_dir, "lusha_company_search_empty_sample.json")
        self.assertTrue(wrote_empty)
        self.assertFalse(wrote_empty_again)
        self.assertTrue(os.path.exists(empty_path))
        with open(empty_path, encoding="utf-8") as f:
            content = f.read()
        self.assertIn('"endpoint": "https://api.lusha.com/prospecting/company/search"', content)
        self.assertIn('"result_container": "companies"', content)

    def test_writes_one_company_enrich_success_sample(self):
        response_json = {
            "companies": [{"companyId": "123", "name": "ING", "employeesInLinkedIn": "22000"}],
            "billing": {"creditsCharged": 1},
        }

        wrote_success = lusha_debug_capture_module.capture_company_enrich_success_sample(
            endpoint="https://api.lusha.com/prospecting/company/enrich",
            payload={"requestId": "req-123", "companiesIds": ["123"]},
            response_json=response_json,
            source="prospecting.search_companies.enrich",
        )
        wrote_success_again = lusha_debug_capture_module.capture_company_enrich_success_sample(
            endpoint="https://api.lusha.com/prospecting/company/enrich",
            payload={"requestId": "req-124", "companiesIds": ["124"]},
            response_json=response_json,
            source="prospecting.search_companies.enrich",
        )

        enrich_path = os.path.join(self.output_dir, "lusha_company_enrich_success_sample.json")
        self.assertTrue(wrote_success)
        self.assertFalse(wrote_success_again)
        self.assertTrue(os.path.exists(enrich_path))
        with open(enrich_path, encoding="utf-8") as f:
            content = f.read()
        self.assertIn('"endpoint": "https://api.lusha.com/prospecting/company/enrich"', content)
        self.assertIn('"result_container": "companies"', content)
        self.assertIn('"employeesInLinkedIn": "22000"', content)


class TestEnrichCompanyCandidatesCapture(unittest.TestCase):

    def test_captures_one_success_sample(self):
        client = prospecting_client_module.LushaCompanyClient("test-key")
        response = mock.Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "companies": [{"companyId": "123", "employeesInLinkedIn": "22000"}],
            "billing": {"creditsCharged": 0},
        }

        with mock.patch.object(prospecting_client_module.requests, "post", return_value=response), \
             mock.patch("app.debug.lusha_capture.capture_company_enrich_success_sample") as mocked_capture:
            result = client.enrich_companies(
                "req-123",
                ["123"],
                capture_success_fn=mocked_capture,
            )

        self.assertEqual(result.enriched["123"]["companyId"], "123")
        mocked_capture.assert_called_once()
        self.assertEqual(
            mocked_capture.call_args.kwargs["endpoint"],
            prospecting_client_module.LUSHA_COMPANY_ENRICH_URL,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
