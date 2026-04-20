"""
SalesAgent V4 — Entry Point & Orchestrator

Main scheduler that coordinates all daily jobs via APScheduler.

Job schedule:
  Monday 06:30 - prospecting.py
  Daily 07:00 - signal_discovery.py (+ company_detection.py)
  Daily 08:00 - contact_discovery.py
  Daily send window - outreach chain (qualification + personalization + orchestration + send)
  Daily 14:00 - signal_agent.py
  Daily 17:00 - conversation_agent.py
  Daily 17:30 - dormant_scanner.py
  Daily 23:55 - daily_digest.py

Usage:
  python orchestrator.py          # Run 24/7 scheduler
  python orchestrator.py run prospecting
  python orchestrator.py reset_budget [YYYY-MM-DD] [service]
  python orchestrator.py status   # Show pipeline status

Version: 4.0
Date: 16 March 2026
"""

import sys
import os
import logging
import re
from datetime import datetime
from typing import Dict, List, Tuple

# Add root to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.core.database import init_database, get_connection
from config import (
    LOGS_DIR,
    TEST_MODE,
    DB_PATH,
    TEST_RECIPIENT_EMAIL,
    LUSHA_API_KEY,
    ANTHROPIC_API_KEY,
    EMAIL_SENDER_ADDRESS,
    EMAIL_SENDER_PASSWORD,
    SLACK_WEBHOOK_URL,
)

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - [%(levelname)s] - %(message)s",
    handlers=[
        logging.FileHandler(f"{LOGS_DIR}/orchestrator.log"),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger(__name__)


_DUPLICATE_GREETING_PREFIX = re.compile(
    r"^\s*(?:<p>\s*)?(?P<sal>(?:hi|hello|hallo)\s+[^,\n<]+,)\s*(?:</p>\s*)?(?:<p>\s*)?(?P=sal)\s*(?:</p>\s*)?",
    flags=re.IGNORECASE,
)


class SalesAgentV4:
    """Main orchestrator for V4 signal-first pipeline."""

    def __init__(self, initialize_scheduler: bool = True):
        """Initialize V4 orchestrator."""
        logger.info("=" * 70)
        logger.info("🚀 SALESAGENT V4 ORCHESTRATOR INITIALIZING")
        logger.info(f"Mode: {'🧪 TEST' if TEST_MODE else '🚀 PRODUCTION'}")
        logger.info("=" * 70)

        # Initialize database
        init_database()
        normalized = self.normalize_review_statuses()
        if normalized:
            logger.info("🔄 Normalized %s sent email(s) from review_status=auto_approved to auto_sent", normalized)
        normalized_greetings = self.normalize_duplicate_draft_greetings()
        if normalized_greetings:
            logger.info(
                "🔄 Normalized %s draft email(s) with duplicate greeting prefixes",
                normalized_greetings,
            )
        self.preflight = self.run_preflight_checks()
        self.log_preflight_report(self.preflight)

        # Initialize scheduler (only needed for daemon mode)
        self.scheduler = None
        if initialize_scheduler:
            try:
                from app.core.scheduler import V4Scheduler

                self.scheduler = V4Scheduler()
                self.scheduler.schedule_all_jobs()
            except Exception as e:
                logger.warning(f"Scheduler unavailable ({e}). 'run' and 'status' still work.")

    @staticmethod
    def normalize_review_statuses() -> int:
        """
        One-time data hygiene for historical label mismatch.

        Returns:
            Number of rows updated.
        """
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE emails
            SET review_status = 'auto_sent'
            WHERE status = 'sent'
              AND review_status = 'auto_approved'
            """
        )
        updated = cursor.rowcount or 0
        conn.commit()
        conn.close()
        return updated

    @staticmethod
    def _normalize_duplicate_greeting_prefix(body_text: str) -> str:
        """
        Collapse duplicated salutation prefixes, e.g.:
        'Hi Bart, Hi Bart,' -> 'Hi Bart,'
        '<p>Hi Bart,</p><p>Hi Bart,</p>' -> '<p>Hi Bart,</p>'
        """
        if not body_text:
            return body_text

        match = _DUPLICATE_GREETING_PREFIX.match(body_text)
        if not match:
            return body_text

        salutation = match.group("sal").strip()
        has_html_greeting = "<p" in match.group(0).lower()
        prefix = f"<p>{salutation}</p>\n" if has_html_greeting else f"{salutation}\n"
        remainder = body_text[match.end():].lstrip()
        return f"{prefix}{remainder}" if remainder else prefix.strip()

    @classmethod
    def normalize_duplicate_draft_greetings(cls) -> int:
        """
        One-time/idempotent hygiene pass:
        normalize duplicate greeting prefixes on existing draft emails.

        Returns:
            Number of draft rows updated.
        """
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT id, body_text
            FROM emails
            WHERE status = 'draft'
              AND body_text IS NOT NULL
            """
        )
        rows = cursor.fetchall()

        updated = 0
        updated_at = datetime.now().isoformat()
        for row in rows:
            email_id = row["id"]
            original_body = row["body_text"] or ""
            normalized_body = cls._normalize_duplicate_greeting_prefix(original_body)
            if normalized_body != original_body:
                cursor.execute(
                    """
                    UPDATE emails
                    SET body_text = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (normalized_body, updated_at, email_id),
                )
                updated += 1

        conn.commit()
        conn.close()
        return updated

    @staticmethod
    def run_preflight_checks() -> Dict[str, List[str]]:
        """
        Run startup checks for critical runtime prerequisites.

        Returns:
            Dict with keys: errors, warnings
        """
        errors: List[str] = []
        warnings: List[str] = []

        # DB path sanity
        db_dir = os.path.dirname(DB_PATH) or "."
        if not os.path.isdir(db_dir):
            errors.append(f"Database directory does not exist: {db_dir}")
        elif not os.access(db_dir, os.W_OK):
            errors.append(f"Database directory not writable: {db_dir}")

        # DB connectivity sanity
        try:
            conn = get_connection()
            conn.execute("SELECT 1")
            conn.close()
        except Exception as exc:
            errors.append(f"Database connection failed: {exc}")

        # Scheduler dependency availability
        try:
            import apscheduler  # noqa: F401
        except Exception as exc:
            warnings.append(f"APScheduler unavailable ({exc}) — scheduler mode disabled")

        # Environment sanity
        if TEST_MODE and not TEST_RECIPIENT_EMAIL:
            errors.append("TEST_MODE is enabled but TEST_RECIPIENT_EMAIL is empty")

        if not LUSHA_API_KEY:
            warnings.append("LUSHA_API_KEY missing — prospecting/contact discovery will fail")
        if not ANTHROPIC_API_KEY:
            warnings.append("ANTHROPIC_API_KEY missing — personalization/conversation will fail")
        if not EMAIL_SENDER_ADDRESS or not EMAIL_SENDER_PASSWORD:
            warnings.append("EMAIL sender credentials missing — send pipeline will fail")
        if not SLACK_WEBHOOK_URL:
            warnings.append("SLACK_WEBHOOK_URL missing — Slack alerts/review notifications disabled")

        return {"errors": errors, "warnings": warnings}

    @staticmethod
    def log_preflight_report(report: Dict[str, List[str]]):
        """Log preflight results in a compact format."""
        errors = report.get("errors", [])
        warnings = report.get("warnings", [])
        if not errors and not warnings:
            logger.info("✅ Preflight checks passed")
            return
        if warnings:
            for item in warnings:
                logger.warning("⚠️  Preflight warning: %s", item)
        if errors:
            for item in errors:
                logger.error("❌ Preflight error: %s", item)

    def run_scheduler(self):
        """Run 24/7 scheduler."""
        if not self.scheduler:
            raise RuntimeError("Scheduler is not available. Install APScheduler dependencies first.")
        logger.info("📅 Starting V4 scheduler...")
        self.scheduler.start()

        try:
            # Keep running
            import time
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            logger.info("⏹️  Shutting down...")
            self.scheduler.stop()

    def _snapshot_counts(self) -> Dict[str, int]:
        """Capture lightweight pipeline counters for stage-level observability."""
        conn = get_connection()
        cursor = conn.cursor()
        counters = {}
        for table in ("companies", "signals", "leads", "emails", "events", "replies"):
            cursor.execute(f"SELECT COUNT(*) FROM {table}")
            counters[table] = cursor.fetchone()[0]
        conn.close()
        return counters

    @staticmethod
    def _log_stage_metrics(stage: str, before: Dict[str, int], after: Dict[str, int], duration_s: float, status: str):
        """Log stage in/out deltas and duration."""
        deltas = {key: after.get(key, 0) - before.get(key, 0) for key in after.keys()}
        delta_parts = ", ".join(f"{k}:{v:+d}" for k, v in sorted(deltas.items()))
        logger.info(
            "📈 Stage metrics | stage=%s status=%s duration=%.2fs | delta[%s]",
            stage,
            status,
            duration_s,
            delta_parts,
        )

    def _run_stage_impl(self, stage: str):
        """Execute a stage without metric wrappers."""
        if stage == "prospecting":
            from app.pipeline_v2.prospecting.flow import run_prospecting

            run_prospecting()
            return

        if stage == "signal_discovery":
            from app.workflows.company_gate.discovery_gate import CompanyDetectionAgent
            from app.workflows.signal_discovery.discovery import SignalDiscoveryAgent

            SignalDiscoveryAgent().run_discovery_pipeline()
            CompanyDetectionAgent().run_detection_pipeline()
            return

        if stage == "contact_discovery":
            from app.workflows.contact_discovery.discovery import ContactDiscoveryAgent

            ContactDiscoveryAgent().run_discovery_pipeline()
            return

        if stage == "outreach":
            from app.agents.personalization_agent import PersonalizationAgent
            from app.agents.orchestration_agent import OrchestrationAgent
            from app.workflows.contact_discovery.discovery import ContactDiscoveryAgent
            from app.workflows.lead_qualification.qualification import QualificationAgent

            contact_discovery = ContactDiscoveryAgent()
            if contact_discovery.has_pending_work():
                logger.info("🔎 Outreach pre-step: running contact_discovery for pending companies")
                contact_discovery.run_discovery_pipeline()
            QualificationAgent().run_qualification_pipeline()
            PersonalizationAgent().run_personalization_pipeline()
            orchestration = OrchestrationAgent()
            orchestration.run_orchestration_pipeline()
            orchestration.run_send_pipeline()
            return

        if stage in {"reply_handling", "conversation"}:
            # Disabled for Phase 1 launch
            logger.info("⏭️  reply_handling skipped (Disabled for Phase 1 launch)")
            return

        if stage in {"signal_agent", "behavior"}:
            from app.agents.signal_agent import SignalAgent

            SignalAgent().run()
            return

        if stage in {"dormant_scanner", "dormant"}:
            from app.modules.dormant_scanner import DormantScanner

            DormantScanner().run()
            return

        if stage in {"daily_digest", "digest"}:
            from monitoring.daily_digest import post_daily_digest

            post_daily_digest()
            return

        raise ValueError(
            f"Unknown stage '{stage}'. "
            "Use: signal_discovery | contact_discovery | outreach | reply_handling | signal_agent | dormant_scanner | daily_digest"
        )

    def run_once(self, job_name: str):
        """
        Run a specific high-level stage once.

        Supported stages:
        - signal_discovery: signal discovery + company detection
        - contact_discovery: contact lookup via Lusha
        - outreach: qualification + personalization + orchestration/send
        - reply_handling: conversation agent
        - signal_agent: behavior trigger checks
        - dormant_scanner: pause/reactivation scan
        - daily_digest: post Slack digest
        """
        stage = (job_name or "").strip().lower()
        logger.info(f"▶️  Running stage: {stage}")
        before = self._snapshot_counts()
        started = datetime.now()
        status = "success"
        try:
            self._run_stage_impl(stage)
        except KeyboardInterrupt:
            status = "interrupted"
            logger.warning("⏹️  Stage interrupted: %s", stage)
            raise
        except Exception:
            status = "failed"
            raise
        finally:
            after = self._snapshot_counts()
            duration_s = (datetime.now() - started).total_seconds()
            self._log_stage_metrics(stage=stage, before=before, after=after, duration_s=duration_s, status=status)

    def show_status(self):
        """Show aggregated status counts from the database."""
        logger.info("📊 Pipeline status:")

        conn = get_connection()
        cursor = conn.cursor()

        sections: List[Tuple[str, str, str]] = [
            ("companies", "status", "Company statuses"),
            ("signals", "status", "Signal statuses"),
            ("leads", "status", "Lead statuses"),
            ("emails", "status", "Email statuses"),
            ("emails", "review_status", "Email review statuses"),
        ]

        for table, column, label in sections:
            cursor.execute(
                f"""
                SELECT COALESCE({column}, 'NULL') AS status_value, COUNT(*) AS count_value
                FROM {table}
                GROUP BY {column}
                ORDER BY count_value DESC
                """
            )
            rows = cursor.fetchall()
            logger.info(f"  {label}:")
            if not rows:
                logger.info("    - none")
                continue
            for status_value, count_value in rows:
                logger.info(f"    - {status_value}: {count_value}")

        conn.close()

    @staticmethod
    def reset_budget_usage(target_date: str | None = None, service: str | None = None):
        """Reset api_usage rows for a date (default today), optionally for one service."""
        from monitoring.cost_tracker import reset_daily_usage

        deleted = reset_daily_usage(target_date=target_date, service=service)
        scope = service if service else "all services"
        date_label = target_date or "today"
        logger.info("💸 Budget usage reset: %s row(s) removed for %s on %s", deleted, scope, date_label)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else None
    orchestrator = SalesAgentV4(initialize_scheduler=(cmd is None))

    if cmd:
        if cmd == "run":
            if len(sys.argv) < 3:
                print(
                    "Usage: python orchestrator.py run "
                    "<prospecting|signal_discovery|contact_discovery|outreach|reply_handling|signal_agent|dormant_scanner|daily_digest>"
                )
                sys.exit(1)
            try:
                orchestrator.run_once(sys.argv[2])
            except KeyboardInterrupt:
                print("Run interrupted")
                sys.exit(130)
            except ValueError as e:
                print(str(e))
                sys.exit(1)
        elif cmd == "status":
            orchestrator.show_status()
        elif cmd == "reset_budget":
            # Usage:
            #   python orchestrator.py reset_budget
            #   python orchestrator.py reset_budget 2026-03-30
            #   python orchestrator.py reset_budget 2026-03-30 lusha
            target_date = sys.argv[2] if len(sys.argv) > 2 else None
            service = sys.argv[3] if len(sys.argv) > 3 else None
            orchestrator.reset_budget_usage(target_date=target_date, service=service)
        elif cmd == "preflight":
            report = orchestrator.preflight
            has_errors = bool(report.get("errors"))
            if has_errors:
                print("Preflight: FAILED")
                sys.exit(1)
            print("Preflight: OK")
        else:
            print(f"Unknown command: {cmd}")
            print(
                "Usage: python orchestrator.py "
                "[import|run <stage>|status|reset_budget [date] [service]|preflight]"
            )
    else:
        # Run scheduler
        orchestrator.run_scheduler()
