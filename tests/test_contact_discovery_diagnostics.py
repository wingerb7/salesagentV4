import json
import os
import tempfile
import unittest

from app.workflows.contact_discovery import diagnostics


class TestContactDiscoveryDiagnostics(unittest.TestCase):
    def test_build_row_normalizes_skip_reasons(self):
        record = {
            "run_id": "run-001",
            "company_id": 123,
            "company_name": "Acme Bank",
            "domain": "acmebank.example",
            "raw_domain": "careers.acmebank.example",
            "canonical_domain": "acmebank.example",
            "domain_resolution_reason": "bad_subdomain_domain",
            "suspicious_domain": True,
            "country": "NL",
            "target_persona_set": "Chief Data Officer",
            "contacts_returned_raw_count": 3,
            "contacts_after_filter_count": 0,
            "contact_outcome": "skipped",
            "skip_reasons": ["duplicate_email_other_company", "contact_missing_email"],
            "matched_titles": "Chief Data Officer",
            "request_id": "req-123",
        }

        row = diagnostics.build_contact_debug_row(record)

        self.assertEqual(row["primary_skip_reason"], "duplicate_contact")
        self.assertEqual(row["secondary_skip_reason"], "contact_missing_email")
        self.assertEqual(
            json.loads(row["all_skip_reasons"]),
            ["duplicate_contact", "contact_missing_email"],
        )
        self.assertEqual(row["raw_domain"], "careers.acmebank.example")
        self.assertEqual(row["canonical_domain"], "acmebank.example")
        self.assertTrue(row["suspicious_domain"])

    def test_build_row_exposes_compact_contact_failure_summary(self):
        record = {
            "run_id": "run-010",
            "company_id": 456,
            "company_name": "Summary Test",
            "domain": "summary.example",
            "country": "NL",
            "target_persona_set": "Chief Data Officer",
            "contacts_returned_raw_count": 5,
            "contacts_after_filter_count": 0,
            "selected_for_enrich_count": 0,
            "enrich_attempted_count": 0,
            "enrich_success_count": 0,
            "candidates_considered": 5,
            "matched_no_email_count": 0,
            "usable_contacts_found": 0,
            "top_contact_titles_seen": "Sales Director=3|Operations Manager=2",
            "top_adjacent_titles_seen": "Head of Information Technology=1",
            "top_contact_filter_reasons": "persona_score=0.0 tier=none=5|missing_email_pre_enrich=1",
            "persona_match_type": "adjacent",
            "contact_outcome": "skipped",
            "skip_reasons": ["active_sequence_exists"],
            "matched_titles": "",
            "request_id": "req-010",
        }

        row = diagnostics.build_contact_debug_row(record)

        self.assertEqual(row["candidates_considered"], 5)
        self.assertEqual(row["matched_no_email_count"], 0)
        self.assertEqual(row["usable_contacts_found"], 0)
        self.assertEqual(json.loads(row["top_contact_titles_seen"]), ["Sales Director=3", "Operations Manager=2"])
        self.assertEqual(json.loads(row["top_adjacent_titles_seen"]), ["Head of Information Technology=1"])
        self.assertEqual(
            json.loads(row["top_contact_filter_reasons"]),
            ["persona_score=0.0 tier=none=5", "missing_email_pre_enrich=1"],
        )
        self.assertEqual(row["persona_match_type"], "adjacent")
        self.assertEqual(row["primary_skip_reason"], "already_in_active_sequence")

    def test_build_row_includes_title_fallback_metadata(self):
        record = {
            "run_id": "run-003",
            "company_id": 789,
            "company_name": "Fallback Test",
            "domain": "fallback.example",
            "raw_domain": "careers.fallback.example",
            "canonical_domain": "fallback.example",
            "domain_resolution_reason": "bad_subdomain_domain",
            "suspicious_domain": True,
            "country": "NL",
            "target_persona_set": "Chief Data Officer",
            "contacts_returned_raw_count": 2,
            "contacts_after_filter_count": 1,
            "contact_outcome": "found",
            "title_filter_primary_miss": True,
            "fallback_persona_pass_used": True,
            "fallback_used": True,
            "primary_titles_matched": "Chief Data Officer",
            "fallback_titles_matched": "Director of Data",
            "skip_reasons": ["title_filter_primary_miss"],
            "matched_titles": "Director of Data",
            "request_id": "req-321",
        }

        row = diagnostics.build_contact_debug_row(record)

        self.assertTrue(row["title_filter_primary_miss"])
        self.assertTrue(row["fallback_persona_pass_used"])
        self.assertTrue(row["fallback_used"])
        self.assertEqual(row["primary_titles_matched"], "Chief Data Officer")
        self.assertEqual(row["fallback_titles_matched"], "Director of Data")

    def test_build_row_includes_enrich_bounded_fields_and_stop_reason(self):
        record = {
            "run_id": "run-004",
            "company_id": 321,
            "company_name": "Stop Test",
            "domain": "stop.example",
            "country": "NL",
            "company_source": "backlog",
            "target_persona_set": "Chief Data Officer",
            "contacts_returned_raw_count": 5,
            "contacts_after_filter_count": 2,
            "selected_for_enrich_count": 2,
            "enrich_attempted_count": 2,
            "enrich_success_count": 1,
            "fallback_used": True,
            "contact_outcome": "skipped",
            "skip_reasons": ["existing_draft_flow", "lusha_daily_credit_cap_exceeded"],
            "matched_titles": "Chief Data Officer",
            "request_id": "req-555",
            "stop_reason": "lusha_enrich_unavailable",
            "resource_block_reason": "lusha_daily_credit_cap_exceeded",
        }

        row = diagnostics.build_contact_debug_row(record)

        self.assertEqual(row["selected_for_enrich_count"], 2)
        self.assertEqual(row["enrich_attempted_count"], 2)
        self.assertEqual(row["enrich_success_count"], 1)
        self.assertEqual(row["company_source"], "backlog")
        self.assertTrue(row["fallback_used"])
        self.assertEqual(row["primary_skip_reason"], "existing_draft_flow")
        self.assertEqual(row["stop_reason"], "lusha_enrich_unavailable")
        self.assertEqual(row["resource_block_reason"], "lusha_daily_credit_cap_exceeded")

    def test_build_row_includes_queue_priority_metadata(self):
        record = {
            "run_id": "run-005",
            "company_id": 654,
            "company_name": "Queue Test",
            "domain": "queue.example",
            "country": "NL",
            "target_persona_set": "Chief Data Officer",
            "contacts_returned_raw_count": 1,
            "contacts_after_filter_count": 1,
            "contact_outcome": "skipped",
            "skip_reasons": ["already_in_active_sequence"],
            "matched_titles": "",
            "request_id": "req-777",
            "queue_priority_bucket": "already_in_active_sequence",
            "queue_priority_class": "deprioritized_existing_flow",
        }

        row = diagnostics.build_contact_debug_row(record)

        self.assertEqual(row["queue_priority_bucket"], "already_in_active_sequence")
        self.assertEqual(row["queue_priority_class"], "deprioritized_existing_flow")

    def test_write_csv_creates_expected_file(self):
        record = {
            "run_id": "run-002",
            "company_id": 456,
            "company_name": "Acme Ops",
            "domain": "acmeops.example",
            "country": "NL",
            "target_persona_set": "Chief Data Officer",
            "contacts_returned_raw_count": 0,
            "contacts_after_filter_count": 0,
            "contact_outcome": "none",
            "skip_reasons": ["no_contact_found"],
            "matched_titles": "",
            "request_id": "",
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "debug_contact.csv")
            rows = diagnostics.write_contact_debug_csv([record], path=path)

            self.assertEqual(len(rows), 1)
            self.assertTrue(os.path.exists(path))
            with open(path, encoding="utf-8") as handle:
                content = handle.read()
            self.assertIn("primary_skip_reason", content)
            self.assertIn("no_contact_found", content)


if __name__ == "__main__":
    unittest.main(verbosity=2)
