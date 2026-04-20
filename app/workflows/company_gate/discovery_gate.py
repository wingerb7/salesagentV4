from __future__ import annotations

from typing import Dict, List, Tuple

from config import (
    COMPANY_CONTACT_LIMIT,
    DB_PATH,
    ICP_INDUSTRIES,
    ICP_MIN_EMPLOYEES,
    get_active_countries,
)
from app.core.database import get_connection
from app.domain.companies import signal_gate, website_summary
from app.domain.icp import policy as icp_policy


class CompanyGateWorkflow:
    """Workflow shell for post-signal company gating."""

    def __init__(self, *, db_path: str, icp_config: dict):
        self.db_path = db_path
        self.icp_config = dict(icp_config)
        self.stats = {
            "signals_processed": 0,
            "companies_qualified": 0,
            "companies_rejected": 0,
            "website_enriched": 0,
            "rejections_by_reason": {},
            "downstream_country_gate_skipped": 0,
            "downstream_industry_gate_skipped": 0,
            "downstream_country_gate_revalidated": 0,
            "downstream_industry_gate_revalidated": 0,
            "downstream_validation_required": 0,
            "downstream_revalidation_required": 0,
            "validation_mode_counts": {},
        }

    def process_signal(self, signal_id: int) -> bool:
        """
        Process a signal through the post-signal company gate.
        """
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT id, company_id, company_domain, signal_type, signal_score
            FROM signals
            WHERE id = ?
            """,
            (signal_id,),
        )
        signal_row = cursor.fetchone()
        if not signal_row:
            conn.close()
            return False

        signal_id, company_id, domain, signal_type, signal_score = signal_row
        del domain, signal_type, signal_score

        cursor.execute(
            """
            SELECT id, domain, name, industry, employee_count, country, website,
                   icp_qualified, icp_score, status
            FROM companies
            WHERE id = ?
            """,
            (company_id,),
        )
        company_row = cursor.fetchone()
        conn.close()
        if not company_row:
            return False

        company_data = {
            "id": company_row[0],
            "domain": company_row[1],
            "name": company_row[2],
            "industry": company_row[3],
            "employee_count": company_row[4],
            "country": company_row[5],
            "website": company_row[6],
            "icp_qualified": company_row[7],
            "icp_score": company_row[8],
            "status": company_row[9],
        }

        self.stats["signals_processed"] += 1

        gate_decision = signal_gate.evaluate_signal_company_gate_with_diagnostics(
            company_data,
            icp_config=self.icp_config,
        )
        passes_company_gate = gate_decision.should_pass
        rejection_reasons = list(gate_decision.rejection_reasons)
        self.stats["validation_mode_counts"][gate_decision.validation_mode] = (
            self.stats["validation_mode_counts"].get(gate_decision.validation_mode, 0) + 1
        )
        if gate_decision.validation_mode == "skipped_due_to_upstream_acceptance":
            self.stats["downstream_country_gate_skipped"] += 1
            self.stats["downstream_industry_gate_skipped"] += 1
        elif gate_decision.validation_mode == "revalidated_due_to_missing_upstream_metadata":
            self.stats["downstream_validation_required"] += 1
            self.stats["downstream_revalidation_required"] += 1
            self.stats["downstream_country_gate_revalidated"] += 1
            self.stats["downstream_industry_gate_revalidated"] += 1
        elif gate_decision.validation_mode == "revalidated_due_to_new_evidence":
            self.stats["downstream_validation_required"] += 1
            self.stats["downstream_revalidation_required"] += 1
            self.stats["downstream_country_gate_revalidated"] += 1
            self.stats["downstream_industry_gate_revalidated"] += 1

        if not passes_company_gate:
            if "country_rejected" in gate_decision.diagnostic_notes:
                print("[company-detection] country_rejected -> rejected")
            self._record_rejection(signal_id, company_id, rejection_reasons)
            self.stats["companies_rejected"] += 1
            for reason in rejection_reasons:
                self.stats["rejections_by_reason"][reason] = (
                    self.stats["rejections_by_reason"].get(reason, 0) + 1
                )
            return False

        if "country_unknown" in gate_decision.diagnostic_notes:
            print("[company-detection] country_unknown -> allowed")

        if not self._check_contact_limit(company_id):
            self._record_rejection(
                signal_id,
                company_id,
                [f"Contact limit exceeded ({self.icp_config['max_contacts_per_30_days']} per 30 days)"],
            )
            self.stats["companies_rejected"] += 1
            self.stats["rejections_by_reason"]["contact_limit"] = (
                self.stats["rejections_by_reason"].get("contact_limit", 0) + 1
            )
            return False

        self._update_company_status(company_id, "qualified")

        if company_data.get("website"):
            scraped = self.scrape_company_website(company_id, company_data["website"])
            if scraped:
                self.stats["website_enriched"] += 1

        self.stats["companies_qualified"] += 1
        return True

    @staticmethod
    def _has_upstream_company_admission(company: Dict) -> bool:
        return signal_gate.has_upstream_company_admission(company)

    def evaluate_signal_company_gate(self, company: Dict) -> Tuple[bool, List[str]]:
        return signal_gate.evaluate_signal_company_gate(company, icp_config=self.icp_config)

    def check_icp_match(self, company: Dict) -> Tuple[bool, List[str]]:
        """
        Backward-compatible wrapper retained as isolated legacy surface.
        """
        return self.evaluate_signal_company_gate(company)

    def _legacy_company_admission_fallback(self, company: Dict) -> Tuple[bool, List[str]]:
        return signal_gate.legacy_company_admission_fallback(company, icp_config=self.icp_config)

    def _check_contact_limit(self, company_id: int) -> bool:
        return signal_gate.check_contact_limit(
            company_id,
            max_contacts_per_30_days=self.icp_config["max_contacts_per_30_days"],
            active_outreach_statuses=signal_gate.CONTACT_CAP_ACTIVE_OUTREACH_STATUSES,
        )

    def _record_rejection(self, signal_id: int, company_id: int, reasons: List[str]):
        del company_id
        signal_gate.record_rejection(signal_id, reasons)

    def _update_company_status(self, company_id: int, status: str):
        signal_gate.update_company_status(company_id, status)

    def scrape_company_website(self, company_id: int, website: str) -> Dict:
        return website_summary.scrape_company_website(
            company_id,
            website,
            update_company_website_data_fn=self._update_company_website_data,
        )

    def _update_company_website_data(self, company_id: int, website_summary_text: str):
        website_summary.update_company_website_data(company_id, website_summary_text)

    def process_all_new_signals(self) -> Tuple[int, int]:
        """
        Process all new signals through the post-signal company gate.
        """
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT id FROM signals
            WHERE status = 'new'
            ORDER BY detected_at ASC
            LIMIT 100
            """
        )
        signal_ids = [row[0] for row in cursor.fetchall()]
        conn.close()

        for signal_id in signal_ids:
            self.process_signal(signal_id)

        return (
            self.stats["companies_qualified"],
            self.stats["companies_rejected"],
        )

    def run_detection_pipeline(self):
        """Run the full company detection pipeline."""
        print("\n🚀 Starting Company Detection pipeline...")

        self.process_all_new_signals()

        print("\n📊 Company Detection Statistics:")
        print(f"  ✓ Signals processed (company rows resolved): {self.stats['signals_processed']}")
        print(f"  ✓ Companies qualified (final pass): {self.stats['companies_qualified']}")
        print(f"  ✓ Companies rejected (final gate or cap): {self.stats['companies_rejected']}")
        print(f"  ✓ Website enriched: {self.stats['website_enriched']}")
        print(
            f"  ✓ Downstream country gate skipped (trusted upstream, no revalidation): "
            f"{self.stats['downstream_country_gate_skipped']}"
        )
        print(
            f"  ✓ Downstream industry gate skipped (trusted upstream, no revalidation): "
            f"{self.stats['downstream_industry_gate_skipped']}"
        )
        print(
            f"  ✓ Downstream validation required (metadata/evidence gap): "
            f"{self.stats['downstream_validation_required']}"
        )
        print(
            f"  ✓ Downstream revalidation required (gate re-run): "
            f"{self.stats['downstream_revalidation_required']}"
        )

        if self.stats["validation_mode_counts"]:
            print("  Validation modes:")
            for mode, count in self.stats["validation_mode_counts"].items():
                print(f"    - {mode}: {count}")

        if self.stats["rejections_by_reason"]:
            print("\n  Rejection reasons:")
            for reason, count in self.stats["rejections_by_reason"].items():
                print(f"    - {reason}: {count}")

        print("\n✅ Company Detection pipeline complete!\n")


class CompanyDetectionAgent(CompanyGateWorkflow):
    """Configured runtime owner for company gating."""

    ICP_CONFIG = {
        "min_employees": ICP_MIN_EMPLOYEES,
        "target_industries": icp_policy.build_icp_industry_keywords(ICP_INDUSTRIES),
        "target_countries": get_active_countries(),
        "exclude_keywords": ["government", "non-profit", "charity", "public sector"],
        "max_contacts_per_30_days": COMPANY_CONTACT_LIMIT,
    }

    def __init__(self):
        super().__init__(db_path=DB_PATH, icp_config=self.ICP_CONFIG)


if __name__ == "__main__":
    CompanyDetectionAgent().run_detection_pipeline()
