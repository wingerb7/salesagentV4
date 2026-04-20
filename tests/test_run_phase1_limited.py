import unittest
from unittest import mock

from scripts import run_phase1_limited


class TestRunPhase1LimitedDiagnostics(unittest.TestCase):
    def test_summarize_run_execution_counts_run_records_and_pending_review_delta(self):
        rows = [
            {
                "company_id": 1,
                "company_name": "Acme Bank",
                "icp_segment": "mid_market",
                "signal_count": 1,
                "contact_count": 1,
                "lead_status": "signal_ready",
                "draft_count": 0,
                "days_since_accept": 1,
                "pending_signal_window": False,
                "generation_attempted": True,
                "generation_completed": True,
                "blocked_by_budget": False,
                "blocked_by_quality": False,
                "draft_store_status": "stored_pending_review",
                "activation_mode": "signal_based",
                "signal_source": "signal",
                "quality_status": "passed",
                "failure_reason": "",
                "dropoff_stage": "draft_pending_review_created",
            }
        ]
        generation_records = [
            {
                "company_id": 1,
                "generation_attempted": True,
                "generation_completed": True,
                "draft_store_status": "stored_pending_review",
            }
        ]
        contact_records = [
            {
                "company_id": 1,
                "company_source": "current_run",
                "queued_for_contact_discovery": True,
                "contact_discovery_attempted": True,
                "contact_application_status": "created",
                "queue_priority_bucket": "new_attemptable",
                "queue_priority_class": "new_attemptable",
            }
        ]

        execution = run_phase1_limited.summarize_run_execution(
            rows,
            generation_records=generation_records,
            contact_records=contact_records,
            run_metrics={
                "signal_ready_before": 0,
                "signal_ready_after": 1,
                "pending_review_before": 2,
                "pending_review_after": 3,
            },
        )

        self.assertEqual(execution["accepted_this_run"], 1)
        self.assertEqual(execution["current_run_contact_considered_this_run"], 1)
        self.assertEqual(execution["current_run_contact_queued_this_run"], 1)
        self.assertEqual(execution["current_run_contact_skipped_this_run"], 0)
        self.assertEqual(execution["contact_attempted_this_run"], 1)
        self.assertEqual(execution["contacts_found_this_run"], 1)
        self.assertEqual(execution["signal_ready_this_run"], 1)
        self.assertEqual(execution["draft_generation_attempted_this_run"], 1)
        self.assertEqual(execution["draft_generation_completed_this_run"], 1)
        self.assertEqual(execution["drafts_stored_this_run"], 1)
        self.assertEqual(execution["pending_review_created_this_run"], 1)
        self.assertEqual(execution["pending_review_delta_this_run"], 1)
        self.assertEqual(
            execution["current_run_queue_candidates_by_priority_bucket"],
            {"new_attemptable": 1},
        )
        self.assertEqual(
            execution["current_run_queue_candidates_by_priority_class"],
            {"new_attemptable": 1},
        )

    def test_current_state_snapshot_stays_separate_from_run_execution(self):
        rows = [
            {
                "company_id": 1,
                "company_name": "Snapshot Co",
                "icp_segment": "mid_market",
                "signal_count": 0,
                "contact_count": 0,
                "lead_status": "signal_ready",
                "draft_count": 1,
                "days_since_accept": 4,
                "pending_signal_window": False,
                "generation_attempted": False,
                "generation_completed": False,
                "blocked_by_budget": False,
                "blocked_by_quality": False,
                "draft_store_status": "stored_pending_review",
                "activation_mode": "",
                "signal_source": "",
                "quality_status": "",
                "failure_reason": "",
                "dropoff_stage": "signal_ready_no_draft",
            }
        ]

        snapshot = run_phase1_limited.summarize_current_state_snapshot(rows)

        self.assertEqual(snapshot["companies_with_draft_history"], 1)
        self.assertEqual(snapshot["pending_signal_window"], 0)
        self.assertEqual(snapshot["delayed_conversion_likely"], 1)
        self.assertIn("company_statuses", snapshot)
        self.assertNotIn("draft_generation_attempted_this_run", snapshot)
        self.assertNotIn("contacts_found_this_run", snapshot)

    def test_print_funnel_summary_includes_sections_and_bucket_observability(self):
        rows = [
            {
                "company_id": 1,
                "company_name": "Acme Bank",
                "icp_segment": "mid_market",
                "signal_count": 1,
                "contact_count": 1,
                "lead_status": "signal_ready",
                "draft_count": 0,
                "days_since_accept": 1,
                "pending_signal_window": False,
                "generation_attempted": True,
                "generation_completed": True,
                "blocked_by_budget": False,
                "blocked_by_quality": False,
                "draft_store_status": "stored_pending_review",
                "activation_mode": "signal_based",
                "signal_source": "signal",
                "quality_status": "passed",
                "failure_reason": "",
                "dropoff_stage": "draft_pending_review_created",
            }
        ]
        generation_records = [
            {
                "company_id": 1,
                "activation_mode": "signal_based",
                "generation_attempted": True,
                "generation_completed": True,
                "draft_store_status": "stored_pending_review",
            }
        ]
        contact_records = [
            {
                "company_id": 1,
                "company_source": "current_run",
                "contact_discovery_attempted": True,
                "contact_application_status": "created",
                "queue_priority_bucket": "new_attemptable",
                "queue_priority_class": "new_attemptable",
            }
        ]

        with mock.patch("builtins.print") as print_mock:
            run_phase1_limited.print_funnel_summary(
                rows,
                generation_records=generation_records,
                contact_records=contact_records,
                run_metrics={
                    "signal_ready_before": 0,
                    "signal_ready_after": 1,
                    "pending_review_before": 0,
                    "pending_review_after": 1,
                },
            )

        printed = "\n".join(
            str(call.args[0])
            for call in print_mock.call_args_list
            if call.args
        )
        self.assertIn("== Funnel diagnostics ==", printed)
        self.assertIn("== Run execution ==", printed)
        self.assertIn("== Current state snapshot ==", printed)
        self.assertIn("current_run queue candidates by priority bucket", printed)
        self.assertIn("new_attemptable", printed)
        self.assertIn("current_run_contact_considered_this_run", printed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
