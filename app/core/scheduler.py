"""
SalesAgent V4 — Scheduler Configuration
APScheduler setup for weekly + daily jobs in the active pipeline.

Job schedule:
  Monday 06:30 - Prospecting
  Daily 07:00 - Signal Discovery (+ Company Detection)
  Daily 08:00 - Contact Discovery
  Daily 14:00 - Signal Agent (engagement triggers)
  Daily 17:15 - Follow-Up Agent (time-based silence checks)
  Daily 17:20 - Stale Reserved Signal Recovery
  Daily 17:00 - Conversation Agent
  Daily 17:30 - Dormant Scanner
  Daily 23:55 - Daily Digest
  Daily 00:05 - Plan random outreach run within configured send window

Execution model: APScheduler with SQLite persistent job store
"""

import os
import logging
import random
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.executors.pool import ThreadPoolExecutor
from config import DATA_DIR, SEND_WINDOW_START, SEND_WINDOW_END, SCHEDULER_TIMEZONE

logger = logging.getLogger(__name__)


class V4Scheduler:
    """APScheduler wrapper for V4 daily jobs."""

    def __init__(self):
        """Initialize scheduler with SQLite job store."""
        self.timezone = ZoneInfo(SCHEDULER_TIMEZONE)
        self.scheduler = BackgroundScheduler(timezone=self.timezone)
        self.setup_executors()
        self.setup_job_store()

    @staticmethod
    def _parse_time(time_value: str) -> tuple[int, int]:
        """Parse HH:MM string into hour and minute."""
        hour, minute = time_value.split(":")
        return int(hour), int(minute)

    def _pick_outreach_run_datetime(self) -> datetime:
        """Pick the next outreach run in the local random window 08:45-10:15."""
        start_hour, start_minute = self._parse_time(SEND_WINDOW_START)
        end_hour, end_minute = self._parse_time(SEND_WINDOW_END)

        now = datetime.now(self.timezone)
        run_date = now.date()

        start_total = start_hour * 60 + start_minute
        end_total = end_hour * 60 + end_minute

        random_total = random.randint(start_total, end_total)
        run_hour = random_total // 60
        run_minute = random_total % 60

        run_datetime = datetime(
            year=run_date.year,
            month=run_date.month,
            day=run_date.day,
            hour=run_hour,
            minute=run_minute,
            tzinfo=self.timezone,
        )

        if run_datetime <= now:
            next_day = run_date + timedelta(days=1)
            run_datetime = datetime(
                year=next_day.year,
                month=next_day.month,
                day=next_day.day,
                hour=run_hour,
                minute=run_minute,
                tzinfo=self.timezone,
            )

        return run_datetime

    def setup_executors(self):
        """Configure thread pool for job execution."""
        self.scheduler.configure(
            executors={"default": ThreadPoolExecutor(max_workers=4)},
            job_defaults={
                "coalesce": True,
                "max_instances": 1,
                "misfire_grace_time": 300,
            },
        )

    def setup_job_store(self):
        """Configure job store."""
        # Disabled for Phase 1 launch: keep default in-memory store to avoid
        # serialization issues with bound instance methods.
        return

    def run_prospecting_job(self):
        """Run weekly prospecting via Lusha (maandag 06:30, gratis search)."""
        from app.pipeline_v2.prospecting.flow import run_prospecting

        logger.info("▶️ Running scheduled job: prospecting (weekly)")
        run_prospecting()

    def run_signal_discovery_job(self):
        """Run daily signal discovery stage."""
        from app.workflows.company_gate.discovery_gate import CompanyDetectionAgent
        from app.workflows.signal_discovery.discovery import SignalDiscoveryAgent

        logger.info("▶️ Running scheduled job: signal_discovery")
        SignalDiscoveryAgent().run_discovery_pipeline()
        CompanyDetectionAgent().run_detection_pipeline()

    def run_reply_handling_job(self):
        """Run daily reply handling stage."""
        from app.agents.conversation_agent import ConversationAgent

        logger.info("▶️ Running scheduled job: reply_handling")
        ConversationAgent().run()

    def run_signal_agent_job(self):
        """Run daily behavior trigger checks."""
        from app.agents.signal_agent import SignalAgent

        logger.info("▶️ Running scheduled job: signal_agent")
        SignalAgent().run()

    def run_follow_up_agent_job(self):
        """Run daily time-based follow-up checks."""
        from app.agents.followup_agent import FollowUpAgent

        logger.info("▶️ Running scheduled job: follow_up_agent")
        FollowUpAgent().run()

    def run_dormant_scanner_job(self):
        """Run daily dormant scanner stage."""
        from app.modules.dormant_scanner import DormantScanner

        logger.info("▶️ Running scheduled job: dormant_scanner")
        DormantScanner().run()

    def run_stale_reserved_signal_recovery_job(self):
        """Release stale reserved signals that are no longer backed by active emails."""
        from app.domain.signals.recovery import cleanup_stale_reserved_signals

        logger.info("▶️ Running scheduled job: stale_reserved_signal_recovery")
        try:
            stats = cleanup_stale_reserved_signals()
        except Exception:
            logger.exception("❌ Failed scheduled job: stale_reserved_signal_recovery")
            return None

        logger.info(
            "📊 stale_reserved_signal_recovery checked=%s active=%s released=%s skipped=%s",
            stats.get("checked", 0),
            stats.get("active", 0),
            stats.get("released", 0),
            stats.get("skipped", 0),
        )
        logger.info("✅ Completed scheduled job: stale_reserved_signal_recovery")
        return stats

    def run_daily_digest_job(self):
        """Post daily Slack digest."""
        from monitoring.daily_digest import post_daily_digest

        logger.info("▶️ Running scheduled job: daily_digest")
        post_daily_digest()

    def run_contact_discovery_job(self):
        """Run daily contact discovery before outreach."""
        from app.workflows.contact_discovery.discovery import ContactDiscoveryAgent

        logger.info("▶️ Running scheduled job: contact_discovery")
        ContactDiscoveryAgent().run_discovery_pipeline()

    def run_outreach_job(self):
        """Run outreach stage inside the random send window."""
        from app.agents.personalization_agent import PersonalizationAgent
        from app.agents.orchestration_agent import OrchestrationAgent
        from app.workflows.contact_discovery.discovery import ContactDiscoveryAgent
        from app.workflows.lead_qualification.qualification import QualificationAgent
        from config import OUTREACH_MODE, get_active_countries

        logger.info("▶️ Running scheduled job: outreach")
        print(f"[outreach] mode={OUTREACH_MODE} active_countries={get_active_countries()}")
        contact_discovery = ContactDiscoveryAgent()
        if contact_discovery.has_pending_work():
            logger.info("🔎 Outreach pre-step: running contact_discovery for pending companies")
            contact_discovery.run_discovery_pipeline()
        QualificationAgent().run_qualification_pipeline()
        PersonalizationAgent().run_personalization_pipeline()
        orchestration = OrchestrationAgent()
        orchestration.run_orchestration_pipeline()
        orchestration.run_send_pipeline()

    def schedule_daily_outreach_window(self):
        """Schedule the next outreach execution at a random local time in the send window."""
        run_datetime = self._pick_outreach_run_datetime()
        job_id = f"outreach_window_{run_datetime.date().isoformat()}"
        self.scheduler.add_job(
            self.run_outreach_job,
            trigger="date",
            run_date=run_datetime,
            id=job_id,
            replace_existing=True,
        )
        logger.info(
            "📬 Outreach scheduled at random local time: %s",
            run_datetime.strftime("%Y-%m-%d %H:%M %Z"),
        )

    def schedule_all_jobs(self):
        """Register all daily V4 jobs."""
        self.scheduler.add_job(
            self.run_prospecting_job,
            trigger="cron",
            day_of_week="mon",
            hour=6,
            minute=30,
            id="prospecting_weekly",
            replace_existing=True,
        )

        self.scheduler.add_job(
            self.run_signal_discovery_job,
            trigger="cron",
            hour=7,
            minute=0,
            id="signal_discovery_daily",
            replace_existing=True,
        )

        self.scheduler.add_job(
            self.run_contact_discovery_job,
            trigger="cron",
            hour=8,
            minute=0,
            id="contact_discovery_daily",
            replace_existing=True,
        )

        # Disabled for Phase 1 launch

        self.scheduler.add_job(
            self.run_signal_agent_job,
            trigger="cron",
            hour=14,
            minute=0,
            id="signal_agent_daily",
            replace_existing=True,
        )

        self.scheduler.add_job(
            self.run_follow_up_agent_job,
            trigger="cron",
            hour=17,
            minute=15,
            id="follow_up_agent_daily",
            replace_existing=True,
        )

        self.scheduler.add_job(
            self.run_dormant_scanner_job,
            trigger="cron",
            hour=17,
            minute=30,
            id="dormant_scanner_daily",
            replace_existing=True,
        )

        self.scheduler.add_job(
            self.run_stale_reserved_signal_recovery_job,
            trigger="cron",
            hour=17,
            minute=20,
            id="stale_reserved_signal_recovery_daily",
            replace_existing=True,
        )

        self.scheduler.add_job(
            self.run_daily_digest_job,
            trigger="cron",
            hour=23,
            minute=55,
            id="daily_digest_daily",
            replace_existing=True,
        )

        # Re-pick a random outreach send time every day.
        self.scheduler.add_job(
            self.schedule_daily_outreach_window,
            trigger="cron",
            hour=0,
            minute=5,
            id="schedule_outreach_window_daily",
            replace_existing=True,
        )

        # Ensure the current/next day outreach window is already planned on startup.
        self.schedule_daily_outreach_window()
        logger.info("✅ Daily scheduler jobs registered")

    def start(self):
        """Start the scheduler."""
        if not self.scheduler.running:
            self.scheduler.start()
            logger.info("✅ V4 Scheduler started")

    def stop(self):
        """Stop the scheduler."""
        if self.scheduler.running:
            self.scheduler.shutdown()
            logger.info("🛑 V4 Scheduler stopped")
