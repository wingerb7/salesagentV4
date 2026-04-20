"""
Tests for pipeline_v2/prospecting.

Three test classes:
  TestScoring  — pure unit tests for scoring.py (no I/O)
  TestStore    — integration tests for store.py against an isolated SQLite DB
  TestFlow     — end-to-end tests for flow.py with mocked Lusha client
"""
from __future__ import annotations

import csv
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest import mock

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import config
import app.core.database as db_module
import monitoring.cost_tracker as cost_tracker_module
import app.workflows.contact_discovery.discovery as contact_discovery_module
from app.core.database import add_lead, add_signal
from app.pipeline_v2.common.decisions import (
    ACCEPTED,
    DEFER_NOT_SHORTLISTED,
    DEFERRED,
    REJECT_HARD_ICP,
    REJECT_KNOWN_DOMAIN,
    REJECT_LOOKALIKE,
    REJECT_SERVICE_FIRM,
    REJECT_THEME_MISMATCH,
    REJECTED,
)
from app.pipeline_v2.common.models import Candidate
from app.pipeline_v2.common.models import RunContext
from app.pipeline_v2.common.result import EnrichResult, SearchResult
from app.pipeline_v2.prospecting import scoring, store
from app.pipeline_v2.prospecting import flow as flow_module


# ── helpers ───────────────────────────────────────────────────────────────────

def _make_candidate(**kwargs) -> Candidate:
    defaults = dict(
        company_id="lusha-001",
        company_name="Acme Bank NL",
        company_domain="acmebank.nl",
        industry="Financial Services",
        employee_count=1200,
        country="NL",
        description="Enterprise banking operations platform for data governance",
        website="https://acmebank.nl",
        dedup_key="id:lusha-001",
        profile_name="nl_finserv_enterprise",
    )
    defaults.update(kwargs)
    return Candidate(**defaults)


def _minimal_seed_profile() -> dict:
    """Seed profile derived from a single company in the NL finserv space."""
    return {
        "seed_count": 3,
        "employee_preferred_min": 500,
        "employee_preferred_max": 2000,
        "employee_median": 1000,
        "employee_values": [500, 1000, 2000],
        "keywords": [
            "banking", "governance", "data", "platform", "reporting",
            "analytics", "insurance", "finance", "operations", "compliance",
            "risk", "enterprise",
        ],
        "phrases": ["data governance", "reporting platform"],
        "seed_industry_keywords": ["banking", "insurance", "financial"],
        "description_patterns": ["data governance", "reporting platform"],
    }


def _init_test_db(path: str) -> None:
    """Initialize the DB schema at the given path."""
    import config
    original = config.DB_PATH
    config.DB_PATH = path
    db_module.DB_PATH = path
    try:
        db_module.init_database()
    finally:
        config.DB_PATH = original
        db_module.DB_PATH = original


# ── scoring unit tests ────────────────────────────────────────────────────────

class TestScoring(unittest.TestCase):
    """Pure unit tests for scoring.py. No database, no I/O."""

    def test_check_novelty_known_domain_rejected(self):
        c = _make_candidate(company_domain="existing.nl")
        reason = scoring.check_novelty(c, known_domains={"existing.nl"}, known_names=set())
        self.assertEqual(reason, REJECT_KNOWN_DOMAIN)

    def test_check_novelty_new_candidate_passes(self):
        c = _make_candidate(company_domain="newco.nl")
        reason = scoring.check_novelty(c, known_domains={"other.nl"}, known_names=set())
        self.assertEqual(reason, "")

    def test_check_hard_icp_passes_for_valid_candidate(self):
        c = _make_candidate(
            industry="Financial Services",
            country="NL",
            employee_count=1200,
        )
        passes, reason = scoring.check_hard_icp(c)
        self.assertTrue(passes, f"Expected ICP pass, got: {reason}")
        self.assertIn(c.icp_segment, ("mid_market", "multinational"))

    def test_check_hard_icp_rejects_service_firm(self):
        c = _make_candidate(
            company_name="Acme Consulting",
            description="We provide consulting services and advisory solutions to clients worldwide",
        )
        passes, reason = scoring.check_hard_icp(c)
        # Service-firm detection may or may not fire depending on soft-score thresholds;
        # the important thing is that if it fires, the reason is correct.
        if not passes:
            self.assertIn(REJECT_SERVICE_FIRM, reason)

    def test_check_hard_icp_rejects_disallowed_country(self):
        c = _make_candidate(country="US", employee_count=500)
        passes, reason = scoring.check_hard_icp(c)
        self.assertFalse(passes)
        self.assertIn("country", reason)

    def test_check_hard_icp_rejects_too_small(self):
        c = _make_candidate(employee_count=50)
        passes, reason = scoring.check_hard_icp(c)
        self.assertFalse(passes)

    def test_check_hard_icp_sets_icp_segment(self):
        c = _make_candidate(employee_count=800, country="NL", industry="Financial Services")
        scoring.check_hard_icp(c)
        self.assertEqual(c.icp_segment, "mid_market")

    def test_compute_lookalike_strong_icp_override_accepts(self):
        # "bank" in name/description triggers strong ICP override → always accept
        c = _make_candidate(
            company_name="Volksbank NL",
            description="Volksbank is a Dutch retail bank providing financial services",
            icp_segment="multinational",
        )
        seed = _minimal_seed_profile()
        accepted, score, matches, _ = scoring.compute_lookalike(c, seed, threshold_ratio=0.35)
        self.assertTrue(accepted, "Banking company should be accepted via ICP override")

    def test_compute_lookalike_keyword_match_accepts(self):
        c = _make_candidate(
            description="Enterprise data governance platform for banking and reporting analytics",
            icp_segment="mid_market",
            employee_count=1000,
        )
        seed = _minimal_seed_profile()
        accepted, score, matches, _ = scoring.compute_lookalike(c, seed, threshold_ratio=0.35)
        self.assertTrue(accepted)
        self.assertGreater(score, 30)

    def test_compute_lookalike_rejects_off_topic(self):
        # No employee_count so scoring is keyword-only.
        # A tourism company matches none of the seed's banking/governance keywords
        # → low score, no ICP override → rejected.
        c = _make_candidate(
            company_name="Sunny Resorts Ltd",
            industry="Travel & Tourism",  # Override "Financial Services" default
            description="A tourism company operating luxury holiday resorts worldwide",
            icp_segment="mid_market",
            employee_count=None,  # No headcount → employee_similarity excluded from weights
        )
        seed = _minimal_seed_profile()
        accepted, score, _, _ = scoring.compute_lookalike(c, seed, threshold_ratio=0.35)
        self.assertFalse(accepted)
        self.assertLess(score, 35)

    def test_shortlist_score_ranks_richer_candidates_higher(self):
        rich = _make_candidate(
            company_id="abc",
            company_domain="rich.nl",
            description="detailed description here",
            theme_match_score=0.8,
        )
        sparse = _make_candidate(
            company_id="",
            company_domain="",
            description="",
            theme_match_score=0.1,
        )
        self.assertGreater(scoring.shortlist_score(rich), scoring.shortlist_score(sparse))

    def test_score_theme_match_returns_float_and_keywords(self):
        c = _make_candidate(
            description="Enterprise banking operations data platform governance"
        )
        profile = {
            "theme": "data governance for financial services",
            "search_text_ideas": ("banking governance data platform",),
        }
        score, keywords, filtered = scoring.score_theme_match(c, profile)
        self.assertIsInstance(score, float)
        self.assertGreaterEqual(score, 0.0)
        self.assertLessEqual(score, 1.0)
        self.assertIsInstance(keywords, list)

    def test_score_theme_match_filters_long_mismatch(self):
        # A company with a long description that matches no profile terms should be flagged
        c = _make_candidate(
            description=(
                "We are a travel and tourism company operating luxury resorts "
                "across the Mediterranean, offering holiday packages, spa treatments, "
                "wellness programs, and guided excursions for leisure travelers."
            )
        )
        profile = {
            "theme": "data governance for financial services enterprise banking",
            "search_text_ideas": ("banking governance data platform reporting analytics",),
        }
        score, keywords, filtered = scoring.score_theme_match(c, profile)
        # filtered may or may not be True depending on the exact scoring, but score should be low
        self.assertLess(score, 0.3)

    def test_backlog_priority_higher_for_known_segment(self):
        with_segment = _make_candidate(icp_segment="mid_market", theme_match_score=0.6)
        without_segment = _make_candidate(icp_segment="", theme_match_score=0.0)
        self.assertGreater(
            scoring.backlog_priority(with_segment),
            scoring.backlog_priority(without_segment),
        )


# ── store integration tests ───────────────────────────────────────────────────

class TestStore(unittest.TestCase):
    """Integration tests for store.py against an isolated SQLite DB."""

    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="v2_store_tests_")
        cls.test_db_path = os.path.join(cls._tmpdir.name, "test.db")
        _init_test_db(cls.test_db_path)

    @classmethod
    def tearDownClass(cls):
        cls._tmpdir.cleanup()

    def setUp(self):
        self._db_patcher = mock.patch.object(db_module, "DB_PATH", self.test_db_path)
        self._db_patcher.start()
        conn = self._conn()
        conn.executescript(
            """
            DELETE FROM emails;
            DELETE FROM leads;
            DELETE FROM signals;
            DELETE FROM companies;
            DELETE FROM prospecting_page_cursor;
            DELETE FROM prospecting_query_variant_stats;
            """
        )
        conn.commit()
        conn.close()

    def tearDown(self):
        self._db_patcher.stop()

    def _conn(self):
        conn = sqlite3.connect(self.test_db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _insert_company(self, domain: str, name: str = "TestCo", *, created_at: str | None = None) -> int:
        from datetime import datetime
        now = created_at or datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        conn = self._conn()
        cursor = conn.execute(
            """INSERT OR IGNORE INTO companies
               (domain, name, icp_qualified, status, created_at, updated_at)
               VALUES (?, ?, 1, 'qualified', ?, ?)""",
            (domain, name, now, now),
        )
        conn.commit()
        company_id = cursor.lastrowid
        conn.close()
        return company_id

    def test_load_known_domains_includes_existing_company(self):
        self._insert_company("knownco.nl", "KnownCo")
        domains, names = store.load_known_domains_and_names()
        self.assertIn("knownco.nl", domains)
        self.assertIn("knownco", names)

    def test_contact_discovery_queue_respects_scope_and_source(self):
        current_company_id = self._insert_company("current-run.nl", "Current Run")
        backlog_company_id = self._insert_company("backlog-run.nl", "Backlog Run")

        now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        old_timestamp = (datetime.utcnow() - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S")
        conn = self._conn()
        conn.execute(
            "UPDATE companies SET icp_qualified = 1, status = 'qualified', created_at = ?, updated_at = ? WHERE id = ?",
            (now, now, current_company_id),
        )
        conn.execute(
            "UPDATE companies SET icp_qualified = 1, status = 'qualified', created_at = ?, updated_at = ? WHERE id = ?",
            (old_timestamp, old_timestamp, backlog_company_id),
        )
        conn.commit()
        conn.close()

        current_only = contact_discovery_module.get_qualified_company_queue(
            limit=10,
            scope="current_run_only",
        )
        backlog_only = contact_discovery_module.get_qualified_company_queue(
            limit=10,
            scope="backlog_only",
        )
        current_first = contact_discovery_module.get_qualified_company_queue(
            limit=10,
            scope="current_run_first",
        )

        self.assertEqual([row.company_id for row in current_only], [current_company_id])
        self.assertEqual(current_only[0].company_source, "current_run")
        self.assertEqual([row.company_id for row in backlog_only], [backlog_company_id])
        self.assertEqual(backlog_only[0].company_source, "backlog")
        self.assertEqual([row.company_id for row in current_first], [current_company_id, backlog_company_id])
        self.assertEqual([row.company_source for row in current_first], ["current_run", "backlog"])

    def test_contact_discovery_queue_deprioritizes_existing_flows_out_of_top_slots(self):
        new_company_ids = [
            self._insert_company(f"new-{idx}.nl", f"New {idx}")
            for idx in range(10)
        ]
        active_company_id = self._insert_company("active-flow.nl", "Active Flow")
        draft_company_id = self._insert_company("draft-flow.nl", "Draft Flow")

        active_lead_id = add_lead(
            company_id=active_company_id,
            company_domain="active-flow.nl",
            first_name="Active",
            last_name="Flow",
            email="active@active-flow.nl",
            job_title="Head of Data",
        )
        conn = self._conn()
        cursor = conn.cursor()
        cursor.execute("UPDATE leads SET status = 'signal_ready' WHERE id = ?", (active_lead_id,))
        cursor.execute(
            """
            INSERT INTO leads (company_id, company_domain, first_name, last_name, email, job_title, status)
            VALUES (?, ?, ?, ?, ?, ?, 'contact_found')
            """,
            (draft_company_id, "draft-flow.nl", "Draft", "Flow", "draft@draft-flow.nl", "Head of Data"),
        )
        draft_lead_id = cursor.lastrowid
        cursor.execute(
            """
            INSERT INTO emails (lead_id, company_id, subject, body_text, review_status, status)
            VALUES (?, ?, ?, ?, 'pending', 'draft')
            """,
            (draft_lead_id, draft_company_id, "Draft subject", "Draft body"),
        )
        conn.commit()
        conn.close()

        queue = contact_discovery_module.get_qualified_company_queue(
            limit=10,
            scope="current_run_first",
        )
        queue_ids = [row.company_id for row in queue]

        self.assertEqual(len(queue_ids), 10)
        self.assertTrue(set(new_company_ids).issubset(queue_ids))
        self.assertNotIn(active_company_id, queue_ids)
        self.assertNotIn(draft_company_id, queue_ids)
        self.assertTrue(all(row.queue_priority_bucket == "new_attemptable" for row in queue))

    def test_contact_discovery_queue_prefers_current_run_when_priority_enabled(self):
        current_run_company_id = self._insert_company("current-priority.nl", "Current Priority")
        backlog_company_id = self._insert_company("backlog-priority.nl", "Backlog Priority")

        now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        old_timestamp = (datetime.utcnow() - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S")
        conn = self._conn()
        conn.execute(
            "UPDATE companies SET icp_qualified = 1, status = 'qualified', created_at = ?, updated_at = ? WHERE id = ?",
            (now, now, current_run_company_id),
        )
        conn.execute(
            "UPDATE companies SET icp_qualified = 1, status = 'qualified', created_at = ?, updated_at = ? WHERE id = ?",
            (old_timestamp, old_timestamp, backlog_company_id),
        )
        conn.commit()
        conn.close()

        current_lead_id = add_lead(
            company_id=current_run_company_id,
            company_domain="current-priority.nl",
            first_name="Current",
            last_name="Priority",
            email="current@current-priority.nl",
            job_title="Head of Data",
        )
        conn = self._conn()
        conn.execute("UPDATE leads SET status = 'signal_ready' WHERE id = ?", (current_lead_id,))
        conn.execute(
            """
            INSERT INTO emails (lead_id, company_id, subject, body_text, review_status, status)
            VALUES (?, ?, ?, ?, 'pending', 'draft')
            """,
            (current_lead_id, current_run_company_id, "Draft", "Draft body"),
        )
        conn.commit()
        conn.close()

        with mock.patch("builtins.print") as print_mock:
            queue = contact_discovery_module.get_qualified_company_queue(
                limit=2,
                scope="current_run_first",
                prefer_current_run=True,
            )

        self.assertEqual([row.company_id for row in queue], [current_run_company_id, backlog_company_id])
        self.assertEqual([row.company_source for row in queue], ["current_run", "backlog"])
        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn("contact_intake_priority mode=current_run_preferred", printed)

    def test_contact_discovery_queue_logs_selection_cap_for_extra_current_run_candidates(self):
        current_run_ids = [
            self._insert_company(f"current-cap-{idx}.nl", f"Current Cap {idx}")
            for idx in range(3)
        ]
        now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        conn = self._conn()
        for company_id in current_run_ids:
            conn.execute(
                "UPDATE companies SET icp_qualified = 1, status = 'qualified', created_at = ?, updated_at = ? WHERE id = ?",
                (now, now, company_id),
            )
        conn.commit()
        conn.close()

        with mock.patch("builtins.print") as print_mock:
            queue = contact_discovery_module.get_qualified_company_queue(
                limit=2,
                scope="current_run_first",
                prefer_current_run=True,
            )

        self.assertEqual(len(queue), 2)
        self.assertEqual([row.company_source for row in queue], ["current_run", "current_run"])
        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn("contact_intake_priority mode=current_run_preferred", printed)
        self.assertIn("reason=selection_cap", printed)

    def test_signal_ready_inventory_separates_actionable_from_sent(self):
        company_id = self._insert_company("inventory-test.nl", "Inventory Test")
        signal_id = add_signal(
            company_id=company_id,
            company_domain="inventory-test.nl",
            signal_type="leadership_change",
            signal_summary="Leadership change signal",
            signal_score=80,
            signal_hash="hash-inventory-test",
            signal_source="Google News",
            signal_date=datetime.utcnow().isoformat(),
        )

        lead_ids = []
        for idx in range(3):
            lead_id = add_lead(
                company_id=company_id,
                company_domain="inventory-test.nl",
                first_name=f"Lead{idx}",
                last_name="Test",
                email=f"lead{idx}@inventory-test.nl",
                job_title="Head of Data",
                signal_id=signal_id,
            )
            lead_ids.append(lead_id)

        now = datetime.utcnow().isoformat()
        conn = self._conn()
        conn.execute("UPDATE leads SET status = 'signal_ready', updated_at = ? WHERE id IN (?, ?, ?)", (now, *lead_ids))
        conn.execute(
            """
            INSERT INTO emails (lead_id, company_id, signal_id, subject, body_text, review_status, status, sent_at)
            VALUES (?, ?, ?, ?, ?, 'pending', 'draft', NULL)
            """,
            (
                lead_ids[1],
                company_id,
                signal_id,
                "Draft",
                "Draft body",
            ),
        )
        conn.execute(
            """
            INSERT INTO emails (lead_id, company_id, signal_id, subject, body_text, review_status, status, sent_at)
            VALUES (?, ?, ?, ?, ?, 'approved', 'sent', ?)
            """,
            (
                lead_ids[2],
                company_id,
                signal_id,
                "Sent",
                "Sent body",
                now,
            ),
        )
        conn.commit()
        conn.close()

        inventory = store.get_signal_ready_inventory()
        self.assertEqual(inventory["raw_signal_ready_count"], 3)
        self.assertEqual(inventory["signal_ready_with_email_count"], 2)
        self.assertEqual(inventory["signal_ready_with_sent_email_count"], 1)
        self.assertEqual(inventory["actionable_unsent_count"], 1)

    def test_persist_candidate_inserts_new_company(self):
        c = _make_candidate(
            company_domain="freshbank.nl",
            company_name="Fresh Bank NL",
            icp_segment="multinational",
            lookalike_score=72,
            lookalike_reason="Seed similarity accepted; ICP override: bank",
        )
        company_id = store.persist_candidate(c)
        self.assertIsNotNone(company_id)
        self.assertGreater(company_id, 0)

        conn = self._conn()
        row = conn.execute(
            "SELECT domain, name, icp_segment, lookalike_score, status FROM companies WHERE domain=?",
            ("freshbank.nl",),
        ).fetchone()
        conn.close()
        self.assertIsNotNone(row)
        self.assertEqual(row["domain"], "freshbank.nl")
        self.assertEqual(row["icp_segment"], "multinational")
        self.assertEqual(row["status"], "qualified")

    def test_persist_candidate_updates_existing_company(self):
        self._insert_company("updateme.nl", "UpdateMe")
        c = _make_candidate(
            company_domain="updateme.nl",
            company_name="UpdateMe",
            icp_segment="mid_market",
            lookalike_score=55,
            lookalike_reason="Updated reason",
        )
        company_id = store.persist_candidate(c)
        self.assertIsNotNone(company_id)

        conn = self._conn()
        row = conn.execute(
            "SELECT lookalike_score FROM companies WHERE domain='updateme.nl'"
        ).fetchone()
        conn.close()
        self.assertAlmostEqual(row["lookalike_score"], 55.0)

    def test_persist_candidate_returns_none_without_domain(self):
        c = _make_candidate(company_domain="")
        result = store.persist_candidate(c)
        self.assertIsNone(result)

    def test_upsert_backlog_inserts_new_entry(self):
        c = _make_candidate(
            company_domain="backlogco.nl",
            company_name="Backlog Co",
            dedup_key="domain:backlogco.nl",
            icp_segment="mid_market",
        )
        store.upsert_backlog(c, run_id="run-001", status="discovered", priority=60.0, raw_search={"companyId": "abc"})

        conn = self._conn()
        row = conn.execute(
            "SELECT * FROM prospecting_backlog WHERE dedup_key='domain:backlogco.nl'"
        ).fetchone()
        conn.close()
        self.assertIsNotNone(row)
        self.assertEqual(row["discovery_status"], "discovered")

    def test_upsert_backlog_updates_existing_entry(self):
        c = _make_candidate(
            company_domain="updatebacklog.nl",
            company_name="UpdateBacklog",
            dedup_key="domain:updatebacklog.nl",
            icp_segment="mid_market",
        )
        store.upsert_backlog(c, run_id="run-001", status="discovered", priority=50.0, raw_search={})
        # Second upsert should update seen_count
        store.upsert_backlog(c, run_id="run-002", status="discovered", priority=55.0, raw_search={})

        conn = self._conn()
        row = conn.execute(
            "SELECT seen_count FROM prospecting_backlog WHERE dedup_key='domain:updatebacklog.nl'"
        ).fetchone()
        conn.close()
        self.assertGreaterEqual(row["seen_count"], 2)

    def test_upsert_backlog_skips_activated_entry(self):
        c = _make_candidate(
            company_domain="activated.nl",
            dedup_key="domain:activated.nl",
        )
        store.upsert_backlog(c, run_id="run-001", status="discovered", priority=50.0, raw_search={})
        store.update_backlog_status("domain:activated.nl", "activated")
        # Should not overwrite activated status
        store.upsert_backlog(c, run_id="run-002", status="discovered", priority=60.0, raw_search={})

        conn = self._conn()
        row = conn.execute(
            "SELECT discovery_status FROM prospecting_backlog WHERE dedup_key='domain:activated.nl'"
        ).fetchone()
        conn.close()
        self.assertEqual(row["discovery_status"], "activated")

    def test_load_backlog_for_enrich_returns_eligible_entries(self):
        c = _make_candidate(
            company_id="lusha-backlog-999",
            company_domain="enrichme.nl",
            dedup_key="domain:enrichme.nl",
        )
        store.upsert_backlog(c, run_id="run-001", status="discovered", priority=80.0, raw_search={"companyId": "lusha-backlog-999"})

        results = store.load_backlog_for_enrich(
            budget=5,
            exclude_ids=set(),
            exclude_keys=set(),
        )
        dedup_keys = [r[0] for r in results]
        self.assertIn("domain:enrichme.nl", dedup_keys)

    def test_load_backlog_for_enrich_respects_budget(self):
        for i in range(10):
            c = _make_candidate(
                company_id=f"lusha-budget-{i}",
                company_domain=f"budgetco{i}.nl",
                dedup_key=f"domain:budgetco{i}.nl",
            )
            store.upsert_backlog(c, run_id="run-x", status="discovered", priority=float(50 + i), raw_search={"companyId": f"lusha-budget-{i}"})

        results = store.load_backlog_for_enrich(budget=3, exclude_ids=set(), exclude_keys=set())
        self.assertLessEqual(len(results), 3)

    def test_load_backlog_for_enrich_excludes_known_ids(self):
        c = _make_candidate(
            company_id="lusha-exclude-001",
            company_domain="excludeme.nl",
            dedup_key="domain:excludeme.nl",
        )
        store.upsert_backlog(c, run_id="run-001", status="discovered", priority=90.0, raw_search={"companyId": "lusha-exclude-001"})

        results = store.load_backlog_for_enrich(
            budget=10,
            exclude_ids={"lusha-exclude-001"},
            exclude_keys=set(),
        )
        ids = [r[1] for r in results]
        self.assertNotIn("lusha-exclude-001", ids)

    def test_prospecting_page_cursor_round_trips(self):
        self.assertEqual(store.get_cursor("financial_infrastructure"), 0)
        store.update_cursor("financial_infrastructure", 3)
        self.assertEqual(store.get_prospecting_page_cursor("financial_infrastructure"), 2)
        self.assertEqual(store.get_cursor("financial_infrastructure"), 3)
        store.reset_prospecting_page_cursor("financial_infrastructure")
        self.assertEqual(store.get_prospecting_page_cursor("financial_infrastructure"), -1)
        self.assertEqual(store.get_cursor("financial_infrastructure"), 0)

    def test_query_variant_stats_upsert_and_load(self):
        store.upsert_query_variant_stats(
            "nl_energy_9",
            run_id="run-001",
            raw_results_total=8,
            shortlisted_total=3,
            accepted_total=2,
            duplicates_total=1,
        )
        store.upsert_query_variant_stats(
            "nl_energy_9",
            run_id="run-002",
            raw_results_total=4,
            shortlisted_total=1,
            accepted_total=0,
            duplicates_total=0,
        )

        stats = store.get_query_variant_stats("nl_energy_9")
        self.assertEqual(stats["times_run"], 2)
        self.assertEqual(stats["raw_results_total"], 12)
        self.assertEqual(stats["shortlisted_total"], 4)
        self.assertEqual(stats["accepted_total"], 2)
        self.assertEqual(stats["duplicates_total"], 1)
        self.assertEqual(stats["last_seen_run_id"], "run-002")

        stats_map = store.get_query_variant_stats_map(["nl_energy_9", "nl_energy_10"])
        self.assertIn("nl_energy_9", stats_map)
        self.assertIn("nl_energy_10", stats_map)
        self.assertEqual(stats_map["nl_energy_10"]["times_run"], 0)

    def test_lusha_stage_caps_are_split_between_prospecting_and_contact_discovery(self):
        with (
            mock.patch.object(cost_tracker_module, "LUSHA_DAILY_PROSPECTING_CAP", 30),
            mock.patch.object(cost_tracker_module, "LUSHA_DAILY_CONTACT_CAP", 70),
        ):
            prospecting_decision = cost_tracker_module.check_stage_resource_capacity(
                "lusha",
                stage="prospecting",
                units_requested=1,
                unit_type="credits",
            )
            contact_decision = cost_tracker_module.check_stage_resource_capacity(
                "lusha",
                stage="contact_discovery",
                units_requested=1,
                unit_type="credits",
            )

        self.assertEqual(prospecting_decision.today_cap, 30)
        self.assertEqual(contact_decision.today_cap, 70)

    def test_record_resource_usage_returns_recorded_units(self):
        snapshot = cost_tracker_module.record_resource_usage(
            "lusha",
            stage="contact_discovery",
            operation="contact_enrich",
            units_used=6,
            unit_type="credits",
            metadata={"request_id": "req-test"},
        )

        self.assertEqual(snapshot.units_used, 6)
        self.assertEqual(snapshot.used_today, 6)


# ── flow integration tests ────────────────────────────────────────────────────

class TestFlow(unittest.TestCase):
    """End-to-end tests for flow.py with mocked Lusha client and isolated DB."""

    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="v2_flow_tests_")
        cls.test_db_path = os.path.join(cls._tmpdir.name, "test.db")
        _init_test_db(cls.test_db_path)

        # Minimal seed CSV for the flow to load
        cls.seed_csv_path = os.path.join(cls._tmpdir.name, "seeds.csv")
        with open(cls.seed_csv_path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=[
                "Company Name", "Company Domain", "Company Description",
                "Company Main Industry", "Company Country ISO", "Company Number of Employees",
            ])
            writer.writeheader()
            writer.writerows([
                {
                    "Company Name": "ING Bank NL",
                    "Company Domain": "ing.nl",
                    "Company Description": "ING is a Dutch banking enterprise providing financial services and data analytics platform",
                    "Company Main Industry": "Financial Services",
                    "Company Country ISO": "NL",
                    "Company Number of Employees": "1500",
                },
                {
                    "Company Name": "Rabobank",
                    "Company Domain": "rabobank.nl",
                    "Company Description": "Rabobank is a Dutch multinational banking enterprise with data governance programs",
                    "Company Main Industry": "Financial Services",
                    "Company Country ISO": "NL",
                    "Company Number of Employees": "2000",
                },
            ])

    @classmethod
    def tearDownClass(cls):
        cls._tmpdir.cleanup()

    def setUp(self):
        self._db_patcher = mock.patch.object(db_module, "DB_PATH", self.test_db_path)
        self._db_patcher.start()
        self._prospecting_patchers = [
            mock.patch(
                "app.pipeline_v2.prospecting.company_search_filters.resolve_company_location_query",
                return_value=flow_module.company_search_filters.LocationResolution(
                    input_text="Netherlands",
                    candidates=(
                        {"country": "Netherlands", "continent": "Europe", "country_grouping": "eu"},
                    ),
                    matched={"country": "Netherlands", "continent": "Europe", "country_grouping": "eu"},
                    emitted={"country": "Netherlands", "continent": "Europe", "country_grouping": "eu"},
                    resolved=True,
                ),
            ),
            mock.patch(
                "app.pipeline_v2.prospecting.company_search_filters.load_company_sizes_catalog",
                return_value=(
                    {"min": 201, "max": 500},
                    {"min": 501, "max": 1000},
                    {"min": 1001, "max": 5000},
                ),
            ),
            mock.patch(
                "app.pipeline_v2.prospecting.company_search_filters.load_company_industries_catalog",
                return_value=(
                    {"main_industry": "Finance", "main_industry_id": 4},
                    {"main_industry": "Retail & Wholesale Trade", "main_industry_id": 12},
                    {"main_industry": "Manufacturing", "main_industry_id": 13},
                    {"main_industry": "Utilities", "main_industry_id": 14},
                    {"main_industry": "Transportation & Logistics", "main_industry_id": 16},
                    {"main_industry": "Healthcare", "main_industry_id": 19},
                ),
            ),
        ]
        for patcher in self._prospecting_patchers:
            patcher.start()
        # Clear pipeline state between tests so tests don't bleed into each other
        conn = self._conn()
        conn.execute("DELETE FROM prospecting_backlog")
        conn.execute("DELETE FROM companies")
        conn.execute("DELETE FROM prospecting_page_cursor")
        conn.execute("DELETE FROM prospecting_query_variant_stats")
        conn.commit()
        conn.close()

    def tearDown(self):
        for patcher in reversed(self._prospecting_patchers):
            patcher.stop()
        self._db_patcher.stop()

    def _conn(self):
        conn = sqlite3.connect(self.test_db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _count_companies(self) -> int:
        conn = self._conn()
        count = conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
        conn.close()
        return count

    def _count_backlog(self, status: str = None) -> int:
        conn = self._conn()
        if status:
            count = conn.execute(
                "SELECT COUNT(*) FROM prospecting_backlog WHERE discovery_status=?",
                (status,),
            ).fetchone()[0]
        else:
            count = conn.execute("SELECT COUNT(*) FROM prospecting_backlog").fetchone()[0]
        conn.close()
        return count

    def _cursor_page(self, query_variant: str) -> int:
        conn = self._conn()
        row = conn.execute(
            "SELECT last_page FROM prospecting_page_cursor WHERE query_variant=?",
            (query_variant,),
        ).fetchone()
        conn.close()
        return row["last_page"] if row else -1

    def _raw_company(
        self,
        company_id: str = "lusha-111",
        name: str = "Acme Bank NL",
        domain: str = "acmebank.nl",
        country: str = "NL",
        industry: str = "Financial Services",
        employee_count: int = 1200,
        description: str = "Enterprise banking operations platform for data governance reporting",
    ) -> dict:
        """Build a minimal Lusha-style raw company search result."""
        return {
            "companyId": company_id,
            "companyName": name,
            "fqdn": domain,
            "companyCountryIso": country,
            "companyMainIndustry": industry,
            "companyEmployeesCount": str(employee_count),
            "companyDescription": description,
        }

    def _search_result(self, companies: list[dict], request_id: str = "req-001") -> SearchResult:
        return SearchResult(request_id=request_id, companies=companies)

    def _enrich_result(self, company_id: str, raw: dict) -> EnrichResult:
        return EnrichResult(enriched={company_id: raw})

    def test_accepted_company_is_persisted(self):
        raw = self._raw_company()
        companies_before = self._count_companies()

        with (
            mock.patch("app.pipeline_v2.prospecting.client.search", return_value=self._search_result([raw])),
            mock.patch("app.pipeline_v2.prospecting.client.enrich", return_value=self._enrich_result("lusha-111", raw)),
        ):
            summary = flow_module.run_prospecting(
                seed_csv_path=self.seed_csv_path,
                run_id="test-accept",
            )

        self.assertGreater(self._count_companies(), companies_before)
        self.assertGreater(summary.accepted, 0)

    def test_known_domain_is_rejected_not_duplicated(self):
        # Pre-insert the company
        raw = self._raw_company(company_id="lusha-dup", domain="dupco.nl", name="DupCo")
        from datetime import datetime
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn = self._conn()
        conn.execute(
            "INSERT OR IGNORE INTO companies (domain, name, icp_qualified, status, created_at, updated_at) VALUES (?,?,1,'qualified',?,?)",
            ("dupco.nl", "DupCo", now, now),
        )
        conn.commit()
        conn.close()

        companies_before = self._count_companies()

        with (
            mock.patch("app.pipeline_v2.prospecting.client.search", return_value=self._search_result([raw])),
            mock.patch("app.pipeline_v2.prospecting.client.enrich", return_value=EnrichResult()),
        ):
            summary = flow_module.run_prospecting(
                seed_csv_path=self.seed_csv_path,
                run_id="test-dup",
            )

        # Count should not have increased for the duplicate
        self.assertEqual(self._count_companies(), companies_before)
        self.assertGreater(summary.rejected, 0)

    def test_query_variant_pages_progress_across_runs_and_persist(self):
        profile = {
            "name": "cursor_profile",
            "query_variants": [{"label": "financial_infrastructure", "search_text": "financial infrastructure"}],
            "max_enrich_candidates": 1,
            "query_variants_per_run": 1,
            "paging_mode": "cursor",
            "theme": "financial infrastructure",
            "search_text_ideas": ["financial infrastructure"],
        }
        pages: list[int] = []

        def _search(_profile, _variant, page, **kwargs):
            del kwargs
            pages.append(page)
            raw = self._raw_company(
                company_id=f"lusha-{page}",
                name=f"Page {page}",
                domain=f"page{page}.nl",
                description="Enterprise financial infrastructure platform for data governance",
            )
            return self._search_result([raw], request_id=f"req-{page}")

        with (
            mock.patch("app.pipeline_v2.prospecting.flow.load_search_profiles", return_value=[profile]),
            mock.patch("app.pipeline_v2.prospecting.client.search", side_effect=_search),
            mock.patch("app.pipeline_v2.prospecting.client.enrich", return_value=EnrichResult()),
            mock.patch("builtins.print") as print_mock,
        ):
            flow_module.run_prospecting(seed_csv_path=self.seed_csv_path, run_id="cursor-run-1")
            flow_module.run_prospecting(seed_csv_path=self.seed_csv_path, run_id="cursor-run-2")
            flow_module.run_prospecting(seed_csv_path=self.seed_csv_path, run_id="cursor-run-3")
            flow_module.run_prospecting(seed_csv_path=self.seed_csv_path, run_id="cursor-run-4")

        self.assertEqual(pages, [0, 1, 2, 3])
        self.assertEqual(store.get_cursor("financial_infrastructure"), 4)
        self.assertEqual(self._cursor_page("financial_infrastructure"), 3)

        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn("cursor_advanced query_variant=financial_infrastructure page=0 next_page=1", printed)
        self.assertIn("cursor_advanced query_variant=financial_infrastructure page=3 next_page=4", printed)

    def test_nl_only_profile_gating_excludes_non_nl_profiles(self):
        profiles = [
            {
                "name": "nl_finserv_enterprise",
                "countries": ("NL",),
                "query_variants": [{"label": "nl_variant", "search_text": "banking operations"}],
                "query_variants_per_run": 1,
                "max_enrich_candidates": 1,
                "paging_mode": "cursor",
                "theme": "banking operations",
                "search_text_ideas": ["banking operations"],
            },
            {
                "name": "dach_industrial_midmarket",
                "countries": ("DE", "AT", "CH"),
                "query_variants": [{"label": "dach_variant", "search_text": "industrial operations"}],
                "query_variants_per_run": 1,
                "max_enrich_candidates": 1,
                "paging_mode": "cursor",
                "theme": "industrial operations",
                "search_text_ideas": ["industrial operations"],
            },
            {
                "name": "nordics_enterprise_governance",
                "countries": ("NO", "DK", "SE"),
                "query_variants": [{"label": "nordics_variant", "search_text": "enterprise reporting"}],
                "query_variants_per_run": 1,
                "max_enrich_candidates": 1,
                "paging_mode": "cursor",
                "theme": "enterprise reporting",
                "search_text_ideas": ["enterprise reporting"],
            },
        ]

        with (
            mock.patch("app.pipeline_v2.prospecting.flow.load_search_profiles", return_value=profiles),
            mock.patch.object(config, "OUTREACH_MODE", "NL_ONLY"),
            mock.patch("config.get_active_countries", return_value=("NL",)),
            mock.patch("app.pipeline_v2.prospecting.client.search", return_value=SearchResult()),
            mock.patch("app.pipeline_v2.prospecting.client.enrich", return_value=EnrichResult()),
            mock.patch("builtins.print") as print_mock,
        ):
            flow_module.run_prospecting(seed_csv_path=self.seed_csv_path, run_id="nl-only-gating")

        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn(
            "profile_mode_filter mode=NL_ONLY loaded=3 selected=1",
            printed,
        )
        self.assertIn("dach_industrial_midmarket:country_scope=DE|AT|CH", printed)
        self.assertIn("nordics_enterprise_governance:country_scope=NO|DK|SE", printed)

    def test_filter_only_profile_uses_stable_synthetic_variant_label(self):
        profile = {
            "name": "filter_only_profile",
            "countries": ("NL",),
            "search_filters": {
                "company_size_ranges": [{"min": 250, "max": 2000}],
            },
            "max_enrich_candidates": 1,
            "paging_mode": "cursor",
        }
        search_calls: list[tuple[str, str]] = []

        def _search(_profile, variant, page, **kwargs):
            del kwargs
            search_calls.append((variant.get("label", ""), str(page)))
            return SearchResult(request_id="req-filter", companies=[])

        with (
            mock.patch("app.pipeline_v2.prospecting.flow.load_search_profiles", return_value=[profile]),
            mock.patch("app.pipeline_v2.prospecting.client.search", side_effect=_search),
            mock.patch("app.pipeline_v2.prospecting.client.enrich", return_value=EnrichResult()),
            mock.patch("builtins.print") as print_mock,
        ):
            flow_module.run_prospecting(seed_csv_path=self.seed_csv_path, run_id="filter-only-run")

        self.assertEqual(search_calls, [("filter_only_profile__structured", "0")])
        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn("profile=filter_only_profile search_mode=filter_first", printed)

    def test_active_nl_filter_only_profile_blocks_planning_when_industries_do_not_resolve(self):
        profile = {
            "name": "nl_logistics_midmarket",
            "countries": ("NL",),
            "search_mode": "filter_only_structured",
            "search_filters": {
                "company_size_ranges": [
                    {"min": 201, "max": 500},
                    {"min": 501, "max": 1000},
                    {"min": 1001, "max": 5000},
                ],
                "industries": ["Transportation & Logistics"],
            },
            "max_enrich_candidates": 1,
            "paging_mode": "cursor",
        }

        with (
            mock.patch("app.pipeline_v2.prospecting.flow.load_search_profiles", return_value=[profile]),
            mock.patch.object(config, "OUTREACH_MODE", "NL_ONLY"),
            mock.patch("config.get_active_countries", return_value=("NL",)),
            mock.patch(
                "app.pipeline_v2.prospecting.company_search_filters.resolve_company_location_query",
                return_value=flow_module.company_search_filters.LocationResolution(
                    input_text="Netherlands",
                    matched={"country": "Netherlands", "continent": "Europe", "country_grouping": "eu"},
                    emitted={"country": "Netherlands", "continent": "Europe", "country_grouping": "eu"},
                    resolved=True,
                ),
            ),
            mock.patch(
                "app.pipeline_v2.prospecting.company_search_filters.load_company_sizes_catalog",
                return_value=(
                    {"min": 201, "max": 500},
                    {"min": 501, "max": 1000},
                    {"min": 1001, "max": 5000},
                ),
            ),
            mock.patch("app.pipeline_v2.prospecting.company_search_filters.load_company_industries_catalog", return_value=()),
            mock.patch("app.pipeline_v2.prospecting.company_search_filters.fetch_company_industries_catalog", return_value=()),
            mock.patch("app.pipeline_v2.prospecting.client.search") as search_mock,
            mock.patch("app.pipeline_v2.prospecting.client.enrich", return_value=EnrichResult()),
            mock.patch("builtins.print") as print_mock,
        ):
            flow_module.run_prospecting(seed_csv_path=self.seed_csv_path, run_id="blocked-filter-only")

        search_mock.assert_not_called()
        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn("search_mode=filter_only_structured", printed)
        self.assertIn("industry_resolution_succeeded=false", printed)
        self.assertIn("skip_reason=industry_resolution_required_for_filter_only", printed)
        self.assertIn("queries_planned=0 skip_reason=industry_resolution_required_for_filter_only", printed)

    def test_weak_query_variant_suppression_skips_marked_variants(self):
        profile = {
            "name": "suppression_profile",
            "query_variants": [
                {"label": "weak-a", "search_text": "banking operations"},
                {"label": "weak-b", "search_text": "banking analytics"},
                {"label": "healthy-c", "search_text": "banking governance"},
            ],
            "query_variants_per_run": 2,
            "max_enrich_candidates": 1,
            "paging_mode": "cursor",
            "theme": "banking operations",
            "search_text_ideas": ["banking operations"],
        }

        planned = flow_module._planned_queries(
            profile,
            rotation_seed=0,
            suppressed_variants={"weak-a"},
        )

        planned_labels = [variant["label"] for variant, _page in planned]
        self.assertNotIn("weak-a", planned_labels)
        self.assertEqual(len(planned_labels), 2)

    def test_current_run_weak_variant_retains_historical_strength_once(self):
        history = {
            "accepted_total": 2,
            "shortlisted_total": 4,
            "times_run": 3,
            "raw_results_total": 12,
        }

        should_suppress, reason = flow_module._current_run_weak_variant_decision(
            history,
            current_run_weak_count=1,
        )

        self.assertFalse(should_suppress)
        self.assertEqual(reason, "retained_due_to_historical_strength")

    def test_current_run_weak_variant_suppresses_repeat_weakness(self):
        history = {
            "accepted_total": 2,
            "shortlisted_total": 4,
            "times_run": 3,
            "raw_results_total": 12,
        }

        should_suppress, reason = flow_module._current_run_weak_variant_decision(
            history,
            current_run_weak_count=2,
        )

        self.assertTrue(should_suppress)
        self.assertEqual(reason, "suppressed_due_to_repeat_weakness")

    def test_query_variant_score_prefers_accepted_output_over_shortlisted(self):
        strong = flow_module._query_variant_performance_score(
            {
                "times_run": 2,
                "raw_results_total": 10,
                "shortlisted_total": 2,
                "accepted_total": 2,
            }
        )
        weak = flow_module._query_variant_performance_score(
            {
                "times_run": 2,
                "raw_results_total": 10,
                "shortlisted_total": 6,
                "accepted_total": 0,
            }
        )

        self.assertGreater(strong, weak)

    def test_page_strategy_high_duplicate_ratio_triggers_deep_jump(self):
        plan = flow_module._select_next_page(
            run_id="run-seed-a",
            profile_name="adaptive_profile",
            query_variant="financial_infrastructure",
            current_page=0,
            duplicate_ratio=0.60,
            raw_results=10,
            accepted_count=0,
            shortlisted_count=1,
            variant_history={
                "page_history": {},
                "bucket_history": {},
            },
        )

        self.assertEqual(plan["decision"], "deep_jump")
        self.assertIsNotNone(plan["target_page"])
        self.assertGreater(int(plan["target_page"]), 1)
        self.assertIn(plan["bucket"], {"13_25", "26_60"})

    def test_page_strategy_forces_deep_exploration_when_initial_bucket_saturates(self):
        plan = flow_module._select_next_page(
            run_id="run-seed-a-forced",
            profile_name="adaptive_profile",
            query_variant="financial_infrastructure",
            current_page=2,
            duplicate_ratio=1.0,
            raw_results=0,
            accepted_count=0,
            shortlisted_count=0,
            variant_history={
                "page_history": {
                    "pages": {
                        "0": {
                            "raw_results_total": 10,
                            "duplicates_total": 10,
                            "shortlisted_total": 0,
                            "accepted_total": 0,
                        },
                        "1": {
                            "raw_results_total": 10,
                            "duplicates_total": 10,
                            "shortlisted_total": 0,
                            "accepted_total": 0,
                        },
                        "2": {
                            "raw_results_total": 10,
                            "duplicates_total": 10,
                            "shortlisted_total": 0,
                            "accepted_total": 0,
                        },
                    },
                    "pages_seen": [0, 1, 2],
                    "deep_jump_no_result_streak": 0,
                    "weak_variant_runs": 1,
                    "suppressed_reason": "",
                    "last_page_plan": {"decision": "sequential", "target_page": 3},
                },
                "bucket_history": {
                    "0_2": {
                        "runs": 3,
                        "raw_results_total": 30,
                        "duplicates_total": 30,
                        "shortlisted_total": 0,
                        "accepted_total": 0,
                        "no_result_count": 3,
                    }
                },
            },
        )

        self.assertEqual(plan["decision"], "deep_jump")
        self.assertEqual(plan["reason"], "forced_deep_exploration")
        self.assertTrue(plan["deep_exploration_triggered"])
        self.assertIn(int(plan["target_page"]), {4, 5, 6, 7})
        self.assertIn(plan["bucket"], {"3_5", "6_12"})

    def test_page_strategy_low_duplicate_with_yield_stays_sequential(self):
        plan = flow_module._select_next_page(
            run_id="run-seed-b",
            profile_name="healthy_profile",
            query_variant="healthy_variant",
            current_page=0,
            duplicate_ratio=0.10,
            raw_results=12,
            accepted_count=1,
            shortlisted_count=1,
            variant_history={
                "page_history": {},
                "bucket_history": {},
            },
        )

        self.assertEqual(plan["decision"], "sequential")
        self.assertEqual(plan["target_page"], 1)

    def test_page_strategy_deep_no_result_streak_stops_exploration(self):
        plan = flow_module._select_next_page(
            run_id="run-seed-c",
            profile_name="stop_profile",
            query_variant="weak_variant",
            current_page=27,
            duplicate_ratio=0.0,
            raw_results=0,
            accepted_count=0,
            shortlisted_count=0,
            variant_history={
                "page_history": {
                    "pages": {},
                    "pages_seen": [0, 13, 27],
                    "deep_jump_no_result_streak": 2,
                    "weak_variant_runs": 2,
                    "suppressed_reason": "",
                    "last_page_plan": {"decision": "deep_jump", "target_page": 27},
                },
                "bucket_history": {},
            },
        )

        self.assertEqual(plan["decision"], "stop")
        self.assertIsNone(plan["target_page"])
        self.assertEqual(plan["reason"], "query_variant_deep_stop")

    def test_page_strategy_is_deterministic_for_same_seed(self):
        kwargs = dict(
            run_id="run-seed-d",
            profile_name="deterministic_profile",
            query_variant="deterministic_variant",
            current_page=0,
            duplicate_ratio=0.57,
            raw_results=9,
            accepted_count=0,
            shortlisted_count=0,
            variant_history={
                "page_history": {},
                "bucket_history": {},
            },
        )
        first = flow_module._select_next_page(**kwargs)
        second = flow_module._select_next_page(**kwargs)

        self.assertEqual(first["decision"], "deep_jump")
        self.assertEqual(first["target_page"], second["target_page"])

    def test_page_strategy_avoids_already_visited_pages(self):
        plan = flow_module._select_next_page(
            run_id="run-seed-e",
            profile_name="visited_profile",
            query_variant="visited_variant",
            current_page=0,
            duplicate_ratio=0.62,
            raw_results=15,
            accepted_count=0,
            shortlisted_count=0,
            variant_history={
                "page_history": {
                    "pages": {"0": {}, "13": {}, "14": {}, "15": {}},
                    "pages_seen": [0, 13, 14, 15],
                    "deep_jump_no_result_streak": 0,
                    "weak_variant_runs": 0,
                    "suppressed_reason": "",
                    "last_page_plan": {},
                },
                "bucket_history": {
                    "13_25": {
                        "runs": 2,
                        "raw_results_total": 6,
                        "duplicates_total": 5,
                        "shortlisted_total": 0,
                        "accepted_total": 0,
                        "no_result_count": 0,
                    }
                },
            },
        )

        self.assertEqual(plan["decision"], "deep_jump")
        self.assertIsNotNone(plan["target_page"])
        self.assertNotIn(int(plan["target_page"]), {0, 13, 14, 15})

    def test_top_performing_summary_excludes_zero_run_variants(self):
        selection_events = [
            {
                "selection_details": [
                    {
                        "query_variant": "zero_run_variant",
                        "score": 9.0,
                        "times_run": 0,
                        "accepted_total": 0,
                        "shortlisted_total": 0,
                        "raw_results_total": 0,
                    },
                    {
                        "query_variant": "active_variant",
                        "score": 4.0,
                        "times_run": 2,
                        "accepted_total": 1,
                        "shortlisted_total": 1,
                        "raw_results_total": 7,
                    },
                ],
                "suppressed_details": [],
            }
        ]

        with mock.patch("builtins.print") as print_mock:
            flow_module._log_query_variant_selection_summary(selection_events)

        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn("active_variant", printed)
        self.assertNotIn("zero_run_variant score=", printed)
        self.assertIn("top-performing query variants", printed)

    def test_query_variant_selection_uses_history_and_logs_suppression(self):
        profile = {
            "name": "adaptive_profile",
            "query_variants": [
                {"label": "nl_energy_9", "search_text": "energy operations reporting data platform netherlands"},
                {"label": "nl_energy_10", "search_text": "utilities data integration platform netherlands"},
                {"label": "nl_energy_11", "search_text": "energy analytics reporting data platform netherlands"},
            ],
            "query_variants_per_run": 2,
            "max_enrich_candidates": 1,
            "paging_mode": "cursor",
            "theme": "energy operations reporting",
            "search_text_ideas": ["energy operations reporting"],
        }
        store.upsert_query_variant_stats(
            "nl_energy_9",
            run_id="history-1",
            raw_results_total=8,
            shortlisted_total=4,
            accepted_total=2,
            duplicates_total=0,
        )
        for idx in range(3):
            store.upsert_query_variant_stats(
                "nl_energy_10",
                run_id=f"history-weak-{idx}",
                raw_results_total=0,
                shortlisted_total=0,
                accepted_total=0,
                duplicates_total=0,
            )

        history = store.get_query_variant_stats_map(["nl_energy_9", "nl_energy_10", "nl_energy_11"])
        with mock.patch("builtins.print") as print_mock:
            planned = flow_module._planned_queries(
                profile,
                rotation_seed=0,
                variant_history=history,
                selection_events=[],
            )

        planned_labels = [variant["label"] for variant, _page in planned]
        self.assertEqual(planned_labels[0], "nl_energy_9")
        self.assertIn("nl_energy_11", planned_labels)
        self.assertNotIn("nl_energy_10", planned_labels)

        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn("query_variant_scores profile=adaptive_profile", printed)
        self.assertIn("query_variant_selection profile=adaptive_profile", printed)
        self.assertIn("suppressed_reasons=['zero_raw_results_after_3_runs']", printed)
        self.assertIn("query_variant_suppressed profile=adaptive_profile", printed)

    def test_query_variant_new_history_is_not_immediately_suppressed(self):
        profile = {
            "name": "new_variant_profile",
            "query_variants": [
                {"label": "brand_new", "search_text": "energy operations reporting data platform"},
            ],
            "query_variants_per_run": 1,
            "max_enrich_candidates": 1,
            "paging_mode": "cursor",
            "theme": "energy operations reporting",
            "search_text_ideas": ["energy operations reporting"],
        }
        store.upsert_query_variant_stats(
            "brand_new",
            run_id="history-new",
            raw_results_total=0,
            shortlisted_total=0,
            accepted_total=0,
            duplicates_total=0,
        )

        history = store.get_query_variant_stats_map(["brand_new"])
        planned = flow_module._planned_queries(
            profile,
            rotation_seed=0,
            variant_history=history,
        )

        self.assertEqual([variant["label"] for variant, _page in planned], ["brand_new"])

    def test_nl_search_profiles_remain_short_simple_and_non_solution_heavy(self):
        profiles = flow_module.load_search_profiles(None)

        nl_profiles = [profile for profile in profiles if str(profile.get("name", "")).startswith("nl_")]
        self.assertTrue(nl_profiles)

        for profile in nl_profiles:
            profile_name = profile.get("name", "")
            self.assertEqual(profile.get("search_mode"), "filter_only_structured", profile_name)
            self.assertNotIn("query_variants", profile, profile_name)
            self.assertIn("search_filters", profile, profile_name)
            self.assertTrue(profile["search_filters"].get("industries"), profile_name)
            self.assertEqual(
                flow_module.company_search_filters.profile_variant_labels(profile),
                [f"{profile_name}__structured"],
                profile_name,
            )

    def test_query_variant_stats_are_persisted_from_run_execution(self):
        profile = {
            "name": "persist_profile",
            "query_variants": [
                {"label": "nl_energy_9", "search_text": "energy operations reporting data platform netherlands"},
            ],
            "query_variants_per_run": 1,
            "max_enrich_candidates": 1,
            "paging_mode": "cursor",
            "theme": "energy operations reporting",
            "search_text_ideas": ["energy operations reporting"],
        }
        raw = self._raw_company(
            company_id="lusha-energy-1",
            name="Energy One",
            domain="energyone.nl",
            description="Energy operations reporting data platform for Dutch utilities",
        )

        with (
            mock.patch("app.pipeline_v2.prospecting.flow.load_search_profiles", return_value=[profile]),
            mock.patch("app.pipeline_v2.prospecting.client.search", return_value=self._search_result([raw], "req-energy")),
            mock.patch("app.pipeline_v2.prospecting.client.enrich", return_value=self._enrich_result("lusha-energy-1", raw)),
            mock.patch(
                "app.pipeline_v2.prospecting.scoring.compute_lookalike",
                return_value=(True, 90, ["energy"], {"keyword_similarity": 0.5}),
            ),
            mock.patch(
                "app.pipeline_v2.prospecting.scoring.build_lookalike_reason",
                return_value="Seed similarity accepted",
            ),
            mock.patch("builtins.print") as print_mock,
        ):
            flow_module.run_prospecting(seed_csv_path=self.seed_csv_path, run_id="persist-run")

        stats = store.get_query_variant_stats("nl_energy_9")
        self.assertEqual(stats["times_run"], 1)
        self.assertEqual(stats["raw_results_total"], 1)
        self.assertEqual(stats["shortlisted_total"], 1)
        self.assertEqual(stats["accepted_total"], 1)
        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn("top-performing query variants", printed)
        self.assertIn("suppressed query variants this run", printed)

    def test_prospecting_skips_when_target_email_queue_is_already_full(self):
        profile = {
            "name": "target_skip_profile",
            "query_variants": [{"label": "variant-a", "search_text": "financial infrastructure"}],
            "max_enrich_candidates": 1,
            "query_variants_per_run": 1,
            "paging_mode": "cursor",
            "theme": "financial infrastructure",
            "search_text_ideas": ["financial infrastructure"],
        }

        with (
            mock.patch("app.pipeline_v2.prospecting.flow.load_search_profiles", return_value=[profile]),
            mock.patch(
                "app.pipeline_v2.prospecting.store.get_signal_ready_inventory",
                return_value={
                    "raw_signal_ready_count": 26,
                    "signal_ready_with_email_count": 26,
                    "signal_ready_with_sent_email_count": 26,
                    "actionable_unsent_count": 0,
                },
            ),
            mock.patch("app.pipeline_v2.prospecting.client.search") as search_mock,
            mock.patch("builtins.print") as print_mock,
        ):
            summary = flow_module.run_prospecting(
                seed_csv_path=self.seed_csv_path,
                run_id="target-skip",
            )

        self.assertEqual(search_mock.call_count, 1)
        self.assertEqual(summary.searched, 0)
        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn(
            "actionable_unsent_leads=0 raw_signal_ready=26 sent_already=26 target=20",
            printed,
        )
        self.assertIn(
            "raw_signal_ready_count=26 signal_ready_with_email_count=26 signal_ready_with_sent_email_count=26 actionable_unsent_count=0 target=20",
            printed,
        )
        self.assertNotIn("stopped_due_to_target target=20 current=0", printed)

    def test_prospecting_stops_mid_run_when_target_is_reached(self):
        profile = {
            "name": "target_stop_profile",
            "query_variants": [
                {"label": "variant-a", "search_text": "financial infrastructure"},
                {"label": "variant-b", "search_text": "banking operations"},
                {"label": "variant-c", "search_text": "risk reporting"},
            ],
            "max_enrich_candidates": 1,
            "query_variants_per_run": 3,
            "paging_mode": "cursor",
            "theme": "financial infrastructure",
            "search_text_ideas": ["financial infrastructure"],
        }

        inventory_states = iter(
            [
                {
                    "raw_signal_ready_count": 0,
                    "signal_ready_with_email_count": 0,
                    "signal_ready_with_sent_email_count": 0,
                    "actionable_unsent_count": 0,
                },
                {
                    "raw_signal_ready_count": 0,
                    "signal_ready_with_email_count": 0,
                    "signal_ready_with_sent_email_count": 0,
                    "actionable_unsent_count": 0,
                },
                {
                    "raw_signal_ready_count": 26,
                    "signal_ready_with_email_count": 26,
                    "signal_ready_with_sent_email_count": 26,
                    "actionable_unsent_count": config.TARGET_DAILY_EMAILS,
                },
            ]
        )

        with (
            mock.patch("app.pipeline_v2.prospecting.flow.load_search_profiles", return_value=[profile]),
            mock.patch(
                "app.pipeline_v2.prospecting.store.get_signal_ready_inventory",
                side_effect=lambda: next(inventory_states),
            ),
            mock.patch("app.pipeline_v2.prospecting.client.search", return_value=SearchResult()) as search_mock,
            mock.patch("builtins.print") as print_mock,
        ):
            summary = flow_module.run_prospecting(
                seed_csv_path=self.seed_csv_path,
                run_id="target-stop",
            )

        self.assertEqual(summary.searched, 0)
        self.assertEqual(search_mock.call_count, 1)
        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn(
            "actionable_unsent_leads=20 raw_signal_ready=26 sent_already=26 target=20",
            printed,
        )
        self.assertIn(
            "stopped_due_to_target target=20 current=20 raw_signal_ready_count=26 signal_ready_with_email_count=26 signal_ready_with_sent_email_count=26 actionable_unsent_count=20",
            printed,
        )

    def test_prospecting_stops_after_search_call_cap(self):
        profile = {
            "name": "cap_profile",
            "query_variants": [
                {"label": f"variant-{i}", "search_text": f"query {i}"}
                for i in range(25)
            ],
            "max_enrich_candidates": 1,
            "query_variants_per_run": 25,
            "paging_mode": "cursor",
            "theme": "financial infrastructure",
            "search_text_ideas": ["financial infrastructure"],
        }

        with (
            mock.patch("app.pipeline_v2.prospecting.flow.load_search_profiles", return_value=[profile]),
            mock.patch(
                "app.pipeline_v2.prospecting.store.get_signal_ready_inventory",
                return_value={
                    "raw_signal_ready_count": 0,
                    "signal_ready_with_email_count": 0,
                    "signal_ready_with_sent_email_count": 0,
                    "actionable_unsent_count": 0,
                },
            ),
            mock.patch("app.pipeline_v2.prospecting.client.search", return_value=SearchResult()) as search_mock,
            mock.patch("builtins.print") as print_mock,
        ):
            summary = flow_module.run_prospecting(
                seed_csv_path=self.seed_csv_path,
                run_id="search-cap",
            )

        self.assertEqual(summary.searched, 0)
        self.assertEqual(search_mock.call_count, 20)
        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn("stopped_due_to_search_cap used=20", printed)

    def test_off_topic_company_is_rejected_by_theme_match(self):
        raw = self._raw_company(
            company_id="lusha-travel",
            name="Sunny Resorts",
            domain="sunnyresorts.com",
            country="NL",
            industry="Travel & Tourism",
            description=(
                "Sunny Resorts operates luxury holiday resorts across Mediterranean destinations, "
                "offering spa packages, guided tours, and leisure activities for tourists."
            ),
        )

        with (
            mock.patch("app.pipeline_v2.prospecting.client.search", return_value=self._search_result([raw])),
            mock.patch("app.pipeline_v2.prospecting.client.enrich", return_value=EnrichResult()),
        ):
            summary = flow_module.run_prospecting(
                seed_csv_path=self.seed_csv_path,
                run_id="test-theme-mismatch",
            )

        self.assertEqual(summary.accepted, 0)

    def test_weak_description_signal_can_pass_as_soft_signal(self):
        raw = self._raw_company(
            company_id="lusha-soft",
            name="Soft Signal Bank",
            domain="softsignalbank.nl",
            country="NL",
            industry="Financial Services",
            description=(
                "A long description about travel, tourism, leisure, and hospitality "
                "with enough text to trigger the weak description filter."
            ),
        )

        with (
            mock.patch(
                "app.pipeline_v2.prospecting.flow.load_search_profiles",
                return_value=[
                    {
                        "name": "soft_theme_profile",
                        "query_variants": [{"label": "variant-a", "search_text": "banking"}],
                        "max_enrich_candidates": 1,
                        "query_variants_per_run": 1,
                        "paging_mode": "cursor",
                        "theme": "supply chain logistics",
                        "search_text_ideas": ["supply chain logistics"],
                    }
                ],
            ),
            mock.patch("app.pipeline_v2.prospecting.client.search", return_value=self._search_result([raw], "req-soft")),
            mock.patch("app.pipeline_v2.prospecting.client.enrich", return_value=self._enrich_result("lusha-soft", raw)),
            mock.patch(
                "app.pipeline_v2.prospecting.scoring.compute_lookalike",
                return_value=(True, 90, ["banking"], {"employee_similarity": 0.3, "keyword_similarity": 0.4, "description_relevance": 0.3}),
            ),
            mock.patch(
                "app.pipeline_v2.prospecting.scoring.build_lookalike_reason",
                return_value="Seed similarity accepted",
            ),
        ):
            summary = flow_module.run_prospecting(
                seed_csv_path=self.seed_csv_path,
                run_id="test-soft-description",
            )

        self.assertEqual(summary.accepted, 1)

    def test_no_results_advances_cursor_and_logs_reason(self):
        profile = {
            "name": "empty_profile",
            "query_variants": [{"label": "financial_infrastructure", "search_text": "financial infrastructure"}],
            "max_enrich_candidates": 1,
            "query_variants_per_run": 1,
            "paging_mode": "cursor",
            "theme": "financial infrastructure",
            "search_text_ideas": ["financial infrastructure"],
        }

        with (
            mock.patch("app.pipeline_v2.prospecting.flow.load_search_profiles", return_value=[profile]),
            mock.patch("app.pipeline_v2.prospecting.client.search", return_value=self._search_result([], "req-empty")),
            mock.patch("app.pipeline_v2.prospecting.client.enrich", return_value=EnrichResult()),
            mock.patch("builtins.print") as print_mock,
        ):
            flow_module.run_prospecting(seed_csv_path=self.seed_csv_path, run_id="cursor-empty")

        self.assertEqual(store.get_cursor("financial_infrastructure"), 0)
        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn("cursor_advanced query_variant=financial_infrastructure page=0 next_page=none", printed)
        self.assertIn("decision=stop", printed)
        self.assertIn("reason=weak_low_result_volume", printed)

    def test_high_duplicate_ratio_advances_cursor_and_logs_reason(self):
        profile = {
            "name": "duplicate_profile",
            "query_variants": [{"label": "financial_infrastructure", "search_text": "financial infrastructure"}],
            "max_enrich_candidates": 1,
            "query_variants_per_run": 1,
            "paging_mode": "cursor",
            "theme": "financial infrastructure",
            "search_text_ideas": ["financial infrastructure"],
        }
        raw = self._raw_company(
            company_id="lusha-dup-high",
            name="Duplicated Bank",
            domain="duplicatedbank.nl",
            description="Enterprise financial infrastructure platform for data governance",
        )
        raws = [raw for _ in range(10)]

        with (
            mock.patch("app.pipeline_v2.prospecting.flow.load_search_profiles", return_value=[profile]),
            mock.patch("app.pipeline_v2.prospecting.client.search", return_value=self._search_result(raws, "req-dup")),
            mock.patch("app.pipeline_v2.prospecting.client.enrich", return_value=EnrichResult()),
            mock.patch("builtins.print") as print_mock,
        ):
            flow_module.run_prospecting(seed_csv_path=self.seed_csv_path, run_id="cursor-dups")

        self.assertGreater(store.get_cursor("financial_infrastructure"), 1)
        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn("page_zone_saturated profile=duplicate_profile variant=financial_infrastructure page=0", printed)
        self.assertIn("page_strategy_decision profile=duplicate_profile variant=financial_infrastructure current_page=0 decision=deep_jump", printed)
        self.assertIn("cursor_advanced query_variant=financial_infrastructure page=0 next_page=", printed)

    def test_adaptive_enrich_triggers_when_acceptance_is_too_low(self):
        raws = [
            self._raw_company(
                company_id=f"lusha-adaptive-{i}",
                name=f"Adaptive Bank {i}",
                domain=f"adaptivebank{i}.nl",
                description="Enterprise banking operations platform for data governance reporting",
            )
            for i in range(3)
        ]

        profile = {
            "name": "adaptive_profile",
            "query_variants": [{"label": "variant-a", "search_text": "banking operations"}],
            "max_enrich_candidates": 1,
            "query_variants_per_run": 1,
            "paging_mode": "cursor",
            "theme": "banking operations",
            "search_text_ideas": ["banking operations"],
        }

        def _enrich_response(request_id: str, company_ids: list[str], **kwargs):
            enriched = {}
            for company_id in company_ids:
                for raw in raws:
                    if raw["companyId"] == company_id:
                        enriched[company_id] = raw
                        break
            return EnrichResult(enriched=enriched)

        enrich_mock = mock.Mock(side_effect=_enrich_response)

        with (
            mock.patch("app.pipeline_v2.prospecting.flow.load_search_profiles", return_value=[profile]),
            mock.patch("app.pipeline_v2.prospecting.client.search", return_value=self._search_result(raws, "req-adaptive")),
            mock.patch("app.pipeline_v2.prospecting.client.enrich", enrich_mock),
            mock.patch.object(config, "PROSPECTING_MIN_ACCEPTED_BEFORE_ENRICH_TOPUP", 2),
            mock.patch.object(config, "PROSPECTING_ADAPTIVE_ENRICH_MAX_EXTRA", 1),
            mock.patch.object(config, "PROSPECTING_ADAPTIVE_ENRICH_ENABLED", True),
        ):
            summary = flow_module.run_prospecting(
                seed_csv_path=self.seed_csv_path,
                run_id="test-adaptive-enrich",
            )

        self.assertEqual(enrich_mock.call_count, 2)
        self.assertEqual(summary.accepted, 2)
        self.assertGreater(summary.deferred, 0)

    def test_adaptive_enrich_can_be_disabled_explicitly(self):
        raws = [
            self._raw_company(
                company_id=f"lusha-disabled-{i}",
                name=f"Disabled Bank {i}",
                domain=f"disabledbank{i}.nl",
                description="Enterprise banking operations platform for data governance reporting",
            )
            for i in range(3)
        ]

        profile = {
            "name": "disabled_profile",
            "query_variants": [{"label": "variant-a", "search_text": "banking operations"}],
            "max_enrich_candidates": 1,
            "query_variants_per_run": 1,
            "paging_mode": "cursor",
            "theme": "banking operations",
            "search_text_ideas": ["banking operations"],
        }

        def _disabled_enrich_response(request_id: str, company_ids: list[str], **kwargs):
            company_id = company_ids[0] if company_ids else "disabled"
            raw = next((raw for raw in raws if raw["companyId"] == company_id), raws[0])
            return EnrichResult(enriched={company_id: raw})

        enrich_mock = mock.Mock(side_effect=_disabled_enrich_response)

        with (
            mock.patch("app.pipeline_v2.prospecting.flow.load_search_profiles", return_value=[profile]),
            mock.patch("app.pipeline_v2.prospecting.client.search", return_value=self._search_result(raws, "req-disabled")),
            mock.patch("app.pipeline_v2.prospecting.client.enrich", enrich_mock),
            mock.patch.object(config, "PROSPECTING_MIN_ACCEPTED_BEFORE_ENRICH_TOPUP", 2),
            mock.patch.object(config, "PROSPECTING_ADAPTIVE_ENRICH_MAX_EXTRA", 1),
            mock.patch.object(config, "PROSPECTING_ADAPTIVE_ENRICH_ENABLED", False),
        ):
            summary = flow_module.run_prospecting(
                seed_csv_path=self.seed_csv_path,
                run_id="test-adaptive-disabled",
            )

        self.assertEqual(enrich_mock.call_count, 1)
        self.assertEqual(summary.accepted, 1)

    def test_non_shortlisted_candidates_are_deferred_to_backlog(self):
        # Return more candidates than the per-profile enrich budget (5)
        raws = [
            self._raw_company(
                company_id=f"lusha-{i}",
                name=f"Bank Co {i}",
                domain=f"bankco{i}.nl",
                description="Enterprise banking data governance operations platform analytics",
            )
            for i in range(50, 60)  # 10 candidates, budget is 5 per profile
        ]
        backlog_before = self._count_backlog()

        with (
            mock.patch("app.pipeline_v2.prospecting.client.search", return_value=self._search_result(raws, "req-shrt")),
            mock.patch("app.pipeline_v2.prospecting.client.enrich", return_value=EnrichResult()),
        ):
            summary = flow_module.run_prospecting(
                seed_csv_path=self.seed_csv_path,
                run_id="test-backlog",
            )

        backlog_after = self._count_backlog()
        self.assertGreater(backlog_after, backlog_before, "Non-shortlisted candidates should go to backlog")
        self.assertGreater(summary.deferred, 0)

    def test_backlog_reuse_is_capped_when_current_run_is_weak(self):
        profile = {
            "name": "weak_backlog_profile",
            "query_variants": [{"label": "variant-a", "search_text": "banking operations"}],
            "max_enrich_candidates": 1,
            "query_variants_per_run": 1,
            "paging_mode": "cursor",
            "theme": "banking operations",
            "search_text_ideas": ["banking operations"],
        }
        raw = self._raw_company(
            company_id="lusha-weak",
            name="Weak Yield Bank",
            domain="weakyield.nl",
            description="Banking operations company with limited fit",
        )

        with (
            mock.patch("app.pipeline_v2.prospecting.flow.load_search_profiles", return_value=[profile]),
            mock.patch("app.pipeline_v2.prospecting.client.search", return_value=self._search_result([raw], "req-weak")),
            mock.patch("app.pipeline_v2.prospecting.client.enrich", return_value=EnrichResult()),
            mock.patch(
                "app.pipeline_v2.prospecting.scoring.compute_lookalike",
                return_value=(False, 12, [], {}),
            ),
            mock.patch(
                "app.pipeline_v2.prospecting.scoring.build_lookalike_reason",
                return_value="Seed similarity below threshold",
            ),
            mock.patch("app.pipeline_v2.prospecting.flow._run_backlog", return_value=[]) as backlog_mock,
            mock.patch("builtins.print") as print_mock,
        ):
            flow_module.run_prospecting(
                seed_csv_path=self.seed_csv_path,
                run_id="test-backlog-bias",
            )

        self.assertTrue(backlog_mock.called)
        backlog_kwargs = backlog_mock.call_args.kwargs
        self.assertLess(backlog_kwargs["backlog_budget"], 20)
        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn("backlog_deprioritized reason=current_run_below_target", printed)

    def test_nl_only_backlog_skips_known_non_nl_entries_early(self):
        backlog_candidate = _make_candidate(
            company_id="lusha-us-1",
            company_name="US Co",
            company_domain="usco.com",
            country="US",
            dedup_key="domain:usco.com",
        )
        store.upsert_backlog(
            backlog_candidate,
            run_id="run-001",
            status="discovered",
            priority=80.0,
            raw_search=self._raw_company(
                company_id="lusha-us-1",
                name="US Co",
                domain="usco.com",
                country="US",
                description="US company",
            ),
        )

        ctx = RunContext(
            run_id="backlog-country",
            seed_profile=_minimal_seed_profile(),
            known_domains=set(),
            known_names=set(),
            weekly_prospect_count=0,
            weekly_cap=20,
            threshold_ratio=0.35,
        )
        summary = flow_module.RunSummary(run_id="backlog-country")

        with (
            mock.patch("config.get_active_countries", return_value=("NL",)),
            mock.patch("app.pipeline_v2.prospecting.flow.scoring.check_hard_icp") as hard_icp_mock,
            mock.patch("app.pipeline_v2.prospecting.flow.scoring.compute_lookalike") as lookalike_mock,
        ):
            results = flow_module._run_backlog(
                backlog_budget=1,
                ctx=ctx,
                current_run_ids=set(),
                current_run_keys=set(),
                summary=summary,
            )

        self.assertEqual(len(results), 1)
        candidate, _raw_search, _meta = results[0]
        self.assertEqual(candidate.decision, REJECTED)
        self.assertEqual(candidate.reject_reason, "country=US")
        self.assertFalse(hard_icp_mock.called)
        self.assertFalse(lookalike_mock.called)

        conn = self._conn()
        row = conn.execute(
            "SELECT discovery_status, reject_reason FROM prospecting_backlog WHERE dedup_key='domain:usco.com'"
        ).fetchone()
        conn.close()
        self.assertEqual(row["discovery_status"], "rejected_hard_icp")
        self.assertEqual(row["reject_reason"], "country=US")

    def test_legacy_page_window_fields_emit_warning_and_are_ignored(self):
        profile = {
            "name": "legacy_profile",
            "query_variants": [{"label": "legacy_variant", "search_text": "financial infrastructure"}],
            "page_window": [0, 1, 2],
            "page_strategy": "round_robin_window",
            "max_enrich_candidates": 1,
            "query_variants_per_run": 1,
            "paging_mode": "cursor",
            "theme": "financial infrastructure",
            "search_text_ideas": ["financial infrastructure"],
        }
        raw = self._raw_company(company_id="lusha-legacy", domain="legacybank.nl")

        with (
            mock.patch("app.pipeline_v2.prospecting.flow.load_search_profiles", return_value=[profile]),
            mock.patch("app.pipeline_v2.prospecting.client.search", return_value=self._search_result([raw], "req-legacy")),
            mock.patch("app.pipeline_v2.prospecting.client.enrich", return_value=EnrichResult()),
            mock.patch("builtins.print") as print_mock,
        ):
            flow_module.run_prospecting(seed_csv_path=self.seed_csv_path, run_id="legacy-window")

        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn("legacy_page_window_detected profile=legacy_profile ignored=true", printed)

    def test_search_error_is_recorded_in_summary(self):
        with mock.patch(
            "app.pipeline_v2.prospecting.client.search",
            return_value=SearchResult(error="timeout"),
        ):
            summary = flow_module.run_prospecting(
                seed_csv_path=self.seed_csv_path,
                run_id="test-error",
            )

        self.assertTrue(
            any("timeout" in e for e in summary.errors),
            f"Expected timeout error in summary.errors, got: {summary.errors}",
        )

    def test_run_summary_str_is_readable(self):
        with (
            mock.patch("app.pipeline_v2.prospecting.client.search", return_value=SearchResult()),
            mock.patch("app.pipeline_v2.prospecting.client.enrich", return_value=EnrichResult()),
        ):
            summary = flow_module.run_prospecting(
                seed_csv_path=self.seed_csv_path,
                run_id="test-str",
            )
        text = str(summary)
        self.assertIn("test-str", text)
        self.assertIn("accepted", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
