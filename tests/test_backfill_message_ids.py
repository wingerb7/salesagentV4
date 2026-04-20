import os
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime
from unittest.mock import patch

import scripts.backfill_message_ids as backfill_message_ids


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


def _build_backfill_db(path: str):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.executescript(
        """
        CREATE TABLE leads (
            id INTEGER PRIMARY KEY,
            email TEXT
        );

        CREATE TABLE emails (
            id INTEGER PRIMARY KEY,
            lead_id INTEGER,
            status TEXT,
            sent_at TEXT,
            message_id TEXT,
            subject TEXT,
            updated_at TEXT
        );
        """
    )
    conn.commit()
    conn.close()


class TestBackfillMessageIds(unittest.TestCase):
    def test_dry_run_is_non_writing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "backfill.sqlite")
            _build_backfill_db(db_path)
            sent_at = datetime.now().isoformat()
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("INSERT INTO leads (id, email) VALUES (1, 'mila@example.com')")
                cursor.execute(
                    """
                    INSERT INTO emails (id, lead_id, status, sent_at, message_id, subject, updated_at)
                    VALUES (1, 1, 'sent', ?, '<legacy-1@salesagent.local>', 'Original subject', ?)
                    """,
                    (sent_at, sent_at),
                )

            with patch.object(backfill_message_ids, "db_connection", lambda: _db_connection_factory(db_path)), patch.object(
                backfill_message_ids, "EMAIL_SENDER_ADDRESS", "sender@example.com"
            ), patch.object(
                backfill_message_ids, "EMAIL_SENDER_PASSWORD", "secret"
            ), patch.object(
                backfill_message_ids,
                "_fetch_actual_sent_message_id",
                return_value="<gmail-real-1@mail.gmail.com>",
            ):
                stats = backfill_message_ids.run_backfill(dry_run=True, limit=1)

            self.assertEqual(stats["candidates_scanned"], 1)
            self.assertEqual(stats["matched"], 1)
            self.assertEqual(stats["repaired"], 0)
            self.assertEqual(stats["skipped"], 0)
            self.assertEqual(stats["unmatched"], 0)

            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT message_id FROM emails WHERE id = 1")
                self.assertEqual(cursor.fetchone()[0], "<legacy-1@salesagent.local>")

    def test_matched_record_updates_message_id(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "backfill.sqlite")
            _build_backfill_db(db_path)
            sent_at = datetime.now().isoformat()
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("INSERT INTO leads (id, email) VALUES (1, 'mila@example.com')")
                cursor.execute(
                    """
                    INSERT INTO emails (id, lead_id, status, sent_at, message_id, subject, updated_at)
                    VALUES (1, 1, 'sent', ?, '<legacy-1@salesagent.local>', 'Original subject', ?)
                    """,
                    (sent_at, sent_at),
                )

            captured: dict[str, object] = {}

            def _fake_lookup(*, actual_recipient, subject, sent_started_at):
                captured["actual_recipient"] = actual_recipient
                captured["subject"] = subject
                captured["sent_started_at"] = sent_started_at
                return "<gmail-real-1@mail.gmail.com>"

            with patch.object(backfill_message_ids, "db_connection", lambda: _db_connection_factory(db_path)), patch.object(
                backfill_message_ids, "EMAIL_SENDER_ADDRESS", "sender@example.com"
            ), patch.object(
                backfill_message_ids, "EMAIL_SENDER_PASSWORD", "secret"
            ), patch.object(
                backfill_message_ids, "_fetch_actual_sent_message_id", side_effect=_fake_lookup
            ):
                stats = backfill_message_ids.run_backfill(dry_run=False, limit=1)

            self.assertEqual(stats["candidates_scanned"], 1)
            self.assertEqual(stats["matched"], 0)
            self.assertEqual(stats["repaired"], 1)
            self.assertEqual(stats["skipped"], 0)
            self.assertEqual(stats["unmatched"], 0)
            self.assertEqual(captured["actual_recipient"], "mila@example.com")
            self.assertEqual(captured["subject"], "Original subject")
            self.assertIsInstance(captured["sent_started_at"], datetime)

            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT message_id FROM emails WHERE id = 1")
                self.assertEqual(cursor.fetchone()[0], "<gmail-real-1@mail.gmail.com>")

    def test_unmatched_lookup_is_classified_as_unmatched(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "backfill.sqlite")
            _build_backfill_db(db_path)
            sent_at = datetime.now().isoformat()
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("INSERT INTO leads (id, email) VALUES (1, 'mila@example.com')")
                cursor.execute(
                    """
                    INSERT INTO emails (id, lead_id, status, sent_at, message_id, subject, updated_at)
                    VALUES (1, 1, 'sent', ?, '<legacy-1@salesagent.local>', 'Original subject', ?)
                    """,
                    (sent_at, sent_at),
                )

            with patch.object(backfill_message_ids, "db_connection", lambda: _db_connection_factory(db_path)), patch.object(
                backfill_message_ids, "EMAIL_SENDER_ADDRESS", "sender@example.com"
            ), patch.object(
                backfill_message_ids, "EMAIL_SENDER_PASSWORD", "secret"
            ), patch.object(
                backfill_message_ids,
                "_fetch_actual_sent_message_id",
                return_value=None,
            ):
                stats = backfill_message_ids.run_backfill(dry_run=True, limit=1)

            self.assertEqual(stats["candidates_scanned"], 1)
            self.assertEqual(stats["matched"], 0)
            self.assertEqual(stats["repaired"], 0)
            self.assertEqual(stats["skipped"], 0)
            self.assertEqual(stats["unmatched"], 1)

            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT message_id FROM emails WHERE id = 1")
                self.assertEqual(cursor.fetchone()[0], "<legacy-1@salesagent.local>")


if __name__ == "__main__":
    unittest.main(verbosity=2)
