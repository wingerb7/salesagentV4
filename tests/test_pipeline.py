"""
SalesAgent V4 — Pipeline Test Suite

Offline integration tests for the core pipeline flow.
External APIs (Lusha/Anthropic/Slack/SMTP) are mocked.

Usage:
  python3 tests/test_pipeline.py
"""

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
import app.core.database as db
import app.agents.personalization_agent as personalization_module
import app.agents.orchestration_agent as orchestration_module
import mailing.email_sender as email_sender_module
import app.modules.dormant_scanner as dormant_scanner_module
import app.workflows.company_gate.discovery_gate as company_detection_module
import app.workflows.contact_discovery.discovery as contact_discovery_module
import app.workflows.email_generation.diagnostics as email_generation_diagnostics
import app.workflows.lead_qualification.qualification as qualification_module
import app.workflows.signal_discovery.discovery as signal_discovery_module
from monitoring.cost_tracker import ResourceDecision

from app.core.database import (
    backfill_company_classification_fields,
    get_connection,
    add_company,
    add_signal,
    add_lead,
)
from app.domain.companies import signal_gate
from app.domain.leads import reuse as lead_reuse
from app.domain.leads import repair as lead_repair
from app.domain.companies.lusha_metadata import enrich_company_from_lusha
from app.domain.leads.contact_selection import ContactSelectionResult
from app.workflows.email_generation.generation_orchestrator import EmailGenerationOutcome
from app.agents.personalization_agent import PersonalizationAgent
from app.agents.orchestration_agent import OrchestrationAgent
from app.modules.dormant_scanner import DormantScanner
from app.workflows.company_gate.discovery_gate import CompanyDetectionAgent
from app.workflows.contact_discovery.discovery import ContactDiscoveryAgent
from app.workflows.lead_qualification.qualification import QualificationAgent
from app.workflows.signal_discovery.discovery import SignalDiscoveryAgent


class PipelineTests(unittest.TestCase):
    """Core pipeline integration tests on isolated sqlite DB."""

    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="salesagent_v4_tests_")
        cls.test_db_path = os.path.join(cls._tmpdir.name, "test_salesagent_v4.db")

        cls._db_modules = [
            config,
            db,
            signal_discovery_module,
            company_detection_module,
            contact_discovery_module,
            qualification_module,
            personalization_module,
            orchestration_module,
            dormant_scanner_module,
        ]
        cls._original_db_paths = {
            module.__name__: getattr(module, "DB_PATH", None) for module in cls._db_modules
        }

        for module in cls._db_modules:
            if hasattr(module, "DB_PATH"):
                setattr(module, "DB_PATH", cls.test_db_path)

    @classmethod
    def tearDownClass(cls):
        for module in cls._db_modules:
            original = cls._original_db_paths.get(module.__name__)
            if hasattr(module, "DB_PATH") and original:
                setattr(module, "DB_PATH", original)
        cls._tmpdir.cleanup()

    def setUp(self):
        if os.path.exists(self.test_db_path):
            os.remove(self.test_db_path)
        db.init_database()

    def _count(self, table: str, where: str = "", params: tuple = ()) -> int:
        conn = get_connection()
        cursor = conn.cursor()
        query = f"SELECT COUNT(*) FROM {table}"
        if where:
            query += f" WHERE {where}"
        cursor.execute(query, params)
        count = cursor.fetchone()[0]
        conn.close()
        return count

    # ------------------------------------------------------------------ helpers

    _SEED_CSV_FIELDS = [
        "Company Name",
        "Company Domain",
        "Company Description",
        "Company Number of Employees",
        "Company Main Industry",
        "Company Country ISO",
    ]

    def _write_seed_csv(self, filename: str, rows: list[dict]) -> str:
        """Write seed rows using the standard Lusha-style headers and return the path."""
        path = os.path.join(self._tmpdir.name, filename)
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=self._SEED_CSV_FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        return path

    def _single_seed_row(
        self,
        filename: str,
        *,
        name: str = "Seed One",
        domain: str = "seed-one.example.com",
        description: str = "Data governance and analytics execution for reporting consistency.",
        employees: str = "500-1000",
        industry: str = "Financial Services",
        country: str = "NL",
    ) -> str:
        """Write a single standard seed row and return the CSV path."""
        return self._write_seed_csv(filename, [{
            "Company Name": name,
            "Company Domain": domain,
            "Company Description": description,
            "Company Number of Employees": employees,
            "Company Main Industry": industry,
            "Company Country ISO": country,
        }])

    def _make_generation_outcome(
        self,
        *,
        lead_id: int,
        company_id: int,
        company_name: str,
        signal_type: str,
        activation_mode: str = "signal_based",
        signal_source: str = "signal",
        quality_status: str = "passed",
        generation_path: str = "signal_path",
        failure_reason: str = "",
        generation_completed: bool = True,
        generation_attempted: bool = True,
    ) -> EmailGenerationOutcome:
        email_data = None
        if quality_status == "passed":
            email_data = {
                "subject": f"Quick idea for {company_name}",
                "body": "Hi there, we have a practical idea for your team.",
                "signal_type": signal_type,
                "tier": 2,
                "generation_path": generation_path,
            }

        return EmailGenerationOutcome(
            lead_id=lead_id,
            company_id=company_id,
            company_name=company_name,
            activation_mode=activation_mode,
            signal_source=signal_source,
            signal_type=signal_type,
            generation_attempted=generation_attempted,
            generation_completed=generation_completed,
            generation_blocked_budget=failure_reason == "budget_exceeded",
            generation_blocked_missing_data=failure_reason == "missing_context",
            generation_blocked_api_cap=failure_reason == "anthropic_cap_reached",
            generation_blocked_quality=quality_status == "failed",
            quality_status=quality_status,
            failure_reason=failure_reason,
            generation_path=generation_path,
            tier=2,
            email_data=email_data,
        )

    def test_database_schema(self):
        required_tables = {
            "companies",
            "signals",
            "leads",
            "emails",
            "events",
            "replies",
            "unsubscribe_log",
            "api_usage",
        }
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
        existing = {row[0] for row in cursor.fetchall()}
        conn.close()
        self.assertTrue(required_tables.issubset(existing))

    def test_signal_discovery(self):
        company_id = add_company(
            domain="tier2-test.com",
            name="Tier2 Test",
            industry="Manufacturing",
            employee_count=800,
            country="NL",
        )
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE companies SET icp_qualified = 1, status = 'qualified', created_at = ? WHERE id = ?",
            ((datetime.now() - timedelta(days=15)).isoformat(), company_id),
        )
        conn.commit()
        conn.close()

        generated = SignalDiscoveryAgent().generate_tier_2_fallback()
        self.assertEqual(generated, 1)
        self.assertEqual(self._count("signals", "signal_type = 'icp_match'"), 1)

    def test_company_alias_matching_avoids_short_domain_false_positives(self):
        aliases_ing = SignalDiscoveryAgent._build_company_aliases("ING", "ing.com")
        aliases_coop = SignalDiscoveryAgent._build_company_aliases("Coop Danmark", "om.coop.dk")
        aliases_van_oord = SignalDiscoveryAgent._build_company_aliases("Van Oord", "www.vanoord.com")

        self.assertTrue(
            SignalDiscoveryAgent._article_mentions_company(
                "ING appoints a new CTO in the Netherlands",
                "",
                aliases_ing,
            )
        )
        self.assertFalse(
            SignalDiscoveryAgent._article_mentions_company(
                "Questions over Goldman Sachs role in Philips Exor deal",
                "DutchNews.nl",
                aliases_ing,
            )
        )
        self.assertTrue(
            SignalDiscoveryAgent._article_mentions_company(
                "Coop Danmark acquires regional logistics partner",
                "",
                aliases_coop,
            )
        )
        self.assertEqual(aliases_van_oord, ("van oord",))
        self.assertFalse(
            SignalDiscoveryAgent._article_mentions_company(
                "McDermott Represents Merck KGaA in its agreement to acquire Exelead",
                "",
                aliases_coop,
            )
        )
        self.assertTrue(
            SignalDiscoveryAgent._article_clearly_mentions_company(
                "Jeroen Sanders benoemd tot Chief Transformation Officer bij Van Oord - Infrasite",
                "",
                aliases_van_oord,
            )
        )

    def test_google_news_examples_do_not_attach_to_zumtobel(self):
        aliases_zumtobel = SignalDiscoveryAgent._build_company_aliases("Zumtobel Group", "z.lighting")

        self.assertFalse(
            SignalDiscoveryAgent._article_clearly_mentions_company(
                "Jeroen Sanders benoemd tot Chief Transformation Officer bij Van Oord - Infrasite",
                "",
                aliases_zumtobel,
            )
        )
        self.assertFalse(
            SignalDiscoveryAgent._article_clearly_mentions_company(
                "ASML presenteert nieuwe CTO - Beursgorilla.nl",
                "",
                aliases_zumtobel,
            )
        )

    def test_signal_discovery_skips_stale_google_news_articles(self):
        company_id = add_company(
            domain="ing.com",
            name="ING",
            industry="Financial Services",
            employee_count=1000,
            country="NL",
        )
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE companies SET icp_qualified = 1 WHERE id = ?",
            (company_id,),
        )
        conn.commit()
        conn.close()

        stale_entry = {
            "title": "ING presenteert nieuwe CTO in Nederland",
            "summary": "Nederlandse bank ING stelt een nieuwe CTO aan.",
            "link": "https://example.com/ing-cto",
            "published": "Mon, 19 Dec 2022 08:00:00 GMT",
        }

        with mock.patch.object(signal_discovery_module.feedparser, "parse", return_value=mock.Mock(entries=[stale_entry])):
            detected = SignalDiscoveryAgent().scan_google_news()

        self.assertEqual(detected, 0)
        self.assertEqual(self._count("signals"), 0)

    def test_signal_discovery_inspect_lead_signal_link_returns_linked_signal_row(self):
        company_id = add_company(
            domain="inspect-signal-link.com",
            name="Inspect Signal Link",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        signal_id = add_signal(
            company_id=company_id,
            company_domain="inspect-signal-link.com",
            signal_type="leadership_change",
            signal_summary="New CTO appointed",
            signal_score=90,
            signal_hash="hash-inspect-signal-link",
            signal_source="Google News",
            signal_date=datetime.now().isoformat(),
        )
        lead_id = add_lead(
            company_id=company_id,
            company_domain="inspect-signal-link.com",
            first_name="Mila",
            last_name="Peters",
            email="mila@inspect-signal-link.com",
            job_title="Head of Data",
            signal_id=signal_id,
        )

        link_info = SignalDiscoveryAgent().inspect_lead_signal_link(lead_id)

        self.assertIsNotNone(link_info)
        self.assertEqual(link_info["lead_id"], lead_id)
        self.assertEqual(link_info["signal_id"], signal_id)
        self.assertEqual(link_info["company_domain"], "inspect-signal-link.com")
        self.assertEqual(link_info["signal_type"], "leadership_change")

    def test_stale_tier_1_signal_relink_remediates_to_fresher_valid_signal(self):
        company_id = add_company(
            domain="relink-test.com",
            name="Relink Test",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        stale_signal_id = add_signal(
            company_id=company_id,
            company_domain="relink-test.com",
            signal_type="leadership_change",
            signal_summary="Old stale leadership signal",
            signal_score=90,
            signal_hash="hash-relink-old",
            signal_source="Google News",
            signal_date="Mon, 19 Dec 2022 08:00:00 GMT",
        )
        fresh_signal_id = add_signal(
            company_id=company_id,
            company_domain="relink-test.com",
            signal_type="icp_match",
            signal_summary="Fresh ICP fallback",
            signal_score=55,
            signal_hash="hash-relink-fresh",
            signal_source="Internal ICP Match",
            signal_date=datetime.now().isoformat(),
        )
        lead_id = add_lead(
            company_id=company_id,
            company_domain="relink-test.com",
            first_name="Mila",
            last_name="Peters",
            email="mila@relink-test.com",
            job_title="Head of Data",
            signal_id=stale_signal_id,
        )
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE leads SET status = 'dormant', updated_at = ? WHERE id = ?",
            (datetime.now().isoformat(), lead_id),
        )
        conn.commit()
        conn.close()

        report = SignalDiscoveryAgent().remediate_stale_tier_1_signal_relinks()

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT signal_id FROM leads WHERE id = ?", (lead_id,))
        relinked_signal_id = cursor.fetchone()[0]
        conn.close()

        self.assertEqual(relinked_signal_id, fresh_signal_id)
        self.assertTrue(
            any(
                item["lead_id"] == lead_id
                and item["old_signal_id"] == stale_signal_id
                and item["new_signal_id"] == fresh_signal_id
                and item["relinked"] is True
                and item["reason"] == "relinked_to_fresher_valid_signal"
                for item in report
            )
        )

    def test_stale_tier_1_signal_relink_keeps_old_link_when_no_fresher_valid_signal_exists(self):
        company_id = add_company(
            domain="relink-none.com",
            name="Relink None",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        stale_signal_id = add_signal(
            company_id=company_id,
            company_domain="relink-none.com",
            signal_type="leadership_change",
            signal_summary="Old stale leadership signal",
            signal_score=90,
            signal_hash="hash-relink-none-old",
            signal_source="Google News",
            signal_date="Mon, 19 Dec 2022 08:00:00 GMT",
        )
        lead_id = add_lead(
            company_id=company_id,
            company_domain="relink-none.com",
            first_name="Eva",
            last_name="Bakker",
            email="eva@relink-none.com",
            job_title="Head of Data",
            signal_id=stale_signal_id,
        )
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE leads SET status = 'dormant', updated_at = ? WHERE id = ?",
            (datetime.now().isoformat(), lead_id),
        )
        conn.commit()
        conn.close()

        report = SignalDiscoveryAgent().remediate_stale_tier_1_signal_relinks()

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT signal_id FROM leads WHERE id = ?", (lead_id,))
        current_signal_id = cursor.fetchone()[0]
        conn.close()

        self.assertEqual(current_signal_id, stale_signal_id)
        self.assertTrue(
            any(
                item["lead_id"] == lead_id
                and item["old_signal_id"] == stale_signal_id
                and item["new_signal_id"] is None
                and item["relinked"] is False
                and item["reason"] == "no_fresher_valid_signal"
                for item in report
            )
        )

    def test_stale_tier_1_signal_relink_skips_non_target_statuses(self):
        company_id = add_company(
            domain="relink-status.com",
            name="Relink Status",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        stale_signal_id = add_signal(
            company_id=company_id,
            company_domain="relink-status.com",
            signal_type="leadership_change",
            signal_summary="Old stale leadership signal",
            signal_score=90,
            signal_hash="hash-relink-status-old",
            signal_source="Google News",
            signal_date="Mon, 19 Dec 2022 08:00:00 GMT",
        )
        fresh_signal_id = add_signal(
            company_id=company_id,
            company_domain="relink-status.com",
            signal_type="icp_match",
            signal_summary="Fresh ICP fallback",
            signal_score=55,
            signal_hash="hash-relink-status-fresh",
            signal_source="Internal ICP Match",
            signal_date=datetime.now().isoformat(),
        )
        lead_id = add_lead(
            company_id=company_id,
            company_domain="relink-status.com",
            first_name="Noor",
            last_name="Smit",
            email="noor@relink-status.com",
            job_title="Head of Data",
            signal_id=stale_signal_id,
        )
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE leads SET status = 'emailed', updated_at = ? WHERE id = ?",
            (datetime.now().isoformat(), lead_id),
        )
        conn.commit()
        conn.close()

        report = SignalDiscoveryAgent().remediate_stale_tier_1_signal_relinks()

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT signal_id FROM leads WHERE id = ?", (lead_id,))
        current_signal_id = cursor.fetchone()[0]
        conn.close()

        self.assertEqual(current_signal_id, stale_signal_id)
        self.assertFalse(any(item["lead_id"] == lead_id for item in report))
        self.assertNotEqual(stale_signal_id, fresh_signal_id)

    def test_company_detection(self):
        company_id = add_company(
            domain="us-company.com",
            name="US Company",
            industry="Manufacturing",
            employee_count=1000,
            country="US",
        )
        signal_id = add_signal(
            company_id=company_id,
            company_domain="us-company.com",
            signal_type="leadership_change",
            signal_summary="New CTO appointed",
            signal_score=90,
            signal_hash="hash-us-company",
            signal_source="Google News",
            signal_date=datetime.now().isoformat(),
        )

        qualified = CompanyDetectionAgent().process_signal(signal_id)
        self.assertFalse(qualified)
        self.assertEqual(self._count("signals", "id = ? AND status = 'rejected'", (signal_id,)), 1)

    def test_company_detection_trusts_upstream_qualified_company(self):
        company_id = add_company(
            domain="upstream-qualified.com",
            name="Upstream Qualified Co",
            industry="Manufacturing",
            employee_count=1000,
            country="NL",
        )
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE companies SET icp_qualified = 1, status = 'qualified' WHERE id = ?",
            (company_id,),
        )
        conn.commit()
        conn.close()

        signal_id = add_signal(
            company_id=company_id,
            company_domain="upstream-qualified.com",
            signal_type="leadership_change",
            signal_summary="New CTO appointed",
            signal_score=90,
            signal_hash="hash-upstream-qualified",
            signal_source="Google News",
            signal_date=datetime.now().isoformat(),
        )

        qualified = CompanyDetectionAgent().process_signal(signal_id)
        self.assertTrue(qualified)
        self.assertEqual(self._count("signals", "id = ? AND status = 'rejected'", (signal_id,)), 0)

    def test_downstream_validation_skips_trusted_upstream_companies(self):
        company = {
            "icp_qualified": 1,
            "status": "qualified",
            "country": "NL",
            "industry": "Manufacturing",
            "employee_count": 1000,
        }

        decision = signal_gate.evaluate_signal_company_gate_with_diagnostics(
            company,
            icp_config=CompanyDetectionAgent.ICP_CONFIG,
        )

        self.assertTrue(decision.should_pass)
        self.assertEqual(decision.validation_mode, "skipped_due_to_upstream_acceptance")
        self.assertIn("downstream_country_gate_skipped", decision.skipped_gates)
        self.assertIn("downstream_industry_gate_skipped", decision.skipped_gates)

    def test_downstream_validation_rechecks_when_metadata_is_missing_or_contradictory(self):
        missing_meta_company = {
            "icp_qualified": 1,
            "status": "qualified",
            "country": "NL",
            "industry": "Manufacturing",
            "employee_count": None,
        }
        missing_meta_decision = signal_gate.evaluate_signal_company_gate_with_diagnostics(
            missing_meta_company,
            icp_config=CompanyDetectionAgent.ICP_CONFIG,
        )
        self.assertEqual(missing_meta_decision.validation_mode, "revalidated_due_to_missing_upstream_metadata")

        contradictory_company = {
            "icp_qualified": 1,
            "status": "qualified",
            "country": "US",
            "industry": "Manufacturing",
            "employee_count": 1000,
        }
        contradictory_decision = signal_gate.evaluate_signal_company_gate_with_diagnostics(
            contradictory_company,
            icp_config=CompanyDetectionAgent.ICP_CONFIG,
        )
        self.assertEqual(contradictory_decision.validation_mode, "revalidated_due_to_new_evidence")
        self.assertFalse(contradictory_decision.should_pass)
        self.assertTrue(any(reason.startswith("country=") for reason in contradictory_decision.rejection_reasons))
        self.assertIn("country_rejected", contradictory_decision.diagnostic_notes)

    def test_downstream_validation_allows_missing_country(self):
        company = {
            "icp_qualified": 1,
            "status": "qualified",
            "country": "",
            "industry": "Manufacturing",
            "employee_count": 1000,
        }

        decision = signal_gate.evaluate_signal_company_gate_with_diagnostics(
            company,
            icp_config=CompanyDetectionAgent.ICP_CONFIG,
        )

        self.assertTrue(decision.should_pass)
        self.assertIn("country_unknown", decision.diagnostic_notes)

    def test_company_detection_contact_cap_counts_only_active_recent_leads(self):
        company_id = add_company(
            domain="contact-cap-gate.com",
            name="Contact Cap Gate",
            industry="Manufacturing",
            employee_count=1000,
            country="NL",
        )
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE companies SET icp_qualified = 1, status = 'qualified' WHERE id = ?",
            (company_id,),
        )
        conn.commit()
        conn.close()

        first_lead_id = add_lead(
            company_id=company_id,
            company_domain="contact-cap-gate.com",
            first_name="Eva",
            last_name="One",
            email="eva.one@contact-cap-gate.com",
            job_title="Head of Data",
        )
        second_lead_id = add_lead(
            company_id=company_id,
            company_domain="contact-cap-gate.com",
            first_name="Eva",
            last_name="Two",
            email="eva.two@contact-cap-gate.com",
            job_title="Head of Analytics",
        )

        now = datetime.now().isoformat()
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE leads SET status = 'dormant', found_via_lusha_at = ?, updated_at = ? WHERE id IN (?, ?)",
            (now, now, first_lead_id, second_lead_id),
        )
        conn.commit()
        conn.close()

        signal_id = add_signal(
            company_id=company_id,
            company_domain="contact-cap-gate.com",
            signal_type="leadership_change",
            signal_summary="Fresh qualifying signal",
            signal_score=92,
            signal_hash="hash-contact-cap-gate",
            signal_source="Google News",
            signal_date=now,
        )

        qualified = CompanyDetectionAgent().process_signal(signal_id)

        self.assertTrue(qualified)
        self.assertEqual(self._count("signals", "id = ? AND status = 'rejected'", (signal_id,)), 0)

    def test_contact_discovery(self):
        company_id = add_company(
            domain="contact-test.com",
            name="Contact Test",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE companies SET icp_qualified = 1, status = 'qualified' WHERE id = ?",
            (company_id,),
        )
        conn.commit()
        conn.close()

        add_signal(
            company_id=company_id,
            company_domain="contact-test.com",
            signal_type="icp_match",
            signal_summary="ICP fallback signal",
            signal_score=55,
            signal_hash="hash-contact-test",
            signal_source="Internal",
            signal_date=datetime.now().isoformat(),
        )

        mock_contact = {
            "first_name": "Sanne",
            "last_name": "Jansen",
            "email": "sanne.jansen@contact-test.com",
            "job_title": "Head of Data",
            "linkedin_url": "",
            "lusha_id": "lusha-123",
        }

        with mock.patch("app.workflows.contact_discovery.discovery.check_daily_budget", return_value=False), mock.patch(
            "app.workflows.contact_discovery.discovery.check_api_cap", return_value=False
        ), mock.patch(
            "app.workflows.contact_discovery.discovery.select_best_contact",
            return_value=ContactSelectionResult(contact=mock_contact),
        ):
            agent = ContactDiscoveryAgent()
            found, skipped = agent.process_qualified_companies()

        self.assertEqual(found, 1)
        self.assertEqual(skipped, 0)
        self.assertEqual(agent.debug_records[0]["activation_mode"], "signal_based")
        self.assertTrue(agent.debug_records[0]["contact_discovery_attempted"])
        self.assertEqual(agent.debug_records[0]["signal_source"], "signal")
        self.assertEqual(agent.debug_records[0]["company_source"], "current_run")
        self.assertEqual(agent.debug_records[0]["contact_application_status"], "created")
        self.assertEqual(agent.stats["companies_processed_current_run"], 1)
        self.assertEqual(agent.stats["companies_processed_backlog"], 0)
        self.assertEqual(agent.stats["contacts_found_current_run"], 1)
        self.assertEqual(agent.stats["contacts_found_backlog"], 0)
        self.assertEqual(agent.stats["accepted_current_run_total"], 1)
        self.assertEqual(agent.stats["accepted_current_run_contact_attemptable"], 1)
        self.assertEqual(agent.stats["accepted_current_run_contact_attempted"], 1)
        self.assertEqual(agent.stats["accepted_current_run_new_contact_found"], 1)
        self.assertEqual(agent.stats["accepted_current_run_reused_existing_contact"], 0)
        self.assertEqual(agent.stats["accepted_current_run_already_in_sequence"], 0)
        self.assertEqual(
            self._count(
                "leads",
                "email = ? AND status = 'contact_found' AND signal_id IS NOT NULL",
                ("sanne.jansen@contact-test.com",),
            ),
            1,
        )

    def test_contact_discovery_skips_companies_with_active_sequence(self):
        company_id = add_company(
            domain="sequence-test.com",
            name="Sequence Test",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE companies SET icp_qualified = 1, status = 'qualified' WHERE id = ?",
            (company_id,),
        )
        conn.commit()
        conn.close()

        with mock.patch("builtins.print") as print_mock, mock.patch(
            "app.domain.leads.reuse.get_company_contact_work_state",
            return_value=lead_reuse.CompanyContactWorkState(already_in_active_sequence=True),
        ), mock.patch(
            "app.workflows.contact_discovery.discovery.select_best_contact",
        ) as select_mock:
            agent = ContactDiscoveryAgent()
            found, skipped = agent.process_qualified_companies()

        self.assertEqual(found, 0)
        self.assertEqual(skipped, 1)
        select_mock.assert_not_called()
        self.assertEqual(agent.stats["accepted_current_run_total"], 1)
        self.assertEqual(agent.stats["accepted_current_run_already_in_sequence"], 1)
        self.assertEqual(agent.stats["accepted_current_run_contact_attemptable"], 0)
        self.assertEqual(agent.debug_records[0]["contact_queue_skipped_reason"], "already_in_active_sequence")
        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn(
            "contact_intake company=Sequence Test source=current_run decision=skipped reason=already_in_active_sequence",
            printed,
        )

    def test_contact_discovery_skips_companies_with_existing_draft_flow_and_logs_intake(self):
        company_id = add_company(
            domain="draft-test.com",
            name="Draft Test",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE companies SET icp_qualified = 1, status = 'qualified' WHERE id = ?",
            (company_id,),
        )
        cursor.execute(
            """
            INSERT INTO leads (company_id, company_domain, first_name, last_name, email, job_title, status)
            VALUES (?, ?, ?, ?, ?, ?, 'contact_found')
            """,
            (company_id, "draft-test.com", "Draft", "Flow", "draft@draft-test.com", "Head of Data"),
        )
        lead_id = cursor.lastrowid
        cursor.execute(
            """
            INSERT INTO emails (lead_id, company_id, subject, body_text, review_status, status)
            VALUES (?, ?, ?, ?, 'pending', 'draft')
            """,
            (lead_id, company_id, "Draft subject", "Draft body"),
        )
        conn.commit()
        conn.close()

        with mock.patch("builtins.print") as print_mock, mock.patch(
            "app.workflows.contact_discovery.discovery.select_best_contact",
        ) as select_mock:
            agent = ContactDiscoveryAgent()
            found, skipped = agent.process_qualified_companies()

        self.assertEqual(found, 0)
        self.assertEqual(skipped, 1)
        select_mock.assert_not_called()
        self.assertEqual(agent.stats["accepted_current_run_existing_draft_flow"], 1)
        self.assertEqual(agent.stats["accepted_current_run_contact_attemptable"], 0)
        self.assertEqual(agent.debug_records[0]["contact_queue_skipped_reason"], "existing_draft_flow")
        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn(
            "contact_intake company=Draft Test source=current_run decision=skipped reason=existing_draft_flow",
            printed,
        )

    def test_contact_discovery_continues_after_no_matching_persona_title(self):
        first_company_id = add_company(
            domain="persona-skip-first.example",
            name="Persona Skip First",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        second_company_id = add_company(
            domain="persona-skip-second.example",
            name="Persona Skip Second",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        conn = get_connection()
        cursor = conn.cursor()
        for company_id in (first_company_id, second_company_id):
            cursor.execute(
                "UPDATE companies SET icp_qualified = 1, status = 'qualified' WHERE id = ?",
                (company_id,),
            )
        conn.commit()
        conn.close()

        no_match_result = ContactSelectionResult(
            contact=None,
            stop_reason="no_matching_persona_title",
            raw_contacts_count=3,
            contacts_after_filter_count=0,
            selected_for_enrich_count=0,
            enrich_attempted_count=0,
            enrich_success_count=0,
            top_contact_titles_seen=("Sales Director=2",),
            top_adjacent_titles_seen=("Head of Information Technology=1",),
            top_contact_filter_reasons=("persona_score=0.0 tier=none=3",),
            persona_match_type="adjacent",
        )
        found_contact = {
            "first_name": "Sanne",
            "last_name": "Jansen",
            "email": "sanne.jansen@persona-skip-second.example",
            "job_title": "Chief Data Officer",
            "linkedin_url": "",
            "lusha_id": "lusha-456",
        }
        found_result = ContactSelectionResult(
            contact=found_contact,
            raw_contacts_count=1,
            contacts_after_filter_count=1,
            selected_for_enrich_count=1,
            enrich_attempted_count=1,
            enrich_success_count=1,
            top_contact_titles_seen=("Chief Data Officer=1",),
            top_adjacent_titles_seen=(),
            top_contact_filter_reasons=(),
            persona_match_type="strong",
        )

        with mock.patch("app.workflows.contact_discovery.discovery.check_daily_budget", return_value=False), mock.patch(
            "app.workflows.contact_discovery.discovery.check_api_cap", return_value=False
        ), mock.patch(
            "app.workflows.contact_discovery.discovery.select_best_contact",
            side_effect=[no_match_result, found_result],
        ) as select_mock:
            agent = ContactDiscoveryAgent()
            found, skipped = agent.process_qualified_companies()

        self.assertEqual(found, 1)
        self.assertEqual(skipped, 1)
        self.assertEqual(select_mock.call_count, 2)
        self.assertFalse(agent.stats["stopped_by_resource"])
        self.assertEqual(agent.debug_records[0]["contact_queue_skipped_reason"], "no_matching_persona_title")
        self.assertEqual(agent.debug_records[0]["contact_application_status"], "no_matching_persona_title")
        self.assertEqual(agent.debug_records[1]["persona_match_type"], "strong")

    def test_contact_discovery_stops_when_lusha_enrich_becomes_unavailable(self):
        first_company_id = add_company(
            domain="stop-first.example",
            name="Stop First",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        second_company_id = add_company(
            domain="stop-second.example",
            name="Stop Second",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        conn = get_connection()
        cursor = conn.cursor()
        for company_id in (first_company_id, second_company_id):
            cursor.execute(
                "UPDATE companies SET icp_qualified = 1, status = 'qualified' WHERE id = ?",
                (company_id,),
            )
        conn.commit()
        conn.close()

        stop_result = ContactSelectionResult(
            contact=None,
            stop_reason="lusha_enrich_unavailable",
            resource_block_reason="lusha_daily_credit_cap_exceeded",
            raw_contacts_count=3,
            contacts_after_filter_count=1,
            selected_for_enrich_count=1,
            enrich_attempted_count=1,
            enrich_success_count=0,
        )

        with mock.patch("app.workflows.contact_discovery.discovery.check_daily_budget", return_value=False), mock.patch(
            "app.workflows.contact_discovery.discovery.check_api_cap", return_value=False
        ), mock.patch(
            "app.workflows.contact_discovery.discovery.select_best_contact",
            side_effect=[stop_result],
        ) as select_mock:
            agent = ContactDiscoveryAgent()
            found, skipped = agent.process_qualified_companies()

        self.assertEqual(found, 0)
        self.assertEqual(skipped, 1)
        self.assertEqual(select_mock.call_count, 1)
        self.assertTrue(agent.stats["stopped_by_resource"])
        self.assertEqual(agent.debug_records[0]["stop_reason"], "lusha_enrich_unavailable")
        self.assertEqual(agent.debug_records[0]["contact_queue_skipped_reason"], "lusha_enrich_unavailable")

    def test_qualified_company_without_signal_enters_contact_queue(self):
        company_id = add_company(
            domain="queue-no-signal-test.com",
            name="Queue No Signal Test",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE companies SET icp_qualified = 1, status = 'qualified' WHERE id = ?",
            (company_id,),
        )
        conn.commit()
        conn.close()

        queue = contact_discovery_module.get_qualified_company_queue()
        queue_ids = {row.company_id for row in queue}

        self.assertIn(company_id, queue_ids)
        self.assertTrue(ContactDiscoveryAgent().has_pending_work())

    def test_contact_discovery_without_signal_executes_and_routes_to_fallback(self):
        company_id = add_company(
            domain="no-signal-fallback.com",
            name="No Signal Fallback",
            industry="Manufacturing",
            employee_count=1200,
            country="",
        )
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE companies SET icp_qualified = 1, status = 'qualified' WHERE id = ?",
            (company_id,),
        )
        conn.commit()
        conn.close()

        mock_contact = {
            "first_name": "Sanne",
            "last_name": "Jansen",
            "email": "sanne.jansen@no-signal-fallback.com",
            "job_title": "Head of Data",
            "linkedin_url": "",
            "lusha_id": "lusha-no-signal",
        }

        with mock.patch("app.workflows.contact_discovery.discovery.check_daily_budget", return_value=False), mock.patch(
            "app.workflows.contact_discovery.discovery.check_api_cap", return_value=False
        ), mock.patch(
            "app.workflows.contact_discovery.discovery.select_best_contact",
            return_value=ContactSelectionResult(contact=mock_contact),
        ):
            agent = ContactDiscoveryAgent()
            found, skipped = agent.process_qualified_companies()

        self.assertEqual(found, 1)
        self.assertEqual(skipped, 0)
        self.assertEqual(agent.debug_records[0]["activation_mode"], "no_signal_fallback")
        self.assertEqual(agent.debug_records[0]["signal_source"], "none")
        self.assertTrue(agent.debug_records[0]["contact_discovery_attempted"])

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, status, signal_id FROM leads WHERE company_id = ?",
            (company_id,),
        )
        lead_row = cursor.fetchone()
        conn.close()
        self.assertIsNotNone(lead_row)
        lead_id, lead_status, signal_id = lead_row
        self.assertEqual(lead_status, "contact_found")
        self.assertIsNone(signal_id)

        QualificationAgent().process_all_leads()
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT status, priority_score FROM leads WHERE id = ?", (lead_id,))
        status, priority_score = cursor.fetchone()
        conn.close()
        self.assertEqual(status, "signal_ready")
        self.assertIsNotNone(priority_score)

        with mock.patch.object(
            PersonalizationAgent,
            "generate_email_with_trace",
            return_value=self._make_generation_outcome(
                lead_id=lead_id,
                company_id=company_id,
                company_name="No Signal Fallback",
                signal_type="no_signal_fallback",
                activation_mode="no_signal_fallback",
                signal_source="none",
                generation_path="fallback_icp_path",
            ),
        ):
            generated, stored = PersonalizationAgent().process_signal_ready_leads()

        self.assertEqual(generated, 1)
        self.assertEqual(stored, 1)
        self.assertEqual(self._count("emails", "lead_id = ? AND status = 'draft'", (lead_id,)), 1)

    def test_shared_contact_cap_policy_counts_recent_active_outreach_only(self):
        company_id = add_company(
            domain="shared-contact-cap.com",
            name="Shared Contact Cap",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        first_lead_id = add_lead(
            company_id=company_id,
            company_domain="shared-contact-cap.com",
            first_name="Pim",
            last_name="One",
            email="pim.one@shared-contact-cap.com",
            job_title="Head of Data",
        )
        second_lead_id = add_lead(
            company_id=company_id,
            company_domain="shared-contact-cap.com",
            first_name="Pim",
            last_name="Two",
            email="pim.two@shared-contact-cap.com",
            job_title="Head of Analytics",
        )

        now = datetime.now().isoformat()
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE leads SET status = 'dormant', found_via_lusha_at = ?, updated_at = ? WHERE id IN (?, ?)",
            (now, now, first_lead_id, second_lead_id),
        )
        conn.commit()
        conn.close()

        self.assertTrue(
            signal_gate.check_contact_limit(
                company_id,
                max_contacts_per_30_days=2,
            )
        )
        self.assertTrue(
            lead_reuse.check_contact_limit(
                company_id,
                active_outreach_statuses=ContactDiscoveryAgent.ACTIVE_OUTREACH_STATUSES,
                contact_limit=2,
            )
        )

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE leads SET status = 'signal_ready', updated_at = ? WHERE id IN (?, ?)",
            (now, first_lead_id, second_lead_id),
        )
        conn.commit()
        conn.close()

        self.assertFalse(
            signal_gate.check_contact_limit(
                company_id,
                max_contacts_per_30_days=2,
            )
        )
        self.assertFalse(
            lead_reuse.check_contact_limit(
                company_id,
                active_outreach_statuses=ContactDiscoveryAgent.ACTIVE_OUTREACH_STATUSES,
                contact_limit=2,
            )
        )

    def test_repair_stale_signal_ready_leads(self):
        company_id = add_company(
            domain="stale-sequence-test.com",
            name="Stale Sequence Test",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        signal_id = add_signal(
            company_id=company_id,
            company_domain="stale-sequence-test.com",
            signal_type="acquisition_merge",
            signal_summary="Recent acquisition signal",
            signal_score=95,
            signal_hash="hash-stale-sequence-test",
            signal_source="Google News",
            signal_date=datetime.now().isoformat(),
        )
        lead_id = add_lead(
            company_id=company_id,
            company_domain="stale-sequence-test.com",
            first_name="Pim",
            last_name="Jansen",
            email="pim@stale-sequence-test.com",
            job_title="Head of Data",
            signal_id=signal_id,
        )

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE leads SET status = 'signal_ready', updated_at = ? WHERE id = ?",
            (datetime.now().isoformat(), lead_id),
        )
        cursor.execute(
            """
            INSERT INTO emails (
                lead_id, company_id, signal_id, subject, body_text,
                sequence_step, trigger_type, review_status, status
            )
            VALUES (?, ?, ?, ?, ?, 2, 'silence_4d', 'rejected', 'rejected')
            """,
            (
                lead_id,
                company_id,
                signal_id,
                "Rejected follow-up draft",
                "This follow-up draft was rejected.",
            ),
        )
        conn.commit()
        conn.close()

        repaired = lead_reuse.repair_stale_signal_ready_leads(
            actionable_email_statuses=ContactDiscoveryAgent.ACTIONABLE_EMAIL_STATUSES,
            actionable_review_statuses=ContactDiscoveryAgent.ACTIONABLE_REVIEW_STATUSES,
        )
        self.assertEqual(repaired, 0)
        self.assertEqual(self._count("leads", "id = ? AND status = 'signal_ready'", (lead_id,)), 1)

    def test_repair_signal_ready_with_sent_email_reclassifies_to_emailed(self):
        company_id = add_company(
            domain="sent-state-test.com",
            name="Sent State Test",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        signal_id = add_signal(
            company_id=company_id,
            company_domain="sent-state-test.com",
            signal_type="leadership_change",
            signal_summary="Leadership change signal",
            signal_score=85,
            signal_hash="hash-sent-state-test",
            signal_source="Google News",
            signal_date=datetime.now().isoformat(),
        )
        lead_id = add_lead(
            company_id=company_id,
            company_domain="sent-state-test.com",
            first_name="Pim",
            last_name="Jansen",
            email="pim@sent-state-test.com",
            job_title="Head of Data",
            signal_id=signal_id,
        )

        now = datetime.now().isoformat()
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE leads SET status = 'signal_ready', updated_at = ? WHERE id = ?", (now, lead_id))
        cursor.execute(
            """
            INSERT INTO emails (lead_id, company_id, signal_id, subject, body_text, review_status, status, sent_at)
            VALUES (?, ?, ?, ?, ?, 'approved', 'sent', ?)
            """,
            (
                lead_id,
                company_id,
                signal_id,
                "Sent draft",
                "This draft was sent.",
                now,
            ),
        )
        conn.commit()
        conn.close()

        repaired = lead_repair.repair_signal_ready_with_sent_email()
        self.assertEqual(repaired, 1)
        self.assertEqual(self._count("leads", "id = ? AND status = 'emailed'", (lead_id,)), 1)

    def test_send_email_moves_signal_ready_lead_to_emailed(self):
        company_id = add_company(
            domain="send-state-test.com",
            name="Send State Test",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        signal_id = add_signal(
            company_id=company_id,
            company_domain="send-state-test.com",
            signal_type="leadership_change",
            signal_summary="Leadership change signal",
            signal_score=85,
            signal_hash="hash-send-state-test",
            signal_source="Google News",
            signal_date=datetime.now().isoformat(),
        )
        lead_id = add_lead(
            company_id=company_id,
            company_domain="send-state-test.com",
            first_name="Pim",
            last_name="Jansen",
            email="pim@send-state-test.com",
            job_title="Head of Data",
            signal_id=signal_id,
        )

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE leads SET status = 'signal_ready', updated_at = ? WHERE id = ?", (datetime.now().isoformat(), lead_id))
        cursor.execute(
            """
            INSERT INTO emails (lead_id, company_id, signal_id, subject, body_text, review_status, status)
            VALUES (?, ?, ?, ?, ?, 'pending', 'draft')
            """,
            (
                lead_id,
                company_id,
                signal_id,
                "Approve me",
                "<p>Body</p>",
            ),
        )
        email_id = cursor.lastrowid
        conn.commit()
        conn.close()

        with (
            mock.patch.object(email_sender_module, "EMAIL_SENDER_ADDRESS", "sender@example.com"),
            mock.patch.object(email_sender_module, "EMAIL_SENDER_PASSWORD", "secret"),
            mock.patch.object(email_sender_module, "TEST_MODE", False),
            mock.patch.object(email_sender_module, "TEST_RECIPIENT_EMAIL", ""),
            mock.patch.object(email_sender_module, "_emails_sent_today_count", return_value=0),
            mock.patch.object(email_sender_module, "get_daily_send_limit", return_value=50),
            mock.patch.object(email_sender_module.time, "sleep", return_value=None),
            mock.patch.object(email_sender_module.smtplib, "SMTP_SSL") as smtp_ssl_mock,
        ):
            smtp_server = mock.Mock()
            smtp_ssl_mock.return_value.__enter__.return_value = smtp_server
            smtp_ssl_mock.return_value.__exit__.return_value = False

            success, msg_id = email_sender_module.send_email(
                to_email="pim@send-state-test.com",
                subject="Approve me",
                body="<p>Hello Pim</p>",
                email_id=email_id,
            )

        self.assertTrue(success)
        self.assertIsNotNone(msg_id)
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT status FROM leads WHERE id = ?", (lead_id,))
        lead_status = cursor.fetchone()[0]
        cursor.execute("SELECT status, sent_at FROM emails WHERE id = ?", (email_id,))
        email_status, sent_at = cursor.fetchone()
        conn.close()

        self.assertEqual(lead_status, "emailed")
        self.assertEqual(email_status, "sent")
        self.assertIsNotNone(sent_at)
        self.assertEqual(self._count("signals", "id = ? AND status = 'used'", (signal_id,)), 1)

    def test_resolve_duplicate_email_outcome_same_company_with_actionable_email(self):
        company_id = add_company(
            domain="active-duplicate-test.com",
            name="Active Duplicate Test",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        signal_id = add_signal(
            company_id=company_id,
            company_domain="active-duplicate-test.com",
            signal_type="leadership_change",
            signal_summary="Leadership change signal",
            signal_score=80,
            signal_hash="hash-active-duplicate-test",
            signal_source="Google News",
            signal_date=datetime.now().isoformat(),
        )
        lead_id = add_lead(
            company_id=company_id,
            company_domain="active-duplicate-test.com",
            first_name="Pim",
            last_name="Jansen",
            email="pim@active-duplicate-test.com",
            job_title="Head of Data",
            signal_id=signal_id,
        )

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO emails (lead_id, company_id, signal_id, subject, body_text, review_status, status)
            VALUES (?, ?, ?, ?, ?, 'pending', 'draft')
            """,
            (
                lead_id,
                company_id,
                signal_id,
                "Open draft",
                "Still active",
            ),
        )
        conn.commit()
        conn.close()

        outcome = lead_reuse.resolve_duplicate_email_outcome(
            "pim@active-duplicate-test.com",
            company_id=company_id,
            signal_id=signal_id,
            contact={
                "first_name": "Pim",
                "last_name": "Jansen",
                "email": "pim@active-duplicate-test.com",
                "job_title": "Head of Data",
                "linkedin_url": "",
                "lusha_id": "lusha-active-duplicate",
            },
            actionable_email_statuses=ContactDiscoveryAgent.ACTIONABLE_EMAIL_STATUSES,
            actionable_review_statuses=ContactDiscoveryAgent.ACTIONABLE_REVIEW_STATUSES,
        )

        self.assertEqual(outcome.status, "duplicate_email_active_sequence")
        self.assertFalse(outcome.is_reused)
        self.assertTrue(outcome.is_duplicate)

    def test_resolve_duplicate_email_outcome_other_company(self):
        existing_company_id = add_company(
            domain="other-company-a.com",
            name="Other Company A",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        new_company_id = add_company(
            domain="other-company-b.com",
            name="Other Company B",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        existing_signal_id = add_signal(
            company_id=existing_company_id,
            company_domain="other-company-a.com",
            signal_type="acquisition_merge",
            signal_summary="Existing signal",
            signal_score=90,
            signal_hash="hash-other-company-existing",
            signal_source="Google News",
            signal_date=datetime.now().isoformat(),
        )
        new_signal_id = add_signal(
            company_id=new_company_id,
            company_domain="other-company-b.com",
            signal_type="leadership_change",
            signal_summary="New signal",
            signal_score=85,
            signal_hash="hash-other-company-new",
            signal_source="Google News",
            signal_date=datetime.now().isoformat(),
        )
        add_lead(
            company_id=existing_company_id,
            company_domain="other-company-a.com",
            first_name="Pim",
            last_name="Jansen",
            email="pim@shared-domain.com",
            job_title="Head of Data",
            signal_id=existing_signal_id,
        )

        outcome = lead_reuse.resolve_duplicate_email_outcome(
            "pim@shared-domain.com",
            company_id=new_company_id,
            signal_id=new_signal_id,
            contact={
                "first_name": "Pim",
                "last_name": "Jansen",
                "email": "pim@shared-domain.com",
                "job_title": "Head of Data",
                "linkedin_url": "",
                "lusha_id": "lusha-other-company",
            },
            actionable_email_statuses=ContactDiscoveryAgent.ACTIONABLE_EMAIL_STATUSES,
            actionable_review_statuses=ContactDiscoveryAgent.ACTIONABLE_REVIEW_STATUSES,
        )

        self.assertEqual(outcome.status, "duplicate_email_other_company")
        self.assertFalse(outcome.is_reused)
        self.assertTrue(outcome.is_duplicate)

    def test_contact_discovery_reuses_existing_lead_on_duplicate_email(self):
        company_id = add_company(
            domain="reuse-test.com",
            name="Reuse Test",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE companies SET icp_qualified = 1, status = 'qualified' WHERE id = ?",
            (company_id,),
        )
        conn.commit()
        conn.close()

        old_signal_id = add_signal(
            company_id=company_id,
            company_domain="reuse-test.com",
            signal_type="acquisition_merge",
            signal_summary="Old signal",
            signal_score=95,
            signal_hash="hash-reuse-old",
            signal_source="Google News",
            signal_date=datetime.now().isoformat(),
        )
        new_signal_id = add_signal(
            company_id=company_id,
            company_domain="reuse-test.com",
            signal_type="leadership_change",
            signal_summary="Fresh signal",
            signal_score=90,
            signal_hash="hash-reuse-new",
            signal_source="Google News",
            signal_date=datetime.now().isoformat(),
        )

        lead_id = add_lead(
            company_id=company_id,
            company_domain="reuse-test.com",
            first_name="Pim",
            last_name="Jansen",
            email="pim@reuse-test.com",
            job_title="Head of Data",
            signal_id=old_signal_id,
        )

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE leads SET status = 'dormant', found_via_lusha_at = ?, updated_at = ? WHERE id = ?",
            (datetime.now().isoformat(), datetime.now().isoformat(), lead_id),
        )
        cursor.execute(
            """
            INSERT INTO emails (lead_id, company_id, signal_id, subject, body_text, review_status, status)
            VALUES (?, ?, ?, ?, ?, 'rejected', 'rejected')
            """,
            (
                lead_id,
                company_id,
                old_signal_id,
                "Old rejected draft",
                "Rejected body",
            ),
        )
        conn.commit()
        conn.close()

        mock_contact = {
            "first_name": "Pim",
            "last_name": "Jansen",
            "email": "pim@reuse-test.com",
            "job_title": "Head of Data",
            "linkedin_url": "",
            "lusha_id": "lusha-reuse",
        }

        with mock.patch("app.workflows.contact_discovery.discovery.check_daily_budget", return_value=False), mock.patch(
            "app.workflows.contact_discovery.discovery.check_api_cap", return_value=False
        ), mock.patch(
            "app.workflows.contact_discovery.discovery.select_best_contact",
            return_value=ContactSelectionResult(contact=mock_contact),
        ):
            agent = ContactDiscoveryAgent()
            found, skipped = agent.process_qualified_companies()

        self.assertEqual(found, 1)
        self.assertEqual(skipped, 0)
        self.assertEqual(self._count("leads"), 1)
        self.assertEqual(agent.debug_records[0]["contact_application_status"], "reused")

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT status, signal_id, lusha_id FROM leads WHERE id = ?", (lead_id,))
        status, signal_id, lusha_id = cursor.fetchone()
        conn.close()
        self.assertEqual(status, "contact_found")
        self.assertEqual(signal_id, new_signal_id)
        self.assertEqual(lusha_id, "lusha-reuse")

    def test_lusha_company_metadata_enrichment_persists_better_company_fields(self):
        company_id = add_company(
            domain="metadata-test.com",
            name="Metadata Test",
            industry="",
            employee_count=0,
            country="NL",
            website="",
        )

        updates = enrich_company_from_lusha(
            company_id=company_id,
            company_name="Metadata Test",
            search_candidate={
                "fqdn": "https://metadata-test.com/",
                "companyDescription": "European industrial company focused on modernizing operations data.",
                "companyEmployeesCount": "1001-5000",
            },
            enriched_contact={
                "data": {
                    "company": {
                        "mainIndustry": "Manufacturing",
                        "subIndustry": "Industrial Automation",
                        "technologies": ["Snowflake", "dbt", "Power BI"],
                    }
                }
            },
        )

        self.assertEqual(updates["industry"], "Manufacturing / Industrial Automation")
        self.assertEqual(updates["employee_count"], 1001)
        self.assertEqual(updates["website"], "https://metadata-test.com")
        self.assertIn("European industrial company", updates["description"])

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT industry, employee_count, website, description FROM companies WHERE id = ?",
            (company_id,),
        )
        industry, employee_count, website, description = cursor.fetchone()
        conn.close()

        self.assertEqual(industry, "Manufacturing / Industrial Automation")
        self.assertEqual(employee_count, 1001)
        self.assertEqual(website, "https://metadata-test.com")
        self.assertIn("European industrial company", description)

    def test_lusha_company_metadata_enrichment_parses_company_size_and_industry_groups(self):
        company_id = add_company(
            domain="syntel.nl",
            name="Syntel",
            industry="",
            employee_count=0,
            country="NL",
            website="",
        )

        updates = enrich_company_from_lusha(
            company_id=company_id,
            company_name="Syntel",
            search_candidate={
                "fqdn": "https://www.syntel.nl/",
                "companyDescription": "Legacy search description.",
            },
            enriched_contact={
                "data": {
                    "company": {
                        "countryIso2": "NL",
                        "employees": "51 - 200",
                        "companySize": {
                            "employeesInLinkedin": 134,
                            "min": 51,
                            "max": 200,
                        },
                        "industryPrimaryGroupDetails": {
                            "naics": [
                                {
                                    "naics": 541611,
                                    "description": "Administrative Management and General Management Consulting Services",
                                }
                            ]
                        },
                        "fqdn": "www.syntel.nl",
                        "description": "Syntel serves banks and insurers.",
                    }
                }
            },
        )

        self.assertEqual(updates["industry"], "Administrative Management and General Management Consulting Services")
        self.assertEqual(updates["employee_count"], 134)
        self.assertEqual(updates["website"], "https://syntel.nl")
        self.assertIn("Legacy search description", updates["description"])

        second_updates = enrich_company_from_lusha(
            company_id=company_id,
            company_name="Metadata Test",
            search_candidate={
                "fqdn": "metadata-test.com",
                "companyDescription": "Short desc",
                "companyEmployeesCount": "51-200",
            },
            enriched_contact={
                "data": {
                    "company": {
                        "mainIndustry": "Manufacturing",
                    }
                }
            },
        )

        self.assertEqual(second_updates, {})

    def test_dormant_scanner_reactivates_to_contact_found(self):
        company_id = add_company(
            domain="reactivate-test.com",
            name="Reactivate Test",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        signal_id = add_signal(
            company_id=company_id,
            company_domain="reactivate-test.com",
            signal_type="leadership_change",
            signal_summary="Fresh leadership signal",
            signal_score=90,
            signal_hash="hash-reactivate-test",
            signal_source="Google News",
            signal_date=datetime.now().isoformat(),
        )
        lead_id = add_lead(
            company_id=company_id,
            company_domain="reactivate-test.com",
            first_name="Noor",
            last_name="Bakker",
            email="noor@reactivate-test.com",
            job_title="Head of Data",
        )

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE leads SET status = 'dormant', priority_score = 77, updated_at = ? WHERE id = ?",
            (datetime.now().isoformat(), lead_id),
        )
        conn.commit()
        conn.close()

        DormantScanner().reactivate_on_new_signal(company_id, signal_id)

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT status, signal_id, priority_score FROM leads WHERE id = ?", (lead_id,))
        status, attached_signal_id, priority_score = cursor.fetchone()
        conn.close()
        self.assertEqual(status, "contact_found")
        self.assertEqual(attached_signal_id, signal_id)
        self.assertIsNone(priority_score)

    def test_personalization_allows_rejected_email_history(self):
        company_id = add_company(
            domain="retry-email-test.com",
            name="Retry Email Test",
            industry="Manufacturing",
            employee_count=750,
            country="NL",
        )
        signal_id = add_signal(
            company_id=company_id,
            company_domain="retry-email-test.com",
            signal_type="icp_match",
            signal_summary="ICP fallback signal",
            signal_score=55,
            signal_hash="hash-retry-email-test",
            signal_source="Internal",
            signal_date=datetime.now().isoformat(),
        )
        lead_id = add_lead(
            company_id=company_id,
            company_domain="retry-email-test.com",
            first_name="Eva",
            last_name="de Vries",
            email="eva@retry-email-test.com",
            job_title="Head of Analytics",
            signal_id=signal_id,
        )

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE leads SET status = 'signal_ready' WHERE id = ?", (lead_id,))
        cursor.execute(
            """
            INSERT INTO emails (lead_id, company_id, signal_id, subject, body_text, review_status, status)
            VALUES (?, ?, ?, ?, ?, 'rejected', 'rejected')
            """,
            (
                lead_id,
                company_id,
                signal_id,
                "Rejected draft",
                "Old rejected draft",
            ),
        )
        conn.commit()
        conn.close()

        with mock.patch.object(
            PersonalizationAgent,
            "generate_email_with_trace",
            return_value=self._make_generation_outcome(
                lead_id=lead_id,
                company_id=company_id,
                company_name="Retry Email Test",
                signal_type="icp_match",
                signal_source="signal",
                generation_path="signal_path",
            ),
        ):
            generated, stored = PersonalizationAgent().process_signal_ready_leads()

        self.assertEqual(generated, 1)
        self.assertEqual(stored, 1)
        self.assertEqual(self._count("emails", "lead_id = ?", (lead_id,)), 2)

    def test_personalization_falls_back_to_icp_after_signal_validation_failure(self):
        company_id = add_company(
            domain="unilever-test.com",
            name="Unilever",
            industry="Manufacturing",
            employee_count=135000,
            country="NL",
        )
        signal_id = add_signal(
            company_id=company_id,
            company_domain="unilever-test.com",
            signal_type="acquisition_merge",
            signal_summary="Fusion: Ende einer Unilever-Ära in Deutschland - Lebensmittel Zeitung",
            signal_score=95,
            signal_hash="hash-unilever-fallback",
            signal_source="Google News",
            signal_date=datetime.now().isoformat(),
        )
        lead_id = add_lead(
            company_id=company_id,
            company_domain="unilever-test.com",
            first_name="Meenakshi",
            last_name="Burra",
            email="meenakshi@unilever.com",
            job_title="Chief Data Officer",
            signal_id=signal_id,
        )

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE leads SET status = 'signal_ready' WHERE id = ?", (lead_id,))
        conn.commit()
        conn.close()

        generated_variants = []

        def fake_generate(lead, signal, company, tier):
            generated_variants.append((signal["type"], tier))
            return (
                "Quick idea for Unilever",
                "Given your role at Unilever, trusted data foundations and reporting reliability remain ongoing priorities.\n\n"
                "We help teams build and implement data and AI platforms that work in production.\n\n"
                "Open to a focused 15-minute call next week?",
            )

        with mock.patch("app.agents.personalization_agent.check_daily_budget", return_value=False), mock.patch(
            "app.agents.personalization_agent.check_api_cap", return_value=False
        ), mock.patch(
            "app.agents.personalization_agent.generate_outreach_email",
            side_effect=fake_generate,
        ):
            generated, stored = PersonalizationAgent().process_signal_ready_leads()

        self.assertEqual(generated, 1)
        self.assertEqual(stored, 1)
        self.assertEqual(
            generated_variants,
            [("acquisition_merge", 1), ("icp_match", 2)],
        )

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT status FROM leads WHERE id = ?", (lead_id,))
        status = cursor.fetchone()[0]
        cursor.execute(
            "SELECT subject, trigger_type, status, review_status FROM emails WHERE lead_id = ?",
            (lead_id,),
        )
        subject, trigger_type, email_status, review_status = cursor.fetchone()
        conn.close()

        self.assertEqual(status, "draft_created")
        self.assertEqual(subject, "Quick idea for Unilever")
        self.assertEqual(trigger_type, "acquisition_merge")
        self.assertEqual(email_status, "draft")
        self.assertEqual(review_status, "pending")

    def test_personalization_does_not_mark_lead_dormant_when_fallback_fails(self):
        company_id = add_company(
            domain="fallback-failure-test.com",
            name="Fallback Failure Test",
            industry="Manufacturing",
            employee_count=1200,
            country="NL",
        )
        signal_id = add_signal(
            company_id=company_id,
            company_domain="fallback-failure-test.com",
            signal_type="leadership_change",
            signal_summary="New CTO appointed at Fallback Failure Test",
            signal_score=90,
            signal_hash="hash-fallback-failure-test",
            signal_source="Google News",
            signal_date=datetime.now().isoformat(),
        )
        lead_id = add_lead(
            company_id=company_id,
            company_domain="fallback-failure-test.com",
            first_name="Eva",
            last_name="Bakker",
            email="eva@fallback-failure-test.com",
            job_title="Head of Data",
            signal_id=signal_id,
        )

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE leads SET status = 'signal_ready' WHERE id = ?", (lead_id,))
        conn.commit()
        conn.close()

        with mock.patch("app.agents.personalization_agent.check_daily_budget", return_value=False), mock.patch(
            "app.agents.personalization_agent.check_api_cap", return_value=False
        ), mock.patch(
            "app.agents.personalization_agent.generate_outreach_email",
            return_value=(
                "Quick idea for Fallback Failure Test",
                "This draft uses synergy and should fail validation.\n\n"
                "We help teams build and implement data platforms in production.\n\n"
                "Open to a focused 15-minute call next week?",
            ),
        ):
            generated, stored = PersonalizationAgent().process_signal_ready_leads()

        self.assertEqual(generated, 1)
        self.assertEqual(stored, 0)
        self.assertEqual(self._count("emails", "lead_id = ?", (lead_id,)), 0)
        self.assertEqual(self._count("leads", "id = ? AND status = 'signal_ready'", (lead_id,)), 1)

    # test_signal_hook_ignores_short_name_substring_false_positive → tests/outreach/test_signal_helpers.py
    # test_signal_validation_accepts_safe_hook_paraphrase → tests/outreach/test_signal_helpers.py
    # test_signal_validation_rejects_weak_overlap_consistently → tests/outreach/test_signal_helpers.py
    # test_prepare_signal_hook_input_uses_shared_personalization_contract → tests/outreach/test_signal_helpers.py
    # test_segment_aware_prompt_uses_distinct_problem_frames → tests/outreach/test_signal_helpers.py
    # test_segment_aware_fallback_email_differs_by_segment → tests/outreach/test_signal_helpers.py
    # test_outreach_prefers_icp_segment_column_over_legacy_notes → tests/outreach/test_signal_helpers.py

    def test_qualification(self):
        company_id = add_company(
            domain="qualification-test.com",
            name="Qualification Test",
            industry="Manufacturing",
            employee_count=900,
            country="NL",
        )
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE companies SET icp_score = 75, status = 'qualified' WHERE id = ?", (company_id,))
        conn.commit()
        conn.close()

        signal_id = add_signal(
            company_id=company_id,
            company_domain="qualification-test.com",
            signal_type="icp_match",
            signal_summary="ICP fallback signal",
            signal_score=55,
            signal_hash="hash-qualification-test",
            signal_source="Internal",
            signal_date=datetime.now().isoformat(),
        )
        lead_id = add_lead(
            company_id=company_id,
            company_domain="qualification-test.com",
            first_name="Lars",
            last_name="Bakker",
            email="lars@qualification-test.com",
            job_title="Head of Data",
            signal_id=signal_id,
        )

        QualificationAgent().process_all_leads()

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT status, priority_score FROM leads WHERE id = ?", (lead_id,))
        status, priority_score = cursor.fetchone()
        conn.close()

        self.assertEqual(status, "signal_ready")
        self.assertIsNotNone(priority_score)

    # test_qualification_prefers_stored_icp_score_before_fallback → tests/qualification/test_icp_scoring.py
    # test_qualification_uses_ranking_fallback_when_upstream_icp_score_missing → tests/qualification/test_icp_scoring.py

    def test_email_generation(self):
        company_id = add_company(
            domain="email-test.com",
            name="Email Test",
            industry="Manufacturing",
            employee_count=750,
            country="NL",
        )
        signal_id = add_signal(
            company_id=company_id,
            company_domain="email-test.com",
            signal_type="icp_match",
            signal_summary="ICP fallback signal",
            signal_score=55,
            signal_hash="hash-email-test",
            signal_source="Internal",
            signal_date=datetime.now().isoformat(),
        )
        lead_id = add_lead(
            company_id=company_id,
            company_domain="email-test.com",
            first_name="Eva",
            last_name="de Vries",
            email="eva@email-test.com",
            job_title="Head of Analytics",
            signal_id=signal_id,
        )

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE leads SET status = 'signal_ready' WHERE id = ?", (lead_id,))
        conn.commit()
        conn.close()

        email_id = PersonalizationAgent().store_email_draft(
            lead_id=lead_id,
            signal_id=signal_id,
            email_data={
                "subject": "Quick idea for Email Test",
                "body": "Hi Eva, we saw your signal and have a relevant idea.",
                "signal_type": "icp_match",
            },
        )
        self.assertIsNotNone(email_id)
        self.assertEqual(self._count("emails", "id = ? AND status = 'draft'", (email_id,)), 1)
        self.assertEqual(self._count("leads", "id = ? AND status = 'draft_created'", (lead_id,)), 1)
        self.assertEqual(self._count("signals", "id = ? AND status = 'reserved'", (signal_id,)), 1)

    def test_budget_blocked_lead_does_not_count_as_generation_completed(self):
        company_id = add_company(
            domain="budget-block-test.com",
            name="Budget Block Test",
            industry="Manufacturing",
            employee_count=750,
            country="NL",
        )
        signal_id = add_signal(
            company_id=company_id,
            company_domain="budget-block-test.com",
            signal_type="icp_match",
            signal_summary="ICP fallback signal",
            signal_score=55,
            signal_hash="hash-budget-block-test",
            signal_source="Internal",
            signal_date=datetime.now().isoformat(),
        )
        lead_id = add_lead(
            company_id=company_id,
            company_domain="budget-block-test.com",
            first_name="Eva",
            last_name="de Vries",
            email="eva@budget-block-test.com",
            job_title="Head of Analytics",
            signal_id=signal_id,
        )

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE leads SET status = 'signal_ready' WHERE id = ?", (lead_id,))
        conn.commit()
        conn.close()

        blocked_decision = ResourceDecision(
            allowed=False,
            provider="llm",
            stage="personalization",
            operation="email_generation",
            unit_type="calls",
            units_requested=1,
            reason="llm_daily_personalization_cap_exceeded",
        )

        with mock.patch(
            "app.agents.personalization_agent.check_resource_capacity",
            return_value=blocked_decision,
        ), mock.patch("app.agents.personalization_agent.generate_outreach_email") as generate_mock:
            generated, stored = PersonalizationAgent().process_signal_ready_leads()

        generate_mock.assert_not_called()
        self.assertEqual(generated, 0)
        self.assertEqual(stored, 0)
        self.assertEqual(self._count("emails", "lead_id = ?", (lead_id,)), 0)

    def test_successfully_generated_lead_increments_generation_completed(self):
        company_id = add_company(
            domain="generated-test.com",
            name="Generated Test",
            industry="Manufacturing",
            employee_count=900,
            country="NL",
        )
        signal_id = add_signal(
            company_id=company_id,
            company_domain="generated-test.com",
            signal_type="icp_match",
            signal_summary="ICP fallback signal",
            signal_score=55,
            signal_hash="hash-generated-test",
            signal_source="Internal",
            signal_date=datetime.now().isoformat(),
        )
        lead_id = add_lead(
            company_id=company_id,
            company_domain="generated-test.com",
            first_name="Eva",
            last_name="de Vries",
            email="eva@generated-test.com",
            job_title="Head of Analytics",
            signal_id=signal_id,
        )

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE leads SET status = 'signal_ready' WHERE id = ?", (lead_id,))
        conn.commit()
        conn.close()

        with mock.patch.object(
            PersonalizationAgent,
            "generate_email_with_trace",
            return_value=self._make_generation_outcome(
                lead_id=lead_id,
                company_id=company_id,
                company_name="Generated Test",
                signal_type="icp_match",
                signal_source="signal",
                generation_path="signal_path",
            ),
        ):
            generated, stored = PersonalizationAgent().process_signal_ready_leads()

        self.assertEqual(generated, 1)
        self.assertEqual(stored, 1)
        self.assertEqual(self._count("emails", "lead_id = ? AND status = 'draft'", (lead_id,)), 1)

    def test_quality_blocked_lead_is_not_stored(self):
        company_id = add_company(
            domain="quality-block-test.com",
            name="Quality Block Test",
            industry="Manufacturing",
            employee_count=900,
            country="NL",
        )
        signal_id = add_signal(
            company_id=company_id,
            company_domain="quality-block-test.com",
            signal_type="icp_match",
            signal_summary="ICP fallback signal",
            signal_score=55,
            signal_hash="hash-quality-block-test",
            signal_source="Internal",
            signal_date=datetime.now().isoformat(),
        )
        lead_id = add_lead(
            company_id=company_id,
            company_domain="quality-block-test.com",
            first_name="Eva",
            last_name="de Vries",
            email="eva@quality-block-test.com",
            job_title="Head of Analytics",
            signal_id=signal_id,
        )

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE leads SET status = 'signal_ready' WHERE id = ?", (lead_id,))
        conn.commit()
        conn.close()

        with mock.patch("app.agents.personalization_agent.check_daily_budget", return_value=False), mock.patch(
            "app.agents.personalization_agent.check_api_cap", return_value=False
        ), mock.patch(
            "app.agents.personalization_agent.generate_outreach_email",
            return_value=(
                "Quick idea for Quality Block Test",
                "This uses synergy and should fail validation.",
            ),
        ):
            generated, stored = PersonalizationAgent().process_signal_ready_leads()

        self.assertEqual(generated, 1)
        self.assertEqual(stored, 0)
        self.assertEqual(self._count("emails", "lead_id = ?", (lead_id,)), 0)

    def test_debug_email_generation_csv_records_terminal_status(self):
        company_id = add_company(
            domain="debug-csv-test.com",
            name="Debug CSV Test",
            industry="Manufacturing",
            employee_count=750,
            country="NL",
        )
        signal_id = add_signal(
            company_id=company_id,
            company_domain="debug-csv-test.com",
            signal_type="icp_match",
            signal_summary="ICP fallback signal",
            signal_score=55,
            signal_hash="hash-debug-csv-test",
            signal_source="Internal",
            signal_date=datetime.now().isoformat(),
        )
        lead_id = add_lead(
            company_id=company_id,
            company_domain="debug-csv-test.com",
            first_name="Eva",
            last_name="de Vries",
            email="eva@debug-csv-test.com",
            job_title="Head of Analytics",
            signal_id=signal_id,
        )

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE leads SET status = 'signal_ready' WHERE id = ?", (lead_id,))
        conn.commit()
        conn.close()

        temp_csv = os.path.join(self._tmpdir.name, "debug_email_generation_test.csv")
        blocked_decision = ResourceDecision(
            allowed=False,
            provider="llm",
            stage="personalization",
            operation="email_generation",
            unit_type="calls",
            units_requested=1,
            reason="llm_daily_personalization_cap_exceeded",
        )

        with mock.patch.object(
            email_generation_diagnostics,
            "DEFAULT_EMAIL_DEBUG_CSV",
            temp_csv,
        ), mock.patch(
            "app.agents.personalization_agent.check_resource_capacity",
            return_value=blocked_decision,
        ):
            PersonalizationAgent().process_signal_ready_leads()

        with open(temp_csv, "r", encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["draft_store_status"], "store_skipped_resource")
        self.assertEqual(rows[0]["generation_blocked_budget"], "True")

    def test_funnel_diagnostics_classify_qualified_no_signal_fallback(self):
        from scripts.run_phase1_limited import _derive_dropoff_stage

        stage = _derive_dropoff_stage(
            signal_count=0,
            contact_count=1,
            lead_status="signal_ready",
            draft_count=0,
            days_since_accept=2,
            generation_attempted=False,
            blocked_by_budget=False,
            blocked_by_quality=False,
            generation_completed=False,
            draft_store_status="",
        )

        self.assertEqual(stage, "qualified_no_signal_fallback")

    def test_end_to_end(self):
        company_id = add_company(
            domain="e2e-test.com",
            name="E2E Test",
            industry="Manufacturing",
            employee_count=1000,
            country="NL",
        )
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE companies SET status = 'qualified', icp_score = 80 WHERE id = ?", (company_id,))
        conn.commit()
        conn.close()

        signal_id = add_signal(
            company_id=company_id,
            company_domain="e2e-test.com",
            signal_type="icp_match",
            signal_summary="ICP fallback signal",
            signal_score=55,
            signal_hash="hash-e2e-test",
            signal_source="Internal",
            signal_date=datetime.now().isoformat(),
        )
        lead_id = add_lead(
            company_id=company_id,
            company_domain="e2e-test.com",
            first_name="Mila",
            last_name="Peters",
            email="mila@e2e-test.com",
            job_title="Head of Data",
            signal_id=signal_id,
        )

        QualificationAgent().process_all_leads()

        with mock.patch.object(
            PersonalizationAgent,
            "generate_email_with_trace",
            return_value=self._make_generation_outcome(
                lead_id=lead_id,
                company_id=company_id,
                company_name="E2E Test",
                signal_type="icp_match",
                signal_source="signal",
                generation_path="signal_path",
            ),
        ):
            generated, stored = PersonalizationAgent().process_signal_ready_leads()
            self.assertEqual(generated, 1)
            self.assertEqual(stored, 1)

        with mock.patch.object(OrchestrationAgent, "post_slack_review_notification", return_value=True):
            OrchestrationAgent().run_orchestration_pipeline()

        self.assertEqual(
            self._count("emails", "review_status = 'pending_slack_review' AND status = 'draft'"),
            1,
        )
if __name__ == "__main__":
    # Runs the DB-backed integration tests that remain in this file.
    # Prospecting logic now lives in the v2 suites:
    #   pytest tests/test_pipeline_v2_modules.py
    #   pytest tests/test_pipeline_v2_prospecting.py
    print("\n🧪 Running V4 Pipeline Tests\n")
    print("=" * 70)
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(PipelineTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print("=" * 70)
    if result.wasSuccessful():
        print("✅ All tests passed!")
    else:
        print("❌ Some tests failed.")
        raise SystemExit(1)
