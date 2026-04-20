from __future__ import annotations

from datetime import datetime
from typing import Dict, Optional, Tuple

from config import AUTO_SEND_THRESHOLD, DB_PATH, ICP_COUNTRIES, ICP_INDUSTRIES
from app.core.database import get_connection
from app.domain.icp import policy as icp_policy
from app.domain.leads import priority_scoring, repair, routing
from app.domain.state_machine import set_lead_status


class LeadQualificationWorkflow:
    """Workflow shell for downstream lead qualification."""

    def __init__(
        self,
        *,
        db_path: str,
        weights: dict[str, float],
        tier_1_threshold: int,
        auto_send_threshold: int,
        icp_countries: set[str],
        icp_industry_keywords: list[str],
    ):
        self.db_path = db_path
        self.weights = dict(weights)
        self.tier_1_threshold = int(tier_1_threshold)
        self.auto_send_threshold = int(auto_send_threshold or 0)
        self.icp_countries = set(icp_countries)
        self.icp_industry_keywords = list(icp_industry_keywords)
        self.stats = {
            "leads_processed": 0,
            "signal_ready": 0,
            "dormant": 0,
            "auto_send_eligible": 0,
            "mode_1_review": 0,
            "invalid_signal_ready_repaired": 0,
            "signal_ready_reclassified": 0,
        }
        self.decision_trace: list[dict] = []
        self._latest_component_by_lead: dict[int, priority_scoring.LeadPriorityComponents] = {}

    def repair_signal_ready_without_email(self) -> int:
        return repair.repair_signal_ready_without_email()

    def repair_signal_ready_with_sent_email(self, target_status: str = "emailed") -> int:
        return repair.repair_signal_ready_with_sent_email(target_status=target_status)

    def score_lead(self, lead_id: int) -> Optional[int]:
        """
        Calculate priority_score for a lead.
        """
        components = self._score_components_for_lead(lead_id)
        if components is None:
            return None
        self._latest_component_by_lead[lead_id] = components
        return components.final_priority_score

    def _score_components_for_lead(
        self,
        lead_id: int,
    ) -> Optional[priority_scoring.LeadPriorityComponents]:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT l.id, l.company_id, l.priority_score, l.signal_id, l.found_via_lusha_at,
                   c.icp_score, c.employee_count, c.industry, c.country,
                   c.status, c.icp_segment
            FROM leads l
            JOIN companies c ON l.company_id = c.id
            WHERE l.id = ?
            """,
            (lead_id,),
        )
        lead_row = cursor.fetchone()
        if not lead_row:
            conn.close()
            return None

        (
            _lead_id,
            _company_id,
            _existing_priority_score,
            signal_id,
            found_via_lusha_at,
            icp_score,
            employees,
            industry,
            country,
            company_status,
            icp_segment,
        ) = lead_row

        cursor.execute(
            """
            SELECT signal_type, signal_score, detected_at, signal_date
            FROM signals
            WHERE id = ?
            """,
            (signal_id,),
        )
        signal_row = cursor.fetchone()
        conn.close()
        if signal_row:
            signal_type, signal_score, detected_at, signal_date = signal_row
            event_date = signal_date if signal_date else detected_at
        else:
            signal_type = "no_signal_fallback"
            signal_score = 0
            event_date = found_via_lusha_at or datetime.now().isoformat()

        company_data = {
            "employee_count": employees,
            "industry": industry,
            "country": country,
            "icp_score": icp_score,
            "status": company_status,
            "icp_segment": icp_segment,
        }
        signal_data = {
            "signal_type": signal_type,
            "signal_score": signal_score,
            "event_date": event_date,
        }
        return priority_scoring.build_priority_components(
            company_data,
            signal_data,
            weights=self.weights,
            icp_countries=self.icp_countries,
            icp_industry_keywords=self.icp_industry_keywords,
        )

    def _stored_icp_component(self, company_data: Dict) -> Optional[int]:
        return priority_scoring.stored_icp_component(company_data)

    def resolve_icp_component(self, company_data: Dict) -> int:
        return priority_scoring.resolve_icp_component(
            company_data,
            icp_countries=self.icp_countries,
            icp_industry_keywords=self.icp_industry_keywords,
        )

    def calculate_icp_score(self, company_data: Dict) -> int:
        return priority_scoring.calculate_icp_score(
            company_data,
            icp_countries=self.icp_countries,
            icp_industry_keywords=self.icp_industry_keywords,
        )

    def _calculate_rank_support_icp_fallback(self, company_data: Dict) -> int:
        return priority_scoring.calculate_rank_support_icp_fallback(
            company_data,
            icp_countries=self.icp_countries,
            icp_industry_keywords=self.icp_industry_keywords,
        )

    def calculate_timing_score(self, signal_date: str) -> float:
        return priority_scoring.calculate_timing_score(signal_date)

    def _parse_datetime(self, value):
        return priority_scoring.parse_datetime(value)

    def preview_lead_decision(self, lead_id: int, signal_type: str) -> Optional[dict]:
        """
        Return the score components and routing outcome without mutating the DB.
        """
        components = self._score_components_for_lead(lead_id)
        if components is None:
            return None

        decision = routing.route_priority_score(
            priority_score=components.final_priority_score,
            signal_type=signal_type,
            tier_1_threshold=self.tier_1_threshold,
            auto_send_threshold=self.auto_send_threshold,
        )
        return {
            "lead_id": lead_id,
            "icp_component": components.icp_component,
            "signal_component": components.signal_component,
            "timing_component": components.timing_component,
            "final_priority_score": components.final_priority_score,
            "route": decision.new_status,
            "route_reason": decision.route_reason,
            "signal_type": signal_type,
        }

    def route_lead(self, lead_id: int, priority_score: int, signal_type: str) -> str:
        """
        Route lead to email generation or dormant based on score and signal tier.
        """
        decision = routing.route_priority_score(
            priority_score=priority_score,
            signal_type=signal_type,
            tier_1_threshold=self.tier_1_threshold,
            auto_send_threshold=self.auto_send_threshold,
        )

        if decision.new_status == "signal_ready":
            self.stats["signal_ready"] += 1
        else:
            self.stats["dormant"] += 1

        if decision.auto_send_eligible:
            self.stats["auto_send_eligible"] += 1
        else:
            self.stats["mode_1_review"] += 1

        conn = get_connection()
        cursor = conn.cursor()
        set_lead_status(cursor, lead_id, decision.new_status)
        cursor.execute(
            """
            UPDATE leads
            SET priority_score = ?
            WHERE id = ?
            """,
            (priority_score, lead_id),
        )
        conn.commit()
        conn.close()

        components = self._latest_component_by_lead.get(lead_id)
        self.decision_trace.append(
            {
                "lead_id": lead_id,
                "icp_component": components.icp_component if components else None,
                "signal_component": components.signal_component if components else None,
                "timing_component": components.timing_component if components else None,
                "final_priority_score": priority_score,
                "route": decision.new_status,
                "route_reason": decision.route_reason,
                "signal_type": signal_type,
            }
        )
        return decision.new_status

    def process_all_leads(self) -> Tuple[int, int]:
        """
        Process all already-contactable leads through downstream qualification.
        """
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT l.id, l.signal_id, COALESCE(s.signal_type, 'no_signal_fallback')
            FROM leads l
            LEFT JOIN signals s ON l.signal_id = s.id
            WHERE l.status = 'contact_found'
              AND l.email IS NOT NULL
              AND TRIM(l.email) != ''
            ORDER BY l.found_via_lusha_at DESC
            LIMIT 100
            """
        )
        leads = cursor.fetchall()
        conn.close()

        for lead_id, _signal_id, signal_type in leads:
            self.stats["leads_processed"] += 1
            priority_score = self.score_lead(lead_id)
            if priority_score is None:
                continue
            self.route_lead(lead_id, priority_score, signal_type)

        return (self.stats["signal_ready"], self.stats["dormant"])

    def get_decision_trace(self) -> list[dict]:
        return list(self.decision_trace)

    def run_qualification_pipeline(self):
        """Run the full qualification pipeline."""
        print("\n🚀 Starting Qualification pipeline...")
        print(f"⚙️  Auto-send threshold: {self.auto_send_threshold} (0=always review)\n")

        repaired = self.repair_signal_ready_without_email()
        self.stats["invalid_signal_ready_repaired"] = repaired
        if repaired:
            print(f"🧹 Repaired invalid signal_ready leads without email: {repaired}")

        reclassified = self.repair_signal_ready_with_sent_email()
        self.stats["signal_ready_reclassified"] = reclassified
        if reclassified:
            print(f"[repair] signal_ready_leads_reclassified count={reclassified} target_status=emailed")

        self.process_all_leads()

        print("📊 Qualification Statistics:")
        print(f"  ✓ Leads processed: {self.stats['leads_processed']}")
        print(f"  ✓ Invalid signal_ready repaired: {self.stats['invalid_signal_ready_repaired']}")
        print(f"  ✓ Signal_ready reclassified: {self.stats['signal_ready_reclassified']}")
        print(f"  ✓ Signal ready: {self.stats['signal_ready']}")
        print(f"  ✓ Dormant: {self.stats['dormant']}")

        if self.auto_send_threshold > 0:
            print(f"  ✓ Auto-send eligible (≥{self.auto_send_threshold}): {self.stats['auto_send_eligible']}")
            print(f"  ✓ Mode 1 review: {self.stats['mode_1_review']}")
        else:
            print("  ✓ All leads → Mode 1 review (manual approval required)")

        if self.decision_trace:
            print("  ✓ Decision trace captured for lead qualification inspection")

        print("\n✅ Qualification pipeline complete!\n")


class QualificationAgent(LeadQualificationWorkflow):
    """Configured runtime owner for lead qualification."""

    WEIGHTS = {
        "icp_score": 0.50,
        "signal_score": 0.35,
        "timing_score": 0.15,
    }
    TIER_1_THRESHOLD = 70
    AUTO_SEND_THRESHOLD = AUTO_SEND_THRESHOLD or 0
    ICP_COUNTRIES = {country.upper() for country in ICP_COUNTRIES}
    ICP_INDUSTRY_KEYWORDS = icp_policy.build_icp_industry_keywords(ICP_INDUSTRIES)

    def __init__(self):
        super().__init__(
            db_path=DB_PATH,
            weights=self.WEIGHTS,
            tier_1_threshold=self.TIER_1_THRESHOLD,
            auto_send_threshold=self.AUTO_SEND_THRESHOLD,
            icp_countries=self.ICP_COUNTRIES,
            icp_industry_keywords=self.ICP_INDUSTRY_KEYWORDS,
        )


if __name__ == "__main__":
    QualificationAgent().run_qualification_pipeline()
