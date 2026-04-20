from __future__ import annotations

from datetime import datetime

from app.domain.state_machine import set_lead_status
from typing import Callable, Dict, List

from app.core.database import db_connection


class ReplyProcessor:
    """Apply reply outcomes to the database and trigger downstream routing."""

    def __init__(
        self,
        *,
        classifier,
        router,
        unsubscribe_handler,
        db_connection_factory: Callable = db_connection,
    ):
        self.classifier = classifier
        self.router = router
        self.unsubscribe_handler = unsubscribe_handler
        self.db_connection_factory = db_connection_factory

    @staticmethod
    def _extract_sender_email(sender: str) -> str:
        return sender.split("<")[-1].rstrip(">").strip() if "<" in sender else sender.strip()

    @staticmethod
    def _lead_dict(lead_row, email_addr: str) -> Dict:
        return {
            "id": lead_row["id"],
            "first_name": lead_row["first_name"],
            "last_name": lead_row["last_name"],
            "job_title": lead_row["job_title"],
            "company_id": lead_row["company_id"],
            "company_name": lead_row["company_name"],
            "email": email_addr,
        }

    @staticmethod
    def _email_record_dict(email_row) -> Dict:
        if not email_row:
            return {"subject": "N/A"}
        return {"subject": email_row["subject"]}

    @staticmethod
    def _initialize_stats() -> Dict:
        return {
            "processed": 0,
            "classified": 0,
            "updated": 0,
            "alerts": 0,
            "classifications": {},
        }

    def _fetch_lead(self, cursor, email_addr: str):
        cursor.execute(
            """
            SELECT l.id, l.first_name, l.last_name, l.job_title,
                   c.id as company_id, c.name as company_name
            FROM leads l
            JOIN companies c ON c.id = l.company_id
            WHERE LOWER(l.email) = LOWER(?)
            """,
            (email_addr,),
        )
        return cursor.fetchone()

    def _fetch_latest_email_record(self, cursor, lead_id: int):
        cursor.execute(
            """
            SELECT id, subject
            FROM emails
            WHERE lead_id = ?
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (lead_id,),
        )
        return cursor.fetchone()

    def _reply_exists(self, cursor, message_id: str) -> bool:
        if not message_id:
            return False
        cursor.execute("SELECT id FROM replies WHERE message_id = ?", (message_id,))
        return cursor.fetchone() is not None

    @staticmethod
    def _store_reply(
        cursor,
        *,
        lead_id: int,
        company_id: int,
        body: str,
        classification: str,
        sentiment: str,
        confidence: float,
        message_id: str,
    ):
        cursor.execute(
            """
            INSERT INTO replies
            (lead_id, company_id, raw_body, classification, sentiment, confidence, received_at, message_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                lead_id,
                company_id,
                body,
                classification,
                sentiment,
                confidence,
                datetime.now().isoformat(),
                message_id,
            ),
        )

    def process_replies(self, new_replies: List[Dict]) -> Dict:
        """Classify inbox replies and apply their database side effects."""
        stats = self._initialize_stats()
        pending_unsubscribes: List[int] = []

        try:
            with self.db_connection_factory() as conn:
                cursor = conn.cursor()

                for reply in new_replies:
                    sender = reply["sender"]
                    email_addr = self._extract_sender_email(sender)
                    lead_row = self._fetch_lead(cursor, email_addr)

                    if not lead_row:
                        print(f"⏭️  Unknown sender: {email_addr}")
                        stats["processed"] += 1
                        continue

                    lead = self._lead_dict(lead_row, email_addr)
                    email_record = self._email_record_dict(
                        self._fetch_latest_email_record(cursor, lead["id"])
                    )

                    print(f"🤖 Classifying reply from {lead['first_name']} {lead['last_name']}...")
                    classification_result = self.classifier.classify_reply(
                        reply["body"],
                        lead,
                        email_record,
                    )

                    classification = classification_result.get("classification", "other")
                    sentiment = classification_result.get("sentiment", "neutral")
                    confidence = classification_result.get("confidence", 0.0)

                    print(f"   → {classification} ({sentiment}, {confidence:.1%} confidence)")

                    message_id = reply.get("message_id", "")
                    if self._reply_exists(cursor, message_id):
                        print(f"  ⏭️  Duplicate message_id, skipping: {message_id[:40]}")
                        stats["processed"] += 1
                        continue

                    self._store_reply(
                        cursor,
                        lead_id=lead["id"],
                        company_id=lead["company_id"],
                        body=reply["body"],
                        classification=classification,
                        sentiment=sentiment,
                        confidence=confidence,
                        message_id=message_id,
                    )

                    if classification != "other":
                        should_process_unsubscribe = self._apply_company_memory_update(
                            cursor,
                            lead["company_id"],
                            lead["id"],
                            classification,
                        )
                        if should_process_unsubscribe:
                            pending_unsubscribes.append(lead["id"])
                        stats["updated"] += 1

                    if classification == "referral":
                        referrals = self.classifier.extract_referrals(reply["body"])
                        if referrals:
                            print(f"   → Found {len(referrals)} referrals")
                            self.router.process_referrals(
                                referrals,
                                lead["company_id"],
                                lead["id"],
                                cursor,
                            )

                    self.router.post_slack_alert(classification, lead, reply)
                    if classification in ["interested", "referral", "other"]:
                        stats["alerts"] += 1

                    stats["processed"] += 1
                    stats["classified"] += 1
                    stats["classifications"][classification] = (
                        stats["classifications"].get(classification, 0) + 1
                    )
        except Exception as exc:
            print(f"❌ Processing error: {exc}")

        for lead_id in pending_unsubscribes:
            self._process_unsubscribe(lead_id)

        return stats

    def _apply_company_memory_update(
        self,
        cursor,
        company_id: int,
        lead_id: int,
        classification: str,
    ) -> bool:
        cursor.execute(
            """
            UPDATE companies
            SET last_replied_at = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (datetime.now().isoformat(), datetime.now().isoformat(), company_id),
        )

        new_status = "replied"
        should_process_unsubscribe = False
        if classification == "interested":
            new_status = "interested"
        elif classification == "unsubscribe":
            new_status = "unsubscribed"
            should_process_unsubscribe = True
        elif classification == "not_now":
            new_status = "not_now"
        elif classification == "wrong_person":
            new_status = "wrong_person"

        set_lead_status(cursor, lead_id, new_status)

        if classification == "wrong_person":
            cursor.execute(
                """
                UPDATE companies
                SET status = 'qualified',
                    updated_at = ?
                WHERE id = ?
                """,
                (datetime.now().isoformat(), company_id),
            )
            print(f"  🔄 Company {company_id} queued for new contact lookup (wrong_person)")

        print(f"✅ Updated memory: lead {lead_id} → {new_status}")
        return should_process_unsubscribe

    def _process_unsubscribe(self, lead_id: int):
        token = self.unsubscribe_handler.generate_unsubscribe_token(lead_id)
        self.unsubscribe_handler.process_unsubscribe(token, method="reply")
        print(f"✅ Central unsubscribe processed for lead {lead_id} (reply)")

    def update_company_memory(self, company_id: int, lead_id: int, classification: str):
        """
        Update company.last_replied_at and engagement history.

        Args:
            company_id: Company of replying lead
            lead_id: Lead that replied
            classification: Reply classification
        """
        try:
            with self.db_connection_factory() as conn:
                should_process_unsubscribe = self._apply_company_memory_update(
                    conn.cursor(),
                    company_id,
                    lead_id,
                    classification,
                )

            if should_process_unsubscribe:
                self._process_unsubscribe(lead_id)
        except Exception as exc:
            print(f"❌ Memory update failed: {exc}")
