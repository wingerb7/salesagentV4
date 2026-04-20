import os
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta

from app.modules.time_based_followup_engine import TimeBasedFollowUpEngine
from app.workflows.email_sending.orchestration import EmailSendingOrchestrationWorkflow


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


def _build_followup_db(path: str):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.executescript(
        """
        CREATE TABLE companies (
            id INTEGER PRIMARY KEY,
            name TEXT,
            country TEXT
        );

        CREATE TABLE signals (
            id INTEGER PRIMARY KEY,
            signal_type TEXT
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
            priority_score INTEGER,
            signal_id INTEGER,
            unsubscribe_token TEXT,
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
            slack_ts TEXT,
            review_status TEXT,
            status TEXT,
            scheduled_at TEXT,
            sent_at TEXT,
            message_id TEXT,
            tracking_pixel TEXT,
            created_at TEXT,
            updated_at TEXT
        );

        CREATE TABLE replies (
            id INTEGER PRIMARY KEY,
            lead_id INTEGER,
            company_id INTEGER,
            email_id INTEGER,
            raw_body TEXT,
            classification TEXT,
            sentiment TEXT,
            confidence REAL,
            message_id TEXT,
            slack_alerted INTEGER,
            received_at TEXT
        );

        CREATE TABLE unsubscribe_log (
            id INTEGER PRIMARY KEY,
            lead_id INTEGER,
            company_id INTEGER,
            token TEXT,
            method TEXT,
            unsubscribed_at TEXT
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


def _now_str(offset_days: int = 0) -> str:
    return (datetime.now() - timedelta(days=offset_days)).strftime("%Y-%m-%d %H:%M:%S")


def _seed_company_and_lead(
    cursor,
    *,
    lead_id: int,
    company_id: int = 1,
    lead_status: str = "emailed",
    country: str = "NL",
    priority_score: int = 90,
):
    cursor.execute(
        "INSERT INTO companies (id, name, country) VALUES (?, ?, ?)",
        (company_id, "Acme BV", country),
    )
    cursor.execute(
        """
        INSERT INTO leads
        (id, company_id, company_domain, first_name, last_name, email, job_title, status, priority_score, signal_id, unsubscribe_token, updated_at)
        VALUES (?, ?, 'acme.test', 'Mila', 'Jansen', 'mila@example.com', 'Head of Data', ?, ?, NULL, NULL, ?)
        """,
        (lead_id, company_id, lead_status, priority_score, _now_str()),
    )


def _seed_sent_email(
    cursor,
    *,
    email_id: int,
    lead_id: int,
    company_id: int = 1,
    sequence_step: int,
    days_old: int,
    subject: str | None = None,
    trigger_type: str | None = None,
    status: str = "sent",
    review_status: str = "auto_sent",
):
    cursor.execute(
        """
        INSERT INTO emails
        (id, lead_id, company_id, subject, body_text, sequence_step, trigger_type,
         review_status, status, sent_at, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            email_id,
            lead_id,
            company_id,
            subject or f"Step {sequence_step}",
            f"Body {sequence_step}",
            sequence_step,
            trigger_type,
            review_status,
            status,
            _now_str(days_old),
            _now_str(days_old),
            _now_str(days_old),
        ),
    )


class TestTimeBasedFollowUpEngine(unittest.TestCase):
    def test_dry_run_does_not_create_drafts(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "followup.sqlite")
            _build_followup_db(db_path)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                _seed_company_and_lead(cursor, lead_id=100, lead_status="emailed")
                _seed_sent_email(cursor, email_id=100, lead_id=100, sequence_step=1, days_old=5)

            engine = TimeBasedFollowUpEngine(
                db_connection_factory=lambda: _db_connection_factory(db_path),
                copy_builder_fn=lambda lead, rule: (f"{rule.trigger_type} subject", f"{rule.trigger_type} body"),
            )

            results = engine.run_all_triggers(dry_run=True)

            self.assertEqual(results["silence_4d"], [100])
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT COUNT(*) FROM emails WHERE lead_id = ? AND trigger_type = 'silence_4d'",
                    (100,),
                )
                self.assertEqual(cursor.fetchone()[0], 0)

    def test_silence_4d_generates_exactly_one_step_2_draft(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "followup.sqlite")
            _build_followup_db(db_path)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                _seed_company_and_lead(cursor, lead_id=1, lead_status="emailed")
                _seed_sent_email(cursor, email_id=1, lead_id=1, sequence_step=1, days_old=5)

            engine = TimeBasedFollowUpEngine(
                db_connection_factory=lambda: _db_connection_factory(db_path),
                copy_builder_fn=lambda lead, rule: (f"{rule.trigger_type} subject", f"{rule.trigger_type} body"),
            )

            results = engine.run_all_triggers()

            self.assertEqual(results["silence_4d"], [1])
            self.assertEqual(results["silence_9d"], [])
            self.assertEqual(results["silence_21d"], [])

            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT subject, body_text, sequence_step, trigger_type, status, review_status
                    FROM emails
                    WHERE lead_id = ? AND trigger_type = 'silence_4d'
                    """,
                    (1,),
                )
                rows = cursor.fetchall()

            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["sequence_step"], 2)
            self.assertEqual(rows[0]["status"], "draft")
            self.assertEqual(rows[0]["review_status"], "pending")

    def test_silence_9d_generates_exactly_one_step_3_draft(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "followup.sqlite")
            _build_followup_db(db_path)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                _seed_company_and_lead(cursor, lead_id=2, lead_status="emailed")
                _seed_sent_email(cursor, email_id=2, lead_id=2, sequence_step=2, days_old=10)

            engine = TimeBasedFollowUpEngine(
                db_connection_factory=lambda: _db_connection_factory(db_path),
                copy_builder_fn=lambda lead, rule: (f"{rule.trigger_type} subject", f"{rule.trigger_type} body"),
            )

            results = engine.run_all_triggers()

            self.assertEqual(results["silence_4d"], [])
            self.assertEqual(results["silence_9d"], [2])
            self.assertEqual(results["silence_21d"], [])

            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT sequence_step, trigger_type, status, review_status
                    FROM emails
                    WHERE lead_id = ? AND trigger_type = 'silence_9d'
                    """,
                    (2,),
                )
                rows = cursor.fetchall()

            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["sequence_step"], 3)
            self.assertEqual(rows[0]["status"], "draft")
            self.assertEqual(rows[0]["review_status"], "pending")

    def test_silence_21d_generates_exactly_one_step_4_draft(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "followup.sqlite")
            _build_followup_db(db_path)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                _seed_company_and_lead(cursor, lead_id=3, lead_status="emailed")
                _seed_sent_email(cursor, email_id=3, lead_id=3, sequence_step=3, days_old=22)

            engine = TimeBasedFollowUpEngine(
                db_connection_factory=lambda: _db_connection_factory(db_path),
                copy_builder_fn=lambda lead, rule: (f"{rule.trigger_type} subject", f"{rule.trigger_type} body"),
            )

            results = engine.run_all_triggers()

            self.assertEqual(results["silence_4d"], [])
            self.assertEqual(results["silence_9d"], [])
            self.assertEqual(results["silence_21d"], [3])

            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT sequence_step, trigger_type, status, review_status
                    FROM emails
                    WHERE lead_id = ? AND trigger_type = 'silence_21d'
                    """,
                    (3,),
                )
                rows = cursor.fetchall()

            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["sequence_step"], 4)
            self.assertEqual(rows[0]["status"], "draft")
            self.assertEqual(rows[0]["review_status"], "pending")

    def test_stop_conditions_block_followups(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "followup.sqlite")
            _build_followup_db(db_path)

            cases = [
                ("replied", None, "replied"),
                ("interested", None, "interested"),
                ("in_conversation", None, "in_conversation"),
                ("unsubscribed", None, "unsubscribed"),
                ("archived", None, "archived"),
                ("not_now", None, "not_now"),
                ("bounce_event", "hard_bounce", "emailed"),
            ]

            for idx, (_, event_type, lead_status) in enumerate(cases, start=10):
                with _db_connection_factory(db_path) as conn:
                    cursor = conn.cursor()
                    cursor.execute("DELETE FROM emails")
                    cursor.execute("DELETE FROM leads")
                    cursor.execute("DELETE FROM companies")
                    cursor.execute("DELETE FROM replies")
                    cursor.execute("DELETE FROM unsubscribe_log")
                    cursor.execute("DELETE FROM events")
                    _seed_company_and_lead(cursor, lead_id=idx, lead_status=lead_status)
                    _seed_sent_email(cursor, email_id=idx, lead_id=idx, sequence_step=1, days_old=5)
                    if lead_status == "unsubscribed":
                        cursor.execute(
                            "INSERT INTO unsubscribe_log (id, lead_id, company_id, token, method, unsubscribed_at) VALUES (?, ?, 1, 'tok', 'manual', ?)",
                            (idx, idx, _now_str()),
                        )
                    elif lead_status == "archived":
                        cursor.execute("UPDATE leads SET status = 'archived' WHERE id = ?", (idx,))
                    elif lead_status == "not_now":
                        cursor.execute("UPDATE leads SET status = 'not_now' WHERE id = ?", (idx,))
                    elif lead_status == "interested":
                        cursor.execute("INSERT INTO replies (id, lead_id, company_id, email_id, raw_body, classification, sentiment, confidence, message_id, slack_alerted, received_at) VALUES (?, ?, 1, ?, 'body', 'interested', 'positive', 0.95, 'msg', 0, ?)",
                                       (idx, idx, idx, _now_str()))
                    elif lead_status == "replied":
                        cursor.execute("INSERT INTO replies (id, lead_id, company_id, email_id, raw_body, classification, sentiment, confidence, message_id, slack_alerted, received_at) VALUES (?, ?, 1, ?, 'body', 'other', 'neutral', 0.80, 'msg', 0, ?)",
                                       (idx, idx, idx, _now_str()))
                    elif lead_status == "in_conversation":
                        cursor.execute("UPDATE leads SET status = 'in_conversation' WHERE id = ?", (idx,))
                    if event_type:
                        cursor.execute(
                            "INSERT INTO events (id, email_id, lead_id, company_id, event_type, occurred_at) VALUES (?, ?, ?, 1, ?, ?)",
                            (idx, idx, idx, event_type, _now_str()),
                        )

                engine = TimeBasedFollowUpEngine(
                    db_connection_factory=lambda: _db_connection_factory(db_path),
                    copy_builder_fn=lambda lead, rule: (f"{rule.trigger_type} subject", f"{rule.trigger_type} body"),
                )
                results = engine.run_all_triggers()
                self.assertEqual(results["silence_4d"], [])
                self.assertEqual(results["silence_9d"], [])
                self.assertEqual(results["silence_21d"], [])

                with _db_connection_factory(db_path) as conn:
                    cursor = conn.cursor()
                    cursor.execute(
                        "SELECT COUNT(*) FROM emails WHERE lead_id = ? AND trigger_type IS NOT NULL",
                        (idx,),
                    )
                    self.assertEqual(cursor.fetchone()[0], 0)

    def test_duplicate_follow_up_is_not_created(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "followup.sqlite")
            _build_followup_db(db_path)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                _seed_company_and_lead(cursor, lead_id=20, lead_status="emailed")
                _seed_sent_email(cursor, email_id=20, lead_id=20, sequence_step=1, days_old=5)
                _seed_sent_email(
                    cursor,
                    email_id=21,
                    lead_id=20,
                    sequence_step=2,
                    days_old=1,
                    trigger_type="silence_4d",
                    status="draft",
                    review_status="pending",
                )

            engine = TimeBasedFollowUpEngine(
                db_connection_factory=lambda: _db_connection_factory(db_path),
                copy_builder_fn=lambda lead, rule: (f"{rule.trigger_type} subject", f"{rule.trigger_type} body"),
            )

            results = engine.run_all_triggers()

            self.assertEqual(results["silence_4d"], [])
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM emails
                    WHERE lead_id = ? AND trigger_type = 'silence_4d'
                    """,
                    (20,),
                )
                self.assertEqual(cursor.fetchone()[0], 1)

    def test_follow_up_draft_is_selected_by_orchestration(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "followup.sqlite")
            _build_followup_db(db_path)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                _seed_company_and_lead(cursor, lead_id=30, lead_status="emailed")
                _seed_sent_email(cursor, email_id=30, lead_id=30, sequence_step=1, days_old=5)

            engine = TimeBasedFollowUpEngine(
                db_connection_factory=lambda: _db_connection_factory(db_path),
                copy_builder_fn=lambda lead, rule: (f"{rule.trigger_type} subject", f"{rule.trigger_type} body"),
            )
            engine.run_all_triggers()

            routed_to_review: list[int] = []

            workflow = EmailSendingOrchestrationWorkflow(
                db_connection_factory=lambda: _db_connection_factory(db_path),
                auto_send_threshold=85,
            )
            workflow.run_orchestration_pipeline(
                week_number=1,
                calculate_daily_limit_fn=lambda: 5,
                check_bounce_rate_fn=lambda: False,
                route_to_review_fn=lambda email_id: routed_to_review.append(email_id),
                route_to_auto_send_fn=lambda email_id: None,
                post_slack_review_notification_fn=lambda email_id: True,
            )

            self.assertEqual(len(routed_to_review), 1)

    def test_followup_subject_uses_original_outbound_subject(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "followup.sqlite")
            _build_followup_db(db_path)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                _seed_company_and_lead(cursor, lead_id=40, lead_status="emailed")
                _seed_sent_email(
                    cursor,
                    email_id=40,
                    lead_id=40,
                    sequence_step=1,
                    days_old=5,
                    subject="Quarterly update on data stack",
                )

            engine = TimeBasedFollowUpEngine(
                db_connection_factory=lambda: _db_connection_factory(db_path),
                copy_builder_fn=lambda lead, rule: ("Generated follow-up subject", f"{rule.trigger_type} body"),
            )

            engine.run_all_triggers()

            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT subject
                    FROM emails
                    WHERE lead_id = ? AND trigger_type = 'silence_4d'
                    """,
                    (40,),
                )
                row = cursor.fetchone()

            self.assertIsNotNone(row)
            self.assertEqual(row["subject"], "Quarterly update on data stack")

    def test_followup_subject_keeps_existing_re_prefix(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "followup.sqlite")
            _build_followup_db(db_path)
            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                _seed_company_and_lead(cursor, lead_id=41, lead_status="emailed")
                _seed_sent_email(
                    cursor,
                    email_id=41,
                    lead_id=41,
                    sequence_step=1,
                    days_old=5,
                    subject="Re: Quarterly update on data stack",
                )

            engine = TimeBasedFollowUpEngine(
                db_connection_factory=lambda: _db_connection_factory(db_path),
                copy_builder_fn=lambda lead, rule: ("Generated follow-up subject", f"{rule.trigger_type} body"),
            )

            engine.run_all_triggers()

            with _db_connection_factory(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT subject
                    FROM emails
                    WHERE lead_id = ? AND trigger_type = 'silence_4d'
                    """,
                    (41,),
                )
                row = cursor.fetchone()

            self.assertIsNotNone(row)
            self.assertEqual(row["subject"], "Re: Quarterly update on data stack")


if __name__ == "__main__":
    unittest.main(verbosity=2)
