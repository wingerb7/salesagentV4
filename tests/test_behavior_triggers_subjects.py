import os
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime

import app.modules.behavior_triggers as behavior_triggers
from unittest.mock import patch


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


def _sqlite_connection(path: str):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def _build_behavior_db(path: str):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.executescript(
        """
        CREATE TABLE companies (
            id INTEGER PRIMARY KEY,
            name TEXT,
            country TEXT,
            industry TEXT
        );

        CREATE TABLE leads (
            id INTEGER PRIMARY KEY,
            company_id INTEGER,
            first_name TEXT,
            last_name TEXT,
            email TEXT,
            job_title TEXT,
            status TEXT
        );

        CREATE TABLE emails (
            id INTEGER PRIMARY KEY,
            lead_id INTEGER,
            company_id INTEGER,
            signal_id INTEGER,
            subject TEXT,
            body_text TEXT,
            sequence_step INTEGER,
            trigger_type TEXT,
            status TEXT,
            review_status TEXT,
            sent_at TEXT,
            created_at TEXT,
            updated_at TEXT
        );
        """
    )
    conn.commit()
    conn.close()


def _seed_lead(cursor, *, lead_id: int, subject: str):
    cursor.execute("INSERT INTO companies (id, name, country, industry) VALUES (1, 'Acme BV', 'NL', 'Data')")
    cursor.execute(
        """
        INSERT INTO leads (id, company_id, first_name, last_name, email, job_title, status)
        VALUES (?, 1, 'Mila', 'Jansen', 'mila@example.com', 'Head of Data', 'emailed')
        """,
        (lead_id,),
    )
    cursor.execute(
        """
        INSERT INTO emails
        (id, lead_id, company_id, signal_id, subject, body_text, sequence_step, trigger_type,
         status, review_status, sent_at, created_at, updated_at)
        VALUES (?, ?, 1, NULL, ?, 'Body', 1, NULL, 'sent', 'auto_sent', ?, ?, ?)
        """,
        (
            lead_id,
            lead_id,
            subject,
            datetime.now().isoformat(),
            datetime.now().isoformat(),
            datetime.now().isoformat(),
        ),
    )


class TestBehaviorTriggerSubjects(unittest.TestCase):
    def test_followup_uses_original_outbound_subject(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "behavior.sqlite")
            _build_behavior_db(db_path)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                _seed_lead(cursor, lead_id=1, subject="Quarterly update on data stack")

            with patch.object(behavior_triggers, "ANTHROPIC_API_KEY", None), patch.object(
                behavior_triggers, "get_connection", lambda: _sqlite_connection(db_path)
            ):
                engine = behavior_triggers.BehaviorTriggerEngine()
                email_id = engine.create_follow_up_email(1, "click")

            self.assertIsNotNone(email_id)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT subject FROM emails WHERE id = ?", (email_id,))
                row = cursor.fetchone()

            self.assertEqual(row["subject"], "Quarterly update on data stack")

    def test_followup_keeps_existing_re_prefix(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "behavior.sqlite")
            _build_behavior_db(db_path)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                _seed_lead(cursor, lead_id=2, subject="Re: Quarterly update on data stack")

            with patch.object(behavior_triggers, "ANTHROPIC_API_KEY", None), patch.object(
                behavior_triggers, "get_connection", lambda: _sqlite_connection(db_path)
            ):
                engine = behavior_triggers.BehaviorTriggerEngine()
                email_id = engine.create_follow_up_email(2, "click")

            self.assertIsNotNone(email_id)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT subject FROM emails WHERE id = ?", (email_id,))
                row = cursor.fetchone()

            self.assertEqual(row["subject"], "Re: Quarterly update on data stack")


if __name__ == "__main__":
    unittest.main(verbosity=2)
