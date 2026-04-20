import os
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager

from app.domain.reply.classifier import ReplyClassifier
from app.domain.reply.processor import ReplyProcessor
from app.domain.reply.router import ReplyRouter


def _build_test_db(path: str):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.executescript(
        """
        CREATE TABLE companies (
            id INTEGER PRIMARY KEY,
            domain TEXT,
            name TEXT,
            status TEXT,
            notes TEXT,
            last_replied_at TEXT,
            updated_at TEXT
        );

        CREATE TABLE leads (
            id INTEGER PRIMARY KEY,
            company_id INTEGER,
            company_domain TEXT,
            first_name TEXT,
            last_name TEXT,
            email TEXT,
            job_title TEXT,
            status TEXT,
            updated_at TEXT,
            unsubscribe_token TEXT
        );

        CREATE TABLE emails (
            id INTEGER PRIMARY KEY,
            lead_id INTEGER,
            subject TEXT,
            created_at TEXT
        );

        CREATE TABLE replies (
            id INTEGER PRIMARY KEY,
            lead_id INTEGER,
            company_id INTEGER,
            raw_body TEXT,
            classification TEXT,
            sentiment TEXT,
            confidence REAL,
            received_at TEXT,
            message_id TEXT
        );
        """
    )
    cursor.execute(
        """
        INSERT INTO companies (id, domain, name, status, notes, updated_at)
        VALUES (1, 'example.com', 'Example Co', 'active', '', '2026-01-01T00:00:00')
        """
    )
    cursor.execute(
        """
        INSERT INTO leads
        (id, company_id, company_domain, first_name, last_name, email, job_title, status, updated_at)
        VALUES (1, 1, 'example.com', 'Ava', 'Jones', 'ava@example.com', 'CTO', 'sent', '2026-01-01T00:00:00')
        """
    )
    cursor.execute(
        """
        INSERT INTO emails (id, lead_id, subject, created_at)
        VALUES (1, 1, 'Initial outreach', '2026-01-02T00:00:00')
        """
    )
    conn.commit()
    conn.close()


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


class _StubClassifier:
    def __init__(self, classification_result, referrals=None):
        self.classification_result = classification_result
        self.referrals = referrals or []
        self.classify_calls = []
        self.extract_referral_calls = []

    def classify_reply(self, email_body, lead, email_record):
        self.classify_calls.append((email_body, lead, email_record))
        return dict(self.classification_result)

    def extract_referrals(self, email_body):
        self.extract_referral_calls.append(email_body)
        return list(self.referrals)


class _StubRouter:
    def __init__(self):
        self.alert_calls = []
        self.referral_calls = []

    def post_slack_alert(self, classification, lead, reply):
        self.alert_calls.append((classification, lead, reply))

    def process_referrals(self, referrals, company_id, source_lead_id, cursor):
        self.referral_calls.append((referrals, company_id, source_lead_id))


class _StubUnsubscribeHandler:
    def __init__(self):
        self.generated = []
        self.processed = []

    def generate_unsubscribe_token(self, lead_id):
        self.generated.append(lead_id)
        return f"token-{lead_id}"

    def process_unsubscribe(self, token, method="link"):
        self.processed.append((token, method))
        return True


class _FakeResponse:
    def __init__(self, text: str):
        self.content = [type("Content", (), {"text": text})()]


class _FakeMessages:
    def __init__(self, text: str):
        self.text = text

    def create(self, **kwargs):
        return _FakeResponse(self.text)


class _FakeClient:
    def __init__(self, text: str):
        self.messages = _FakeMessages(text)


class TestConversationReplyModules(unittest.TestCase):
    def test_reply_classifier_extracts_json_wrapped_in_text(self):
        classifier = ReplyClassifier(
            _FakeClient(
                'Here is the result: {"classification":"interested","sentiment":"positive","confidence":0.9,"reasoning":"Asked for a demo."}'
            )
        )

        result = classifier.classify_reply(
            "Sounds good, let's talk.",
            {"first_name": "Ava", "last_name": "Jones", "company_name": "Example Co"},
            {"subject": "Initial outreach"},
        )

        self.assertEqual(result["classification"], "interested")
        self.assertEqual(result["sentiment"], "positive")
        self.assertEqual(result["confidence"], 0.9)

    def test_reply_processor_processes_interested_reply_and_deduplicates_message_id(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "conversation.sqlite")
            _build_test_db(db_path)

            processor = ReplyProcessor(
                classifier=_StubClassifier(
                    {
                        "classification": "interested",
                        "sentiment": "positive",
                        "confidence": 0.9,
                        "reasoning": "Asked for a call.",
                    }
                ),
                router=_StubRouter(),
                unsubscribe_handler=_StubUnsubscribeHandler(),
                db_connection_factory=lambda: _db_connection_factory(db_path),
            )

            first_stats = processor.process_replies(
                [
                    {
                        "sender": "Ava Jones <ava@example.com>",
                        "body": "Interested in a demo.",
                        "message_id": "<msg-1>",
                    }
                ]
            )
            second_stats = processor.process_replies(
                [
                    {
                        "sender": "Ava Jones <ava@example.com>",
                        "body": "Interested in a demo.",
                        "message_id": "<msg-1>",
                    }
                ]
            )

            self.assertEqual(first_stats["processed"], 1)
            self.assertEqual(first_stats["classified"], 1)
            self.assertEqual(first_stats["updated"], 1)
            self.assertEqual(first_stats["alerts"], 1)
            self.assertEqual(first_stats["classifications"]["interested"], 1)
            self.assertEqual(second_stats["processed"], 1)
            self.assertEqual(second_stats["classified"], 0)
            self.assertEqual(second_stats["updated"], 0)
            self.assertEqual(second_stats["alerts"], 0)

            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT status FROM leads WHERE id = 1")
            self.assertEqual(cursor.fetchone()["status"], "interested")
            cursor.execute("SELECT COUNT(*) AS count FROM replies")
            self.assertEqual(cursor.fetchone()["count"], 1)
            cursor.execute("SELECT last_replied_at FROM companies WHERE id = 1")
            self.assertTrue(cursor.fetchone()["last_replied_at"])
            conn.close()

    def test_reply_router_process_referrals_inserts_new_lead_and_company_note(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "conversation.sqlite")
            _build_test_db(db_path)
            router = ReplyRouter(slack_webhook_url="")

            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            router.process_referrals(
                [
                    {
                        "name": "Ben Smith",
                        "email": "ben@example.com",
                        "company": "Example Co",
                        "title": "Head of Data",
                    },
                    {
                        "name": "Cara Stone",
                        "email": "",
                        "company": "Partner Co",
                        "title": "CEO",
                    },
                ],
                company_id=1,
                source_lead_id=1,
                cursor=cursor,
            )
            conn.commit()

            cursor.execute("SELECT email, status FROM leads WHERE email = 'ben@example.com'")
            referral_lead = cursor.fetchone()
            self.assertEqual(referral_lead["email"], "ben@example.com")
            self.assertEqual(referral_lead["status"], "contact_found")

            cursor.execute("SELECT notes FROM companies WHERE id = 1")
            self.assertIn("Partner Co", cursor.fetchone()["notes"])
            conn.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
