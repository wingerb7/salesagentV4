import os
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime
from unittest.mock import patch

from app.agents.signal_agent import SignalAgent
from app.domain.email.bounce_actions import BounceActionService
from app.workflows.signal_actions.trigger_runner import SignalTriggerRunner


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


def _build_signal_db(path: str):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.executescript(
        """
        CREATE TABLE leads (
            id INTEGER PRIMARY KEY,
            status TEXT,
            company_id INTEGER,
            unsubscribe_token TEXT,
            updated_at TEXT
        );

        CREATE TABLE emails (
            id INTEGER PRIMARY KEY,
            lead_id INTEGER,
            status TEXT,
            trigger_type TEXT,
            sent_at TEXT,
            updated_at TEXT,
            company_id INTEGER,
            signal_id INTEGER,
            subject TEXT,
            body_text TEXT,
            sequence_step INTEGER,
            review_status TEXT
        );

        CREATE TABLE events (
            id INTEGER PRIMARY KEY,
            email_id INTEGER,
            lead_id INTEGER,
            company_id INTEGER,
            event_type TEXT,
            occurred_at TEXT
        );

        CREATE TABLE replies (
            id INTEGER PRIMARY KEY,
            lead_id INTEGER
        );

        CREATE TABLE unsubscribe_log (
            id INTEGER PRIMARY KEY,
            lead_id INTEGER,
            company_id INTEGER,
            token TEXT,
            method TEXT,
            unsubscribed_at TEXT
        );
        """
    )
    conn.commit()
    conn.close()


class _StubTriggerEngine:
    def __init__(self):
        self.calls = []

    def create_follow_up_email(self, lead_id: int, trigger_type: str):
        self.calls.append((lead_id, trigger_type))
        return True


class _StubTriggerRunner:
    def __init__(self):
        self.triggers = _StubTriggerEngine()
        self.calls = []

    def check_all_triggers(self):
        self.calls.append("all")
        return {"clicks": [1], "opens_3x": [2], "silence_7d": [3]}


class _StubBounceActions:
    def __init__(self):
        self.unsubscribe_handler = object()
        self.calls = []

    def check_bounces(self):
        self.calls.append("bounces")
        return {"hard_bounces": 2, "soft_bounces_archived": 1}

    def check_global_bounce_rate(self):
        self.calls.append("rate")
        return True

    def pause_queued_emails(self):
        self.calls.append("pause")
        return 4


class TestSignalTriggerRunner(unittest.TestCase):
    def test_check_all_triggers_uses_shared_query_flow(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "signal.sqlite")
            _build_signal_db(db_path)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

                cursor.execute("INSERT INTO leads (id, status) VALUES (1, 'emailed')")
                cursor.execute("INSERT INTO leads (id, status) VALUES (2, 'emailed')")
                cursor.execute("INSERT INTO leads (id, status) VALUES (3, 'emailed')")
                cursor.execute("INSERT INTO leads (id, status) VALUES (4, 'emailed')")
                cursor.execute("INSERT INTO leads (id, status) VALUES (5, 'unsubscribed')")

                cursor.execute(
                    "INSERT INTO emails (id, lead_id, status, trigger_type, sent_at, company_id, signal_id, sequence_step, review_status) VALUES (1, 1, 'sent', NULL, ?, 1, 1, 1, NULL)",
                    (now,),
                )
                cursor.execute(
                    "INSERT INTO events (id, email_id, lead_id, company_id, event_type, occurred_at) VALUES (1, 1, 1, 1, 'click', ?)",
                    (now,),
                )

                cursor.execute(
                    "INSERT INTO emails (id, lead_id, status, trigger_type, sent_at, company_id, signal_id, sequence_step, review_status) VALUES (2, 2, 'sent', NULL, datetime('now', '-4 days'), 1, 1, 1, NULL)"
                )
                cursor.executemany(
                    "INSERT INTO events (email_id, lead_id, company_id, event_type, occurred_at) VALUES (2, 2, 1, 'open', ?)",
                    [(now,), (now,), (now,)],
                )

                cursor.execute(
                    "INSERT INTO emails (id, lead_id, status, trigger_type, sent_at, company_id, signal_id, sequence_step, review_status) VALUES (3, 3, 'sent', NULL, datetime('now', '-8 days'), 1, 1, 1, NULL)"
                )
                cursor.execute(
                    "INSERT INTO emails (id, lead_id, status, trigger_type, sent_at, company_id, signal_id, sequence_step, review_status) VALUES (4, 4, 'sent', NULL, datetime('now', '-9 days'), 1, 1, 1, NULL)"
                )
                cursor.execute("INSERT INTO leads (id, status) VALUES (6, 'in_conversation')")
                cursor.execute(
                    "INSERT INTO emails (id, lead_id, status, trigger_type, sent_at, company_id, signal_id, sequence_step, review_status) VALUES (5, 6, 'sent', NULL, ?, 1, 1, 1, NULL)",
                    (now,),
                )

            runner = SignalTriggerRunner(
                db_connection_factory=lambda: _db_connection_factory(db_path),
                trigger_engine=_StubTriggerEngine(),
            )

            self.assertEqual(runner.check_link_clicks(), [1])
            self.assertEqual(runner.check_opens_threshold(), [2])
            self.assertEqual(runner.check_silence_7days(), [3, 4])
            self.assertEqual(
                runner.check_all_triggers(),
                {"clicks": [1], "opens_3x": [2], "silence_7d": [3, 4]},
            )


class TestBounceActions(unittest.TestCase):
    def test_check_bounces_and_pause_queue(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "signal.sqlite")
            _build_signal_db(db_path)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

                cursor.execute(
                    "INSERT INTO leads (id, status, company_id, unsubscribe_token) VALUES (1, 'contact_found', 10, NULL)"
                )
                cursor.execute(
                    "INSERT INTO emails (id, lead_id, status, trigger_type, sent_at, company_id, signal_id, sequence_step, review_status) VALUES (1, 1, 'sent', NULL, ?, 10, 1, 1, NULL)",
                    (now,),
                )
                cursor.execute(
                    "INSERT INTO events (id, email_id, lead_id, company_id, event_type, occurred_at) VALUES (1, 1, 1, 10, 'hard_bounce', ?)",
                    (now,),
                )

                cursor.execute(
                    "INSERT INTO leads (id, status, company_id, unsubscribe_token) VALUES (2, 'contact_found', 11, NULL)"
                )
                cursor.execute(
                    "INSERT INTO emails (id, lead_id, status, trigger_type, sent_at, company_id, signal_id, sequence_step, review_status) VALUES (2, 2, 'sent', NULL, ?, 11, 1, 1, NULL)",
                    (now,),
                )
                cursor.executemany(
                    "INSERT INTO events (email_id, lead_id, company_id, event_type, occurred_at) VALUES (2, 2, 11, 'soft_bounce', ?)",
                    [(now,), (now,)],
                )
                cursor.execute(
                    "INSERT INTO emails (id, lead_id, status, trigger_type, sent_at, company_id, signal_id, sequence_step, review_status) VALUES (3, 2, 'queued', NULL, ?, 11, 1, 1, NULL)",
                    (now,),
                )

            service = BounceActionService(
                db_connection_factory=lambda: _db_connection_factory(db_path),
                soft_bounce_retry_limit=2,
                bounce_rate_threshold=0.05,
            )

            with patch("app.domain.email.bounce_actions.post_bounce_alert", return_value=True) as alert:
                self.assertTrue(service.check_global_bounce_rate())
                alert.assert_called_once()

            def _temp_get_connection():
                conn = sqlite3.connect(db_path)
                conn.row_factory = sqlite3.Row
                return conn

            with patch("app.modules.unsubscribe_handler.get_connection", side_effect=_temp_get_connection):
                stats = service.check_bounces()
            self.assertEqual(stats, {"hard_bounces": 1, "soft_bounces_archived": 1})

            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT status FROM leads WHERE id = 1")
                self.assertEqual(cursor.fetchone()[0], "unsubscribed")
                cursor.execute("SELECT status FROM leads WHERE id = 2")
                self.assertEqual(cursor.fetchone()[0], "archived")

            self.assertGreaterEqual(service.pause_queued_emails(), 1)

            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT status FROM emails WHERE id = 3")
                self.assertEqual(cursor.fetchone()[0], "paused")


class TestSignalAgentFacade(unittest.TestCase):
    def test_facade_delegates_and_aggregates_stats(self):
        trigger_runner = _StubTriggerRunner()
        bounce_actions = _StubBounceActions()
        agent = SignalAgent(trigger_runner=trigger_runner, bounce_actions=bounce_actions)

        self.assertIs(agent.triggers, trigger_runner.triggers)
        self.assertIs(agent.unsubscribe, bounce_actions.unsubscribe_handler)

        self.assertEqual(agent.check_all_triggers(), {"clicks": [1], "opens_3x": [2], "silence_7d": [3]})
        agent.check_bounces()
        self.assertTrue(agent._check_global_bounce_rate())
        self.assertEqual(agent._pause_queued_emails(), 4)

        self.assertEqual(agent.stats["clicks_found"], 1)
        self.assertEqual(agent.stats["opens_threshold_reached"], 1)
        self.assertEqual(agent.stats["silence_found"], 1)
        self.assertEqual(agent.stats["follow_ups_created"], 3)
        self.assertEqual(agent.stats["hard_bounces"], 2)
        self.assertEqual(agent.stats["soft_bounces_archived"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
