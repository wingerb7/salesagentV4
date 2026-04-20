from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest import mock

import app.core.database as db
from app.core.schema import initialize_schema
from app.domain.signals.recovery import cleanup_stale_reserved_signals


@contextmanager
def _sqlite_connection(path: str):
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


def _build_state_db(path: str) -> None:
    conn = sqlite3.connect(path)
    initialize_schema(conn)
    conn.commit()
    conn.close()


def _seed_reserved_signal(
    db_path: str,
    *,
    signal_id: int = 1,
    signal_status: str = "reserved",
    signal_created_at: str | None = None,
    email_status: str | None = None,
) -> None:
    with _sqlite_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO companies (id, domain, name, status) VALUES (1, 'example.com', 'Example', 'qualified')"
        )
        if signal_created_at is None:
            signal_created_at = datetime.now(timezone.utc).isoformat()
        cursor.execute(
            """
            INSERT INTO signals
            (id, company_id, company_domain, signal_type, signal_summary, signal_score, signal_hash, status, created_at)
            VALUES (?, 1, 'example.com', 'leadership_change', 'Signal', 80, ?, ?, ?)
            """,
            (signal_id, f"hash-{signal_id}", signal_status, signal_created_at),
        )
        if email_status is not None:
            cursor.execute(
                """
                INSERT INTO leads
                (id, company_id, company_domain, first_name, last_name, email, job_title, status)
                VALUES (1, 1, 'example.com', 'Mila', 'Jansen', 'mila@example.com', 'Head of Data', 'draft_created')
                """
            )
            cursor.execute(
                """
                INSERT INTO emails
                (id, lead_id, company_id, signal_id, subject, body_text, status, review_status, created_at, updated_at)
                VALUES (1, 1, 1, ?, 'Hello', 'Body', ?, 'pending', datetime('now'), datetime('now'))
                """,
                (signal_id, email_status),
            )


class TestSignalRecovery(unittest.TestCase):
    def test_reserved_signal_without_email_gets_released(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "recovery.sqlite")
            _build_state_db(db_path)
            old_created_at = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
            _seed_reserved_signal(db_path, signal_created_at=old_created_at)

            with mock.patch.object(db, "DB_PATH", db_path):
                stats = cleanup_stale_reserved_signals()

            self.assertEqual(stats, {"checked": 1, "active": 0, "released": 1, "skipped": 0})
            with _sqlite_connection(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT status, used_in_email_id FROM signals WHERE id = 1")
                row = cursor.fetchone()
                self.assertEqual(row[0], "released")
                self.assertIsNone(row[1])

    def test_reserved_signal_with_active_draft_stays_reserved(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "recovery.sqlite")
            _build_state_db(db_path)
            old_created_at = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
            _seed_reserved_signal(
                db_path,
                signal_created_at=old_created_at,
                email_status="draft",
            )

            with mock.patch.object(db, "DB_PATH", db_path):
                stats = cleanup_stale_reserved_signals()

            self.assertEqual(stats, {"checked": 1, "active": 1, "released": 0, "skipped": 1})
            with _sqlite_connection(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT status FROM signals WHERE id = 1")
                self.assertEqual(cursor.fetchone()[0], "reserved")

    def test_running_job_twice_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "recovery.sqlite")
            _build_state_db(db_path)
            _seed_reserved_signal(db_path)

            with mock.patch.object(db, "DB_PATH", db_path):
                first_stats = cleanup_stale_reserved_signals()
                second_stats = cleanup_stale_reserved_signals()

            self.assertEqual(first_stats, {"checked": 1, "active": 0, "released": 1, "skipped": 0})
            self.assertEqual(second_stats, {"checked": 0, "active": 0, "released": 0, "skipped": 0})
            with _sqlite_connection(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT status FROM signals WHERE id = 1")
                self.assertEqual(cursor.fetchone()[0], "released")

    def test_already_released_signals_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "recovery.sqlite")
            _build_state_db(db_path)
            _seed_reserved_signal(db_path, signal_status="released")

            with mock.patch.object(db, "DB_PATH", db_path):
                stats = cleanup_stale_reserved_signals()

            self.assertEqual(stats, {"checked": 0, "active": 0, "released": 0, "skipped": 0})
            with _sqlite_connection(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT status FROM signals WHERE id = 1")
                self.assertEqual(cursor.fetchone()[0], "released")


if __name__ == "__main__":
    unittest.main(verbosity=2)
