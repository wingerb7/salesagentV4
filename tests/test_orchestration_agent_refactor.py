import os
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from datetime import date, datetime

import config
from app.domain.email.bounce_monitor import BounceMonitor
from app.domain.email.send_scheduler import EmailSendScheduler
from app.workflows.email_sending.sender import EmailSenderWorkflow


@contextmanager
def _db_connection_factory(path: str):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _build_send_db(path: str):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.executescript(
        """
        CREATE TABLE companies (
            id INTEGER PRIMARY KEY,
            country TEXT
        );

        CREATE TABLE leads (
            id INTEGER PRIMARY KEY,
            company_id INTEGER,
            email TEXT,
            first_name TEXT,
            priority_score INTEGER
        );

        CREATE TABLE emails (
            id INTEGER PRIMARY KEY,
            lead_id INTEGER,
            company_id INTEGER,
            signal_id INTEGER,
            subject TEXT,
            body_text TEXT,
            status TEXT,
            review_status TEXT,
            scheduled_at TEXT,
            sent_at TEXT,
            tracking_pixel TEXT,
            updated_at TEXT
        );

        CREATE TABLE events (
            id INTEGER PRIMARY KEY,
            event_type TEXT,
            occurred_at TEXT
        );
        """
    )
    conn.commit()
    conn.close()


class _FixedRandom:
    def __init__(self, value: int):
        self.value = value

    def randint(self, start: int, end: int) -> int:
        return max(start, min(end, self.value))


class TestOrchestrationModules(unittest.TestCase):
    def test_send_scheduler_assigns_next_preferred_send_window(self):
        scheduler = EmailSendScheduler(
            start_date=datetime(2026, 4, 1),
            today=date(2026, 4, 6),  # Monday
            warmup_schedule={1: 5, 2: 15, 3: 30, 4: 50},
            geo_distribution={"NL": 0.6, "DE": 0.4},
            send_window_start="08:45",
            send_window_end="10:15",
            preferred_send_days=(1, 2, 3),
            random_module=_FixedRandom((9 * 60) + 5),
        )

        send_window = scheduler.assign_send_window({"country": "NL"})

        self.assertEqual(send_window, "2026-04-07 09:05:00")
        self.assertEqual(scheduler.calculate_daily_limit(test_mode=False), 0)
        self.assertEqual(scheduler.calculate_daily_limit(test_mode=True), 5)

    def test_legacy_send_limit_helper_matches_warmup_schedule(self):
        self.assertEqual(config.get_daily_send_limit(date(2026, 3, 16)), 5)
        self.assertEqual(config.get_daily_send_limit(date(2026, 3, 23)), 15)
        self.assertEqual(config.get_daily_send_limit(date(2026, 3, 30)), 30)
        self.assertEqual(config.get_daily_send_limit(date(2026, 4, 7)), 50)

    def test_bounce_monitor_pauses_when_rate_exceeds_threshold(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "orchestration.sqlite")
            _build_send_db(db_path)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.executemany(
                    "INSERT INTO emails (id, status, scheduled_at, sent_at) VALUES (?, 'sent', datetime('now'), datetime('now'))",
                    [(1,), (2,), (3,), (4,), (5,), (6,), (7,), (8,), (9,), (10,)],
                )
                cursor.execute(
                    "INSERT INTO events (id, event_type, occurred_at) VALUES (1, 'bounce', datetime('now'))"
                )

            monitor = BounceMonitor(db_connection_factory=lambda: _db_connection_factory(db_path))
            self.assertTrue(monitor.check_bounce_rate())

    def test_sender_workflow_renders_greeting_once_without_tracking_pixel_injection(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "orchestration.sqlite")
            _build_send_db(db_path)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("INSERT INTO companies (id, country) VALUES (1, 'NL')")
                cursor.execute(
                    """
                    INSERT INTO leads (id, company_id, email, first_name, priority_score)
                    VALUES (1, 1, 'mila@example.com', 'Mila', 90)
                    """
                )
                cursor.execute(
                    """
                    INSERT INTO emails
                    (id, lead_id, company_id, subject, body_text, status, review_status, scheduled_at, tracking_pixel)
                    VALUES (1, 1, 1, 'Hello', 'Body text', 'queued', 'auto_approved', datetime('now', '-1 minute'), NULL)
                    """
                )

            sent_payloads = []

            def fake_send_email(**kwargs):
                sent_payloads.append(kwargs)
                return True, "<msg-1>"

            sender = EmailSenderWorkflow(db_connection_factory=lambda: _db_connection_factory(db_path))
            queued_count, sent_count, failed_count = sender.process_queued_emails(
                daily_limit=5,
                body_starts_with_greeting_fn=sender.body_starts_with_greeting,
                send_email_fn=fake_send_email,
            )

            self.assertEqual((queued_count, sent_count, failed_count), (1, 1, 0))
            self.assertNotIn("tracking_pixel", sent_payloads[0])
            self.assertIn("<p>Hi Mila,</p>", sent_payloads[0]["body"])
            self.assertIn("Body text", sent_payloads[0]["body"])

            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT tracking_pixel FROM emails WHERE id = 1")
                self.assertIsNone(cursor.fetchone()[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
