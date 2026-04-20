import os
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email import message_from_string
from unittest.mock import patch

import mailing.email_sender as email_sender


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


def _build_threading_db(path: str):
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
            priority_score INTEGER,
            status TEXT,
            updated_at TEXT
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
            scheduled_at TEXT,
            sent_at TEXT,
            message_id TEXT,
            tracking_pixel TEXT,
            created_at TEXT,
            updated_at TEXT
        );

        CREATE TABLE events (
            id INTEGER PRIMARY KEY,
            email_id INTEGER,
            lead_id INTEGER,
            company_id INTEGER,
            event_type TEXT,
            occurred_at TEXT,
            meta TEXT
        );
        """
    )
    conn.commit()
    conn.close()


def _seed_base_rows(cursor):
    cursor.execute("INSERT INTO companies (id, country) VALUES (1, 'NL')")
    cursor.execute(
        """
        INSERT INTO leads (id, company_id, email, first_name, priority_score, status, updated_at)
        VALUES (1, 1, 'mila@example.com', 'Mila', 90, 'emailed', ?)
        """,
        (datetime.now().isoformat(),),
    )


class _FakeSMTP:
    def __init__(self, *args, **kwargs):
        self.messages = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def login(self, *args, **kwargs):
        return None

    def sendmail(self, from_addr, to_addr, message):
        self.messages.append((from_addr, to_addr, message))
        return {}


class _FakeIMAP:
    def __init__(self, header_bytes: bytes):
        self.header_bytes = header_bytes
        self.state = "AUTH"

    def login(self, *args, **kwargs):
        return "OK", [b"logged in"]

    def select(self, mailbox):
        self.state = "SELECTED"
        return "OK", [b"1"]

    def search(self, charset, *criteria):
        return "OK", [b"1"]

    def fetch(self, msg_id, query):
        return "OK", [(b"1 (BODY[HEADER.FIELDS])", self.header_bytes)]

    def close(self):
        self.state = "AUTH"

    def logout(self):
        self.state = "LOGOUT"
        return "BYE", [b"logout"]


class _SelectiveMailboxIMAP(_FakeIMAP):
    def __init__(self, header_bytes: bytes, *, allowed_mailboxes: set[str]):
        super().__init__(header_bytes)
        self.allowed_mailboxes = allowed_mailboxes
        self.selected_mailboxes: list[str] = []

    def select(self, mailbox):
        self.selected_mailboxes.append(mailbox)
        if mailbox in self.allowed_mailboxes:
            self.state = "SELECTED"
            return "OK", [b"1"]
        return "NO", [b"mailbox unavailable"]


def _build_sent_header(*, to_email: str, subject: str, message_id: str) -> bytes:
    date_value = datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S +0000")
    return (
        f"To: {to_email}\r\n"
        f"Subject: {subject}\r\n"
        f"Date: {date_value}\r\n"
        f"Message-ID: {message_id}\r\n"
        "\r\n"
    ).encode("utf-8")


class TestEmailThreading(unittest.TestCase):
    def test_followup_parent_message_id_comes_from_previous_sent_email(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "threading.sqlite")
            _build_threading_db(db_path)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                _seed_base_rows(cursor)
                cursor.execute("UPDATE leads SET status = 'pending_review' WHERE id = 1")
                cursor.execute(
                    """
                    INSERT INTO emails
                    (id, lead_id, company_id, signal_id, subject, body_text, sequence_step, trigger_type,
                     status, review_status, sent_at, message_id, created_at, updated_at)
                    VALUES (1, 1, 1, NULL, 'Hello', 'Body', 1, NULL, 'sent', 'auto_sent', ?, '<parent-msg>', ?, ?)
                    """,
                    (
                        (datetime.now() - timedelta(days=1)).isoformat(),
                        datetime.now().isoformat(),
                        datetime.now().isoformat(),
                    ),
                )
                cursor.execute(
                    """
                    INSERT INTO emails
                    (id, lead_id, company_id, signal_id, subject, body_text, sequence_step, trigger_type,
                     status, review_status, scheduled_at, sent_at, message_id, created_at, updated_at)
                    VALUES (2, 1, 1, NULL, 'Follow up', 'Body', 2, 'silence_4d', 'queued', 'pending', ?, NULL, NULL, ?, ?)
                    """,
                    (
                        datetime.now().isoformat(),
                        datetime.now().isoformat(),
                        datetime.now().isoformat(),
                    ),
                )

            with patch.object(email_sender, "db_connection", lambda: _db_connection_factory(db_path)):
                parent_message_id = email_sender._get_reply_parent_message_id(2)

            self.assertEqual(parent_message_id, "<parent-msg>")

    def test_followup_send_sets_reply_headers(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "threading.sqlite")
            _build_threading_db(db_path)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                _seed_base_rows(cursor)
                cursor.execute("UPDATE leads SET status = 'pending_review' WHERE id = 1")
                cursor.execute(
                    """
                    INSERT INTO emails
                    (id, lead_id, company_id, signal_id, subject, body_text, sequence_step, trigger_type,
                     status, review_status, sent_at, message_id, created_at, updated_at)
                    VALUES (1, 1, 1, NULL, 'Hello', 'Body', 1, NULL, 'sent', 'auto_sent', ?, '<parent-msg>', ?, ?)
                    """,
                    (
                        (datetime.now() - timedelta(days=1)).isoformat(),
                        datetime.now().isoformat(),
                        datetime.now().isoformat(),
                    ),
                )
                cursor.execute(
                    """
                    INSERT INTO emails
                    (id, lead_id, company_id, signal_id, subject, body_text, sequence_step, trigger_type,
                     status, review_status, scheduled_at, sent_at, message_id, created_at, updated_at)
                    VALUES (2, 1, 1, NULL, 'Follow up', 'Body', 2, 'silence_4d', 'queued', 'pending', ?, NULL, NULL, ?, ?)
                    """,
                    (
                        datetime.now().isoformat(),
                        datetime.now().isoformat(),
                        datetime.now().isoformat(),
                    ),
                )

            with patch.object(email_sender, "EMAIL_SENDER_ADDRESS", "sender@example.com"), patch.object(
                email_sender, "EMAIL_SENDER_PASSWORD", "secret"
            ), patch.object(email_sender, "TEST_MODE", False), patch.object(
                email_sender, "get_daily_send_limit", return_value=999
            ), patch.object(
                email_sender, "db_connection", lambda: _db_connection_factory(db_path)
            ), patch.object(
                email_sender, "get_connection", lambda: sqlite3.connect(db_path)
            ), patch.object(
                email_sender, "time"
            ) as time_module:
                sent_messages: list[str] = []

                class _CaptureSMTP(_FakeSMTP):
                    def sendmail(self, from_addr, to_addr, message):
                        sent_messages.append(message)
                        return {}

                time_module.sleep = lambda _: None
                with patch.object(email_sender.smtplib, "SMTP_SSL", _CaptureSMTP):
                    result = email_sender.send_email(
                        to_email="mila@example.com",
                        subject="Follow up",
                        body="Body",
                        email_id=2,
                    )

            self.assertTrue(result[0])
            self.assertEqual(len(sent_messages), 1)
            parsed = message_from_string(sent_messages[0])
            self.assertEqual(parsed["In-Reply-To"], "<parent-msg>")
            self.assertEqual(parsed["References"], "<parent-msg>")

    def test_send_email_strips_legacy_tracking_pixel_from_html_body(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "threading.sqlite")
            _build_threading_db(db_path)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                _seed_base_rows(cursor)
                cursor.execute("UPDATE leads SET status = 'pending_review' WHERE id = 1")
                cursor.execute(
                    """
                    INSERT INTO emails
                    (id, lead_id, company_id, signal_id, subject, body_text, sequence_step, trigger_type,
                     status, review_status, scheduled_at, sent_at, message_id, created_at, updated_at)
                    VALUES (4, 1, 1, NULL, 'Initial', '<p>Hello</p><img src="https://salesagent.local/pixel/4/abc/def" width="1" height="1" alt="" />', 1, NULL, 'queued', 'pending', ?, NULL, NULL, ?, ?)
                    """,
                    (
                        datetime.now().isoformat(),
                        datetime.now().isoformat(),
                        datetime.now().isoformat(),
                    ),
                )

            with patch.object(email_sender, "EMAIL_SENDER_ADDRESS", "sender@example.com"), patch.object(
                email_sender, "EMAIL_SENDER_PASSWORD", "secret"
            ), patch.object(email_sender, "TEST_MODE", False), patch.object(
                email_sender, "get_daily_send_limit", return_value=999
            ), patch.object(
                email_sender, "db_connection", lambda: _db_connection_factory(db_path)
            ), patch.object(
                email_sender, "get_connection", lambda: sqlite3.connect(db_path)
            ), patch.object(
                email_sender, "time"
            ) as time_module:
                sent_messages: list[str] = []

                class _CaptureSMTP(_FakeSMTP):
                    def sendmail(self, from_addr, to_addr, message):
                        sent_messages.append(message)
                        return {}

                time_module.sleep = lambda _: None
                with patch.object(
                    email_sender.imaplib,
                    "IMAP4_SSL",
                    lambda *args, **kwargs: _FakeIMAP(
                        _build_sent_header(
                            to_email="mila@example.com",
                            subject="Initial",
                            message_id="<gmail-real-pixel@mail.gmail.com>",
                        )
                    ),
                ), patch.object(email_sender.smtplib, "SMTP_SSL", _CaptureSMTP):
                    result = email_sender.send_email(
                        to_email="mila@example.com",
                        subject="Initial",
                        body='<html><body><p>Hello</p><img src="https://salesagent.local/pixel/4/abc/def" width="1" height="1" alt="" /></body></html>',
                        email_id=4,
                    )

            self.assertTrue(result[0])
            self.assertEqual(len(sent_messages), 1)
            self.assertNotIn("salesagent.local/pixel", sent_messages[0])
            self.assertNotIn("<img src=\"https://salesagent.local/pixel/", sent_messages[0])

    def test_regular_send_does_not_set_reply_headers(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "threading.sqlite")
            _build_threading_db(db_path)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                _seed_base_rows(cursor)
                cursor.execute("UPDATE leads SET status = 'pending_review' WHERE id = 1")
                cursor.execute(
                    """
                    INSERT INTO emails
                    (id, lead_id, company_id, signal_id, subject, body_text, sequence_step, trigger_type,
                     status, review_status, scheduled_at, sent_at, message_id, created_at, updated_at)
                    VALUES (3, 1, 1, NULL, 'Initial', 'Body', 1, NULL, 'queued', 'pending', ?, NULL, NULL, ?, ?)
                    """,
                    (
                        datetime.now().isoformat(),
                        datetime.now().isoformat(),
                        datetime.now().isoformat(),
                    ),
                )

            with patch.object(email_sender, "EMAIL_SENDER_ADDRESS", "sender@example.com"), patch.object(
                email_sender, "EMAIL_SENDER_PASSWORD", "secret"
            ), patch.object(email_sender, "TEST_MODE", False), patch.object(
                email_sender, "get_daily_send_limit", return_value=999
            ), patch.object(
                email_sender, "db_connection", lambda: _db_connection_factory(db_path)
            ), patch.object(
                email_sender, "get_connection", lambda: sqlite3.connect(db_path)
            ), patch.object(
                email_sender, "time"
            ) as time_module:
                sent_messages: list[str] = []

                class _CaptureSMTP(_FakeSMTP):
                    def sendmail(self, from_addr, to_addr, message):
                        sent_messages.append(message)
                        return {}

                time_module.sleep = lambda _: None
                with patch.object(email_sender.smtplib, "SMTP_SSL", _CaptureSMTP):
                    result = email_sender.send_email(
                        to_email="mila@example.com",
                        subject="Initial",
                        body="Body",
                        email_id=3,
                    )

            self.assertTrue(result[0])
            parsed = message_from_string(sent_messages[0])
            self.assertIsNone(parsed["In-Reply-To"])
            self.assertIsNone(parsed["References"])

    def test_sent_message_id_is_persisted_from_sent_folder_and_used_for_followup_threading(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "threading.sqlite")
            _build_threading_db(db_path)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                _seed_base_rows(cursor)
                cursor.execute("UPDATE leads SET status = 'pending_review' WHERE id = 1")
                cursor.execute(
                    """
                    INSERT INTO emails
                    (id, lead_id, company_id, signal_id, subject, body_text, sequence_step, trigger_type,
                     status, review_status, scheduled_at, sent_at, message_id, created_at, updated_at)
                    VALUES (1, 1, 1, NULL, 'Original subject', 'Body', 1, NULL, 'queued', 'pending', ?, NULL, NULL, ?, ?)
                    """,
                    (
                        datetime.now().isoformat(),
                        datetime.now().isoformat(),
                        datetime.now().isoformat(),
                    ),
                )

            initial_message_id = "<gmail-real-1@mail.gmail.com>"
            with patch.object(email_sender, "EMAIL_SENDER_ADDRESS", "sender@example.com"), patch.object(
                email_sender, "EMAIL_SENDER_PASSWORD", "secret"
            ), patch.object(email_sender, "TEST_MODE", False), patch.object(
                email_sender, "get_daily_send_limit", return_value=999
            ), patch.object(
                email_sender, "db_connection", lambda: _db_connection_factory(db_path)
            ), patch.object(
                email_sender, "get_connection", lambda: sqlite3.connect(db_path)
            ), patch.object(
                email_sender, "time"
            ) as time_module:
                sent_messages: list[str] = []

                class _CaptureSMTP(_FakeSMTP):
                    def sendmail(self, from_addr, to_addr, message):
                        sent_messages.append(message)
                        return {}

                time_module.sleep = lambda _: None
                with patch.object(
                    email_sender.imaplib,
                    "IMAP4_SSL",
                    lambda *args, **kwargs: _FakeIMAP(
                        _build_sent_header(
                            to_email="mila@example.com",
                            subject="Original subject",
                            message_id=initial_message_id,
                        )
                    ),
                ), patch.object(email_sender.smtplib, "SMTP_SSL", _CaptureSMTP):
                    result = email_sender.send_email(
                        to_email="mila@example.com",
                        subject="Original subject",
                        body="Body",
                        email_id=1,
                    )

            self.assertTrue(result[0])
            self.assertEqual(result[1], initial_message_id)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT message_id FROM emails WHERE id = 1")
                self.assertEqual(cursor.fetchone()[0], initial_message_id)

                cursor.execute(
                    """
                    INSERT INTO emails
                    (id, lead_id, company_id, signal_id, subject, body_text, sequence_step, trigger_type,
                     status, review_status, scheduled_at, sent_at, message_id, created_at, updated_at)
                    VALUES (2, 1, 1, NULL, 'Original subject', 'Follow-up body', 2, 'silence_4d', 'queued', 'pending', ?, NULL, NULL, ?, ?)
                    """,
                    (
                        datetime.now().isoformat(),
                        datetime.now().isoformat(),
                        datetime.now().isoformat(),
                    ),
                )

            followup_message_id = "<gmail-real-2@mail.gmail.com>"
            with patch.object(email_sender, "EMAIL_SENDER_ADDRESS", "sender@example.com"), patch.object(
                email_sender, "EMAIL_SENDER_PASSWORD", "secret"
            ), patch.object(email_sender, "TEST_MODE", False), patch.object(
                email_sender, "get_daily_send_limit", return_value=999
            ), patch.object(
                email_sender, "db_connection", lambda: _db_connection_factory(db_path)
            ), patch.object(
                email_sender, "get_connection", lambda: sqlite3.connect(db_path)
            ), patch.object(
                email_sender, "time"
            ) as time_module:
                followup_messages: list[str] = []

                class _CaptureSMTPFollowup(_FakeSMTP):
                    def sendmail(self, from_addr, to_addr, message):
                        followup_messages.append(message)
                        return {}

                time_module.sleep = lambda _: None
                with patch.object(
                    email_sender.imaplib,
                    "IMAP4_SSL",
                    lambda *args, **kwargs: _SelectiveMailboxIMAP(
                        _build_sent_header(
                            to_email="mila@example.com",
                            subject="Original subject",
                            message_id=followup_message_id,
                        ),
                        allowed_mailboxes={"[Gmail]/Sent Mail", "Sent Mail"},
                    ),
                ), patch.object(email_sender.smtplib, "SMTP_SSL", _CaptureSMTPFollowup):
                    result = email_sender.send_email(
                        to_email="mila@example.com",
                        subject="Original subject",
                        body="Follow-up body",
                        email_id=2,
                    )

            self.assertTrue(result[0])
            self.assertEqual(result[1], followup_message_id)
            parsed = message_from_string(followup_messages[0])
            self.assertEqual(parsed["In-Reply-To"], initial_message_id)
            self.assertEqual(parsed["References"], initial_message_id)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT message_id FROM emails WHERE id = 2")
                self.assertEqual(cursor.fetchone()[0], followup_message_id)

    def test_sent_message_id_lookup_accepts_real_gmail_sent_mailbox_names(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "threading.sqlite")
            _build_threading_db(db_path)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                _seed_base_rows(cursor)
                cursor.execute("UPDATE leads SET status = 'pending_review' WHERE id = 1")
                cursor.execute(
                    """
                    INSERT INTO emails
                    (id, lead_id, company_id, signal_id, subject, body_text, sequence_step, trigger_type,
                     status, review_status, scheduled_at, sent_at, message_id, created_at, updated_at)
                    VALUES (5, 1, 1, NULL, 'Mailbox test', 'Body', 1, NULL, 'queued', 'pending', ?, NULL, NULL, ?, ?)
                    """,
                    (
                        datetime.now().isoformat(),
                        datetime.now().isoformat(),
                        datetime.now().isoformat(),
                    ),
                )

            real_message_id = "<gmail-real-mailbox-test@mail.gmail.com>"
            with patch.object(email_sender, "EMAIL_SENDER_ADDRESS", "sender@example.com"), patch.object(
                email_sender, "EMAIL_SENDER_PASSWORD", "secret"
            ), patch.object(email_sender, "TEST_MODE", False), patch.object(
                email_sender, "get_daily_send_limit", return_value=999
            ), patch.object(
                email_sender, "db_connection", lambda: _db_connection_factory(db_path)
            ), patch.object(
                email_sender, "get_connection", lambda: sqlite3.connect(db_path)
            ), patch.object(
                email_sender, "time"
            ) as time_module:
                time_module.sleep = lambda _: None
                with patch.object(
                    email_sender.imaplib,
                    "IMAP4_SSL",
                    lambda *args, **kwargs: _SelectiveMailboxIMAP(
                        _build_sent_header(
                            to_email="mila@example.com",
                            subject="Mailbox test",
                            message_id=real_message_id,
                        ),
                        allowed_mailboxes={"[Gmail]/Sent Mail", "Sent Mail"},
                    ),
                ), patch.object(email_sender.smtplib, "SMTP_SSL", _FakeSMTP):
                    result = email_sender.send_email(
                        to_email="mila@example.com",
                        subject="Mailbox test",
                        body="Body",
                        email_id=5,
                    )

            self.assertTrue(result[0])
            self.assertEqual(result[1], real_message_id)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT message_id FROM emails WHERE id = 5")
                self.assertEqual(cursor.fetchone()[0], real_message_id)


if __name__ == "__main__":
    unittest.main(verbosity=2)
