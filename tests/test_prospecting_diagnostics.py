import json
import os
import tempfile
import unittest
from unittest import mock

from app.pipeline_v2.common.models import Candidate
from app.pipeline_v2.common.decisions import REJECT_SERVICE_FIRM
from app.pipeline_v2.prospecting import diagnostics


class TestProspectingDiagnostics(unittest.TestCase):
    def test_build_row_normalizes_hard_icp_reason(self):
        candidate = Candidate(
            company_id="lusha-001",
            company_name="Acme Travels",
            company_domain="acme.example",
            country="US",
            industry="Travel",
            employee_count=18,
            decision="rejected",
            reject_reason="country=US",
        )
        record = {
            "candidate": candidate,
            "run_id": "run-001",
            "profile_name": "profile-a",
            "query_variant": "variant-a",
            "query_text": "travel operations",
            "page": 2,
            "request_id": "req-123",
            "enrich_source": "current_run",
            "priority_score": 42.0,
        }

        row = diagnostics.build_prospecting_debug_row(record)

        self.assertEqual(row["primary_reason"], "country_not_allowed")
        self.assertEqual(row["stage_outcome"], "prefiltered_out")
        self.assertIn("country_not_allowed", json.loads(row["all_reasons"]))
        self.assertEqual(row["priority_score"], 42.0)

    def test_build_row_exposes_soft_signal_and_domain_remap_fields(self):
        candidate = Candidate(
            company_id="lusha-003",
            company_name="Kruidvat",
            company_domain="kruidvat.com",
            raw_company_domain="careerskruidvat.com",
            canonical_company_domain="kruidvat.com",
            domain_resolution_reason="bad_subdomain_domain",
            suspicious_domain=True,
            industry="software",
            industry_raw="Software Publishers",
            normalized_industry_bucket="software",
            weak_description_signal=True,
            adaptive_enrich_triggered=True,
            decision="accepted",
        )
        record = {
            "candidate": candidate,
            "run_id": "run-soft",
            "profile_name": "profile-soft",
            "query_variant": "variant-soft",
            "query_text": "banking operations",
            "page": 0,
            "request_id": "req-soft",
            "enrich_source": "adaptive_current_run",
            "priority_score": 12.0,
            "weak_description_signal": True,
            "adaptive_enrich_triggered": True,
        }

        row = diagnostics.build_prospecting_debug_row(record)

        self.assertEqual(row["raw_company_domain"], "careerskruidvat.com")
        self.assertEqual(row["canonical_company_domain"], "kruidvat.com")
        self.assertEqual(row["raw_industry"], "Software Publishers")
        self.assertEqual(row["normalized_industry"], "software")
        self.assertEqual(json.loads(row["soft_reasons"]), ["weak_description_match"])
        self.assertTrue(row["weak_description_signal"])
        self.assertTrue(row["adaptive_enrich_triggered"])
        self.assertTrue(row["suspicious_domain"])

    def test_build_row_normalizes_exclude_keyword_reason(self):
        candidate = Candidate(
            company_id="lusha-005",
            company_name="Gov Example",
            company_domain="gov-example.nl",
            decision="rejected",
            reject_reason="exclude_keyword=government",
        )
        row = diagnostics.build_prospecting_debug_row({
            "candidate": candidate,
            "run_id": "run-exclude",
            "profile_name": "profile-exclude",
            "query_variant": "variant-exclude",
            "query_text": "public sector",
            "page": 1,
            "request_id": "req-exclude",
            "enrich_source": "current_run",
            "priority_score": 1.0,
        })

        self.assertEqual(row["primary_reason"], "exclude_keyword_government")
        self.assertEqual(row["stage_outcome"], "prefiltered_out")

    def test_build_row_preserves_soft_exclude_keyword_signals(self):
        candidate = Candidate(
            company_id="lusha-006",
            company_name="Public Sector Example",
            company_domain="public-sector.example",
            decision="accepted",
        )
        candidate.exclude_keyword_soft_matches = ["exclude_keyword_public_sector"]
        row = diagnostics.build_prospecting_debug_row({
            "candidate": candidate,
            "run_id": "run-soft-exclude",
            "profile_name": "profile-soft-exclude",
            "query_variant": "variant-soft-exclude",
            "query_text": "public sector",
            "page": 1,
            "request_id": "req-soft-exclude",
            "enrich_source": "current_run",
            "priority_score": 1.0,
        })

        self.assertEqual(json.loads(row["soft_reasons"]), ["exclude_keyword_public_sector"])

    def test_build_row_uses_accept_reason_for_accepted_candidates(self):
        candidate = Candidate(
            company_id="lusha-007",
            company_name="Accepted Example",
            company_domain="accepted.example",
            decision="accepted",
        )
        row = diagnostics.build_prospecting_debug_row({
            "candidate": candidate,
            "run_id": "run-accept",
            "profile_name": "profile-accept",
            "query_variant": "variant-accept",
            "query_text": "banking operations",
            "page": 0,
            "request_id": "req-accept",
            "enrich_source": "current_run",
            "priority_score": 7.0,
            "accept_reason": "current_run_accepted",
        })

        self.assertEqual(row["primary_reason"], "current_run_accepted")
        self.assertEqual(row["stage_outcome"], "accepted")
        self.assertIn("current_run_accepted", json.loads(row["all_reasons"]))

    def test_build_row_uses_stage_specific_fallback_for_missing_reasons(self):
        rejected_candidate = Candidate(
            company_id="lusha-008",
            company_name="Rejected Example",
            company_domain="rejected.example",
            decision="rejected",
            reject_reason="",
        )
        deferred_candidate = Candidate(
            company_id="lusha-009",
            company_name="Deferred Example",
            company_domain="deferred.example",
            decision="deferred",
            reject_reason="",
        )

        rejected_row = diagnostics.build_prospecting_debug_row({
            "candidate": rejected_candidate,
            "run_id": "run-rejected",
            "profile_name": "profile-rejected",
            "query_variant": "variant-rejected",
            "query_text": "banking",
            "page": 0,
            "request_id": "req-rejected",
            "enrich_source": "current_run",
            "priority_score": 1.0,
        })
        deferred_row = diagnostics.build_prospecting_debug_row({
            "candidate": deferred_candidate,
            "run_id": "run-deferred",
            "profile_name": "profile-deferred",
            "query_variant": "variant-deferred",
            "query_text": "banking",
            "page": 0,
            "request_id": "req-deferred",
            "enrich_source": "current_run",
            "priority_score": 1.0,
        })

        self.assertEqual(rejected_row["primary_reason"], "unknown_reject_reason")
        self.assertEqual(deferred_row["primary_reason"], "unknown_defer_reason")

    def test_service_firm_reasons_stay_separate_from_weak_description(self):
        candidate = Candidate(
            company_id="lusha-004",
            company_name="Consulting Co",
            company_domain="consulting.example",
            decision="rejected",
            reject_reason=REJECT_SERVICE_FIRM,
        )
        record = {
            "candidate": candidate,
            "run_id": "run-service",
            "profile_name": "profile-service",
            "query_variant": "variant-service",
            "query_text": "consulting",
            "page": 1,
            "request_id": "req-service",
            "enrich_source": "current_run",
            "priority_score": 1.0,
        }

        row = diagnostics.build_prospecting_debug_row(record)

        self.assertEqual(row["primary_reason"], "exclude_service_firm")
        self.assertNotIn("weak_description_match", json.loads(row["all_reasons"]))

    def test_print_reason_summary_surfaces_unknown_stage_fallbacks(self):
        rejected_candidate = Candidate(
            company_id="lusha-010",
            company_name="Rejected Example",
            company_domain="rejected.example",
            decision="rejected",
            reject_reason="",
        )
        deferred_candidate = Candidate(
            company_id="lusha-011",
            company_name="Deferred Example",
            company_domain="deferred.example",
            decision="deferred",
            reject_reason="",
        )
        rows = [
            diagnostics.build_prospecting_debug_row({
                "candidate": rejected_candidate,
                "run_id": "run-rejected",
                "profile_name": "profile-rejected",
                "query_variant": "variant-rejected",
                "query_text": "banking",
                "page": 0,
                "request_id": "req-rejected",
                "enrich_source": "current_run",
                "priority_score": 1.0,
            }),
            diagnostics.build_prospecting_debug_row({
                "candidate": deferred_candidate,
                "run_id": "run-deferred",
                "profile_name": "profile-deferred",
                "query_variant": "variant-deferred",
                "query_text": "banking",
                "page": 0,
                "request_id": "req-deferred",
                "enrich_source": "current_run",
                "priority_score": 1.0,
            }),
        ]

        with mock.patch("builtins.print") as print_mock:
            diagnostics.print_prospecting_reason_summary(rows)

        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn("unknown_reject_reason: 1", printed)
        self.assertIn("unknown_defer_reason: 1", printed)

    def test_write_csv_creates_expected_file(self):
        candidate = Candidate(
            company_id="lusha-002",
            company_name="Acme Bank",
            company_domain="acmebank.example",
            decision="accepted",
        )
        record = {
            "candidate": candidate,
            "run_id": "run-002",
            "profile_name": "profile-b",
            "query_variant": "variant-b",
            "query_text": "banking operations",
            "page": 0,
            "request_id": "req-456",
            "enrich_source": "current_run",
            "priority_score": 17.5,
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "debug_prospecting.csv")
            rows = diagnostics.write_prospecting_debug_csv([record], path=path)

            self.assertEqual(len(rows), 1)
            self.assertTrue(os.path.exists(path))
            with open(path, encoding="utf-8") as handle:
                content = handle.read()
            self.assertIn("primary_reason", content)
            self.assertIn("profile-b", content)


if __name__ == "__main__":
    unittest.main(verbosity=2)
