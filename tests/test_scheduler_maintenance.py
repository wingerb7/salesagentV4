from __future__ import annotations

import unittest
from unittest import mock

from app.core.scheduler import V4Scheduler


class TestSchedulerMaintenance(unittest.TestCase):
    def test_daily_scheduler_registers_stale_reserved_signal_recovery_job(self):
        scheduler = V4Scheduler()
        scheduler.scheduler = mock.Mock()

        with mock.patch.object(V4Scheduler, "schedule_daily_outreach_window", return_value=None):
            scheduler.schedule_all_jobs()

        add_job_calls = scheduler.scheduler.add_job.call_args_list
        recovery_call = next(
            call
            for call in add_job_calls
            if call.kwargs.get("id") == "stale_reserved_signal_recovery_daily"
        )

        self.assertEqual(recovery_call.kwargs["trigger"], "cron")
        self.assertEqual(recovery_call.kwargs["hour"], 17)
        self.assertEqual(recovery_call.kwargs["minute"], 20)

    def test_stale_reserved_signal_recovery_job_logs_success(self):
        scheduler = V4Scheduler()

        with (
            mock.patch("app.domain.signals.recovery.cleanup_stale_reserved_signals", return_value={
                "checked": 3,
                "active": 1,
                "released": 1,
                "skipped": 1,
            }),
            mock.patch("app.core.scheduler.logger") as logger_mock,
        ):
            stats = scheduler.run_stale_reserved_signal_recovery_job()

        self.assertEqual(
            stats,
            {"checked": 3, "active": 1, "released": 1, "skipped": 1},
        )
        logger_mock.info.assert_any_call("▶️ Running scheduled job: stale_reserved_signal_recovery")
        logger_mock.info.assert_any_call(
            "📊 stale_reserved_signal_recovery checked=%s active=%s released=%s skipped=%s",
            3,
            1,
            1,
            1,
        )
        logger_mock.info.assert_any_call("✅ Completed scheduled job: stale_reserved_signal_recovery")

    def test_stale_reserved_signal_recovery_job_isolated_failure(self):
        scheduler = V4Scheduler()

        with (
            mock.patch("app.domain.signals.recovery.cleanup_stale_reserved_signals", side_effect=RuntimeError("boom")),
            mock.patch("app.core.scheduler.logger") as logger_mock,
        ):
            stats = scheduler.run_stale_reserved_signal_recovery_job()

        self.assertIsNone(stats)
        logger_mock.info.assert_any_call("▶️ Running scheduled job: stale_reserved_signal_recovery")
        logger_mock.exception.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
