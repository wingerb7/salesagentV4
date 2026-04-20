from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from unittest import mock

from app.core.schema import initialize_schema
from app.domain.email.email_store import EmailDraftStore
from app.domain.state_machine import assert_valid_transition, can_transition
from app.modules.unsubscribe_handler import UnsubscribeHandler
from mailing import email_sender as email_sender_module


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


def _seed_send_finalization_state(
    db_path: str,
    *,
    lead_status: str = "pending_review",
    signal_status: str = "reserved",
    signal_used_in_email_id: int | None = None,
) -> tuple[int, int, int]:
    with _sqlite_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO companies (id, domain, name, status) VALUES (1, 'example.com', 'Example', 'qualified')"
        )
        cursor.execute(
            """
            INSERT INTO signals
            (id, company_id, company_domain, signal_type, signal_summary, signal_score, signal_hash, status, used_in_email_id)
            VALUES (1, 1, 'example.com', 'leadership_change', 'Signal', 80, 'hash-2', ?, ?)
            """,
            (signal_status, signal_used_in_email_id),
        )
        cursor.execute(
            """
            INSERT INTO leads
            (id, company_id, company_domain, first_name, last_name, email, job_title, status)
            VALUES (1, 1, 'example.com', 'Mila', 'Jansen', 'mila@example.com', 'Head of Data', ?)
            """,
            (lead_status,),
        )
        cursor.execute(
            """
            INSERT INTO emails
            (id, lead_id, company_id, signal_id, subject, body_text, status, review_status, created_at, updated_at)
            VALUES (1, 1, 1, 1, 'Hello', 'Body', 'queued', 'auto_approved', datetime('now'), datetime('now'))
            """
        )
    return 1, 1, 1


class TestStateMachineLifecycle(unittest.TestCase):
    def test_transition_rules_are_explicit(self):
        self.assertTrue(can_transition("signal", "new", "reserved"))
        self.assertTrue(can_transition("lead", "draft_created", "pending_review"))
        self.assertTrue(can_transition("lead", "pending_review", "emailed"))
        self.assertFalse(can_transition("signal", "used", "reserved"))

        with self.assertRaises(ValueError):
            assert_valid_transition("signal", "used", "reserved")

    def test_draft_creation_reserves_signal_and_marks_lead_draft_created(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "state.sqlite")
            _build_state_db(db_path)

            with _sqlite_connection(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "INSERT INTO companies (id, domain, name, status) VALUES (1, 'example.com', 'Example', 'qualified')"
                )
                cursor.execute(
                    """
                    INSERT INTO signals
                    (id, company_id, company_domain, signal_type, signal_summary, signal_score, signal_hash, status)
                    VALUES (1, 1, 'example.com', 'leadership_change', 'Signal', 80, 'hash-1', 'new')
                    """
                )
                cursor.execute(
                    """
                    INSERT INTO leads
                    (id, company_id, company_domain, first_name, last_name, email, job_title, status)
                    VALUES (1, 1, 'example.com', 'Mila', 'Jansen', 'mila@example.com', 'Head of Data', 'signal_ready')
                    """
                )

            store = EmailDraftStore(get_connection_fn=lambda: sqlite3.connect(db_path))
            outcome = store.store_email_draft_with_status(
                1,
                1,
                {
                    "subject": "Hello",
                    "body": "Body",
                    "signal_type": "leadership_change",
                },
            )

            self.assertEqual(outcome.status, "stored_pending_review")
            with _sqlite_connection(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT status FROM leads WHERE id = 1")
                self.assertEqual(cursor.fetchone()[0], "draft_created")
                cursor.execute("SELECT status, used_in_email_id FROM signals WHERE id = 1")
                signal_status, used_in_email_id = cursor.fetchone()
                self.assertEqual(signal_status, "reserved")
                self.assertIsNone(used_in_email_id)
                cursor.execute("SELECT status FROM emails WHERE lead_id = 1")
                self.assertEqual(cursor.fetchone()[0], "draft")

    def test_send_success_marks_signal_used_and_lead_emailed(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "state.sqlite")
            _build_state_db(db_path)
            lead_id, signal_id, email_id = _seed_send_finalization_state(db_path)

            with (
                mock.patch.object(email_sender_module, "EMAIL_SENDER_ADDRESS", "sender@example.com"),
                mock.patch.object(email_sender_module, "EMAIL_SENDER_PASSWORD", "secret"),
                mock.patch.object(email_sender_module, "TEST_MODE", False),
                mock.patch.object(email_sender_module, "TEST_RECIPIENT_EMAIL", ""),
                mock.patch.object(email_sender_module, "_emails_sent_today_count", return_value=0),
                mock.patch.object(email_sender_module, "get_daily_send_limit", return_value=50),
                mock.patch.object(email_sender_module.time, "sleep", return_value=None),
                mock.patch.object(email_sender_module.smtplib, "SMTP_SSL") as smtp_ssl_mock,
                mock.patch("app.core.database.DB_PATH", db_path),
            ):
                smtp_ssl_mock.return_value.__enter__.return_value = mock.Mock()
                smtp_ssl_mock.return_value.__exit__.return_value = False

                success, _msg_id = email_sender_module.send_email(
                    to_email="mila@example.com",
                    subject="Hello",
                    body="<p>Body</p>",
                    email_id=email_id,
                )

            self.assertTrue(success)
            with _sqlite_connection(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT status FROM leads WHERE id = ?", (lead_id,))
                self.assertEqual(cursor.fetchone()[0], "emailed")
                cursor.execute("SELECT status, used_in_email_id FROM signals WHERE id = ?", (signal_id,))
                signal_status, used_in_email_id = cursor.fetchone()
                self.assertEqual(signal_status, "used")
                self.assertEqual(used_in_email_id, email_id)
                cursor.execute("SELECT COUNT(*) FROM events WHERE email_id = ? AND event_type = 'sent'", (email_id,))
                self.assertEqual(cursor.fetchone()[0], 1)

    def test_send_success_is_idempotent_on_duplicate_retry(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "state.sqlite")
            _build_state_db(db_path)
            lead_id, signal_id, email_id = _seed_send_finalization_state(db_path)

            with (
                mock.patch.object(email_sender_module, "EMAIL_SENDER_ADDRESS", "sender@example.com"),
                mock.patch.object(email_sender_module, "EMAIL_SENDER_PASSWORD", "secret"),
                mock.patch.object(email_sender_module, "TEST_MODE", False),
                mock.patch.object(email_sender_module, "TEST_RECIPIENT_EMAIL", ""),
                mock.patch.object(email_sender_module, "_emails_sent_today_count", return_value=0),
                mock.patch.object(email_sender_module, "get_daily_send_limit", return_value=50),
                mock.patch.object(email_sender_module.time, "sleep", return_value=None),
                mock.patch.object(email_sender_module.smtplib, "SMTP_SSL") as smtp_ssl_mock,
                mock.patch("app.core.database.DB_PATH", db_path),
            ):
                smtp_ssl_mock.return_value.__enter__.return_value = mock.Mock()
                smtp_ssl_mock.return_value.__exit__.return_value = False

                first_success, first_msg_id = email_sender_module.send_email(
                    to_email="mila@example.com",
                    subject="Hello",
                    body="<p>Body</p>",
                    email_id=email_id,
                )

                with mock.patch("builtins.print") as print_mock:
                    second_success, second_msg_id = email_sender_module.send_email(
                        to_email="mila@example.com",
                        subject="Hello",
                        body="<p>Body</p>",
                        email_id=email_id,
                    )

                self.assertTrue(first_success)
                self.assertTrue(second_success)
                self.assertEqual(first_msg_id, second_msg_id)
                self.assertEqual(smtp_ssl_mock.call_count, 1)
                self.assertTrue(
                    any(
                        "send_finalize_skipped_already_sent" in str(call.args[0])
                        for call in print_mock.call_args_list
                    )
                )
                self.assertTrue(
                    any(
                        "send_finalize_idempotent_noop" in str(call.args[0])
                        for call in print_mock.call_args_list
                    )
                )

            with _sqlite_connection(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT status FROM leads WHERE id = ?", (lead_id,))
                self.assertEqual(cursor.fetchone()[0], "emailed")
                cursor.execute("SELECT status, used_in_email_id FROM signals WHERE id = ?", (signal_id,))
                signal_row = cursor.fetchone()
                self.assertEqual(signal_row[0], "used")
                self.assertEqual(signal_row[1], email_id)
                cursor.execute("SELECT COUNT(*) FROM events WHERE email_id = ? AND event_type = 'sent'", (email_id,))
                self.assertEqual(cursor.fetchone()[0], 1)

    def test_send_success_skips_already_finalized_lead_states(self):
        for legacy_status in ("emailed", "sent"):
            with self.subTest(lead_status=legacy_status):
                with tempfile.TemporaryDirectory() as tmpdir:
                    db_path = os.path.join(tmpdir, "state.sqlite")
                    _build_state_db(db_path)
                    lead_id, signal_id, email_id = _seed_send_finalization_state(
                        db_path,
                        lead_status=legacy_status,
                        signal_status="reserved",
                    )

                    with (
                        mock.patch.object(email_sender_module, "EMAIL_SENDER_ADDRESS", "sender@example.com"),
                        mock.patch.object(email_sender_module, "EMAIL_SENDER_PASSWORD", "secret"),
                        mock.patch.object(email_sender_module, "TEST_MODE", False),
                        mock.patch.object(email_sender_module, "TEST_RECIPIENT_EMAIL", ""),
                        mock.patch.object(email_sender_module, "_emails_sent_today_count", return_value=0),
                        mock.patch.object(email_sender_module, "get_daily_send_limit", return_value=50),
                        mock.patch.object(email_sender_module.time, "sleep", return_value=None),
                        mock.patch.object(email_sender_module.smtplib, "SMTP_SSL") as smtp_ssl_mock,
                        mock.patch("app.core.database.DB_PATH", db_path),
                        mock.patch("builtins.print") as print_mock,
                    ):
                        smtp_ssl_mock.return_value.__enter__.return_value = mock.Mock()
                        smtp_ssl_mock.return_value.__exit__.return_value = False

                        success, _msg_id = email_sender_module.send_email(
                            to_email="mila@example.com",
                            subject="Hello",
                            body="<p>Body</p>",
                            email_id=email_id,
                        )

                    self.assertTrue(success)
                    self.assertEqual(smtp_ssl_mock.call_count, 1)
                    self.assertTrue(
                        any(
                            "send_finalize_lead_already_finalized" in str(call.args[0])
                            for call in print_mock.call_args_list
                        )
                    )
                    with _sqlite_connection(db_path) as conn:
                        cursor = conn.cursor()
                        cursor.execute("SELECT status FROM leads WHERE id = ?", (lead_id,))
                        self.assertEqual(cursor.fetchone()[0], legacy_status)
                        cursor.execute("SELECT status, used_in_email_id FROM signals WHERE id = ?", (signal_id,))
                        signal_row = cursor.fetchone()
                        self.assertEqual(signal_row[0], "used")
                        self.assertEqual(signal_row[1], email_id)
                        cursor.execute("SELECT COUNT(*) FROM events WHERE email_id = ? AND event_type = 'sent'", (email_id,))
                        self.assertEqual(cursor.fetchone()[0], 1)

    def test_send_success_skips_already_used_signal(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "state.sqlite")
            _build_state_db(db_path)
            lead_id, signal_id, email_id = _seed_send_finalization_state(
                db_path,
                lead_status="pending_review",
                signal_status="used",
                signal_used_in_email_id=99,
            )

            with (
                mock.patch.object(email_sender_module, "EMAIL_SENDER_ADDRESS", "sender@example.com"),
                mock.patch.object(email_sender_module, "EMAIL_SENDER_PASSWORD", "secret"),
                mock.patch.object(email_sender_module, "TEST_MODE", False),
                mock.patch.object(email_sender_module, "TEST_RECIPIENT_EMAIL", ""),
                mock.patch.object(email_sender_module, "_emails_sent_today_count", return_value=0),
                mock.patch.object(email_sender_module, "get_daily_send_limit", return_value=50),
                mock.patch.object(email_sender_module.time, "sleep", return_value=None),
                mock.patch.object(email_sender_module.smtplib, "SMTP_SSL") as smtp_ssl_mock,
                mock.patch("app.core.database.DB_PATH", db_path),
                mock.patch("builtins.print") as print_mock,
            ):
                smtp_ssl_mock.return_value.__enter__.return_value = mock.Mock()
                smtp_ssl_mock.return_value.__exit__.return_value = False

                success, _msg_id = email_sender_module.send_email(
                    to_email="mila@example.com",
                    subject="Hello",
                    body="<p>Body</p>",
                    email_id=email_id,
                )

            self.assertTrue(success)
            self.assertEqual(smtp_ssl_mock.call_count, 1)
            self.assertTrue(
                any(
                    "send_finalize_signal_already_used" in str(call.args[0])
                    for call in print_mock.call_args_list
                )
            )
            with _sqlite_connection(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT status FROM leads WHERE id = ?", (lead_id,))
                self.assertEqual(cursor.fetchone()[0], "emailed")
                cursor.execute("SELECT status, used_in_email_id FROM signals WHERE id = ?", (signal_id,))
                signal_row = cursor.fetchone()
                self.assertEqual(signal_row[0], "used")
                self.assertEqual(signal_row[1], 99)
                cursor.execute("SELECT COUNT(*) FROM events WHERE email_id = ? AND event_type = 'sent'", (email_id,))
                self.assertEqual(cursor.fetchone()[0], 1)

    def test_send_success_rolls_back_if_lead_finalization_fails(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "state.sqlite")
            _build_state_db(db_path)
            lead_id, signal_id, email_id = _seed_send_finalization_state(db_path)

            with (
                mock.patch.object(email_sender_module, "EMAIL_SENDER_ADDRESS", "sender@example.com"),
                mock.patch.object(email_sender_module, "EMAIL_SENDER_PASSWORD", "secret"),
                mock.patch.object(email_sender_module, "TEST_MODE", False),
                mock.patch.object(email_sender_module, "TEST_RECIPIENT_EMAIL", ""),
                mock.patch.object(email_sender_module, "_emails_sent_today_count", return_value=0),
                mock.patch.object(email_sender_module, "get_daily_send_limit", return_value=50),
                mock.patch.object(email_sender_module.time, "sleep", return_value=None),
                mock.patch.object(email_sender_module.smtplib, "SMTP_SSL") as smtp_ssl_mock,
                mock.patch.object(email_sender_module, "set_lead_status", side_effect=RuntimeError("boom")),
                mock.patch("app.core.database.DB_PATH", db_path),
            ):
                smtp_ssl_mock.return_value.__enter__.return_value = mock.Mock()
                smtp_ssl_mock.return_value.__exit__.return_value = False

                success, msg_id = email_sender_module.send_email(
                    to_email="mila@example.com",
                    subject="Hello",
                    body="<p>Body</p>",
                    email_id=email_id,
                )

            self.assertFalse(success)
            self.assertIsNone(msg_id)
            with _sqlite_connection(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT status, sent_at FROM emails WHERE id = ?", (email_id,))
                email_row = cursor.fetchone()
                self.assertEqual(email_row[0], "queued")
                self.assertIsNone(email_row[1])
                cursor.execute("SELECT status FROM leads WHERE id = ?", (lead_id,))
                self.assertEqual(cursor.fetchone()[0], "pending_review")
                cursor.execute("SELECT status, used_in_email_id FROM signals WHERE id = ?", (signal_id,))
                signal_row = cursor.fetchone()
                self.assertEqual(signal_row[0], "reserved")
                self.assertIsNone(signal_row[1])
                cursor.execute("SELECT COUNT(*) FROM events WHERE email_id = ?", (email_id,))
                self.assertEqual(cursor.fetchone()[0], 0)

    def test_unsubscribe_releases_reserved_signal(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "state.sqlite")
            _build_state_db(db_path)

            with _sqlite_connection(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "INSERT INTO companies (id, domain, name, status) VALUES (1, 'example.com', 'Example', 'qualified')"
                )
                cursor.execute(
                    """
                    INSERT INTO signals
                    (id, company_id, company_domain, signal_type, signal_summary, signal_score, signal_hash, status)
                    VALUES (1, 1, 'example.com', 'leadership_change', 'Signal', 80, 'hash-3', 'reserved')
                    """
                )
                cursor.execute(
                    """
                    INSERT INTO leads
                    (id, company_id, company_domain, first_name, last_name, email, job_title, status, unsubscribe_token)
                    VALUES (1, 1, 'example.com', 'Mila', 'Jansen', 'mila@example.com', 'Head of Data', 'draft_created', 'token-1')
                    """
                )
                cursor.execute(
                    """
                    INSERT INTO emails
                    (id, lead_id, company_id, signal_id, subject, body_text, status, review_status, created_at, updated_at)
                    VALUES (1, 1, 1, 1, 'Hello', 'Body', 'draft', 'pending', datetime('now'), datetime('now'))
                    """
                )

            with mock.patch("app.core.database.DB_PATH", db_path):
                handler = UnsubscribeHandler()
                self.assertTrue(handler.process_unsubscribe("token-1", method="manual"))

            with _sqlite_connection(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT status FROM leads WHERE id = 1")
                self.assertEqual(cursor.fetchone()[0], "unsubscribed")
                cursor.execute("SELECT status FROM emails WHERE id = 1")
                self.assertEqual(cursor.fetchone()[0], "cancelled")
                cursor.execute("SELECT status FROM signals WHERE id = 1")
                self.assertEqual(cursor.fetchone()[0], "released")


if __name__ == "__main__":
    unittest.main(verbosity=2)
