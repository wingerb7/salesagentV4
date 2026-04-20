"""
SalesAgent V4 — Conversation Agent

Monitors inbound replies and classifies them via Claude AI.

Classification categories:
  - interested: Wants to discuss, requests demo/call, asks questions
  - not_now: Interested but wrong timing (revisit 90-180 days)
  - out_of_office: Auto-reply with return date
  - wrong_person: Not the right contact, refer to someone else
  - unsubscribe: Opts out, wants off list
  - referral: Refers you to another company/person
  - other: Unclear, needs human review

Sentiment analysis (positive/neutral/negative):
  - Used for hercheck timing on 'not_now' classifications

Outbound threading:
  - Scans Gmail Sent folder to detect when prospect replies to our email
  - Updates lead status to 'in_conversation' (pauses all triggers)
  - Tracks conversation history

Output:
  - Reply classification in replies table
  - Lead status update (replied, interested, etc.)
  - Slack alerts for 'interested' and 'referral'

Execution: Daily at 17:00
"""

import os
import sys
from typing import Dict, List, Tuple

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from anthropic import Anthropic
from app.domain.reply.classifier import ReplyClassifier
from app.domain.reply.processor import ReplyProcessor
from app.domain.reply.router import ReplyRouter
from app.integrations.gmail.imap_reader import GmailImapReader
from app.modules.unsubscribe_handler import UnsubscribeHandler
from config import EMAIL_SENDER_ADDRESS, EMAIL_SENDER_PASSWORD


class ConversationAgent:
    """Classifies replies and manages conversations."""

    @staticmethod
    def _env_int(name: str, default: int) -> int:
        """Read integer env var safely."""
        raw = os.getenv(name)
        if raw is None:
            return default
        try:
            value = int(raw)
            return value if value > 0 else default
        except Exception:
            return default

    def __init__(self):
        """Initialize conversation agent."""
        self.gmail_user = EMAIL_SENDER_ADDRESS
        self.gmail_password = EMAIL_SENDER_PASSWORD
        self.client = Anthropic()
        self.unsubscribe_handler = UnsubscribeHandler()
        self.IMAP_SOCKET_TIMEOUT_SECONDS = self._env_int(
            "CONVERSATION_IMAP_TIMEOUT_SECONDS", 15
        )
        self.SENT_SCAN_MAX_SECONDS = self._env_int(
            "CONVERSATION_MAX_SENT_SCAN_SECONDS", 25
        )
        self.SENT_SCAN_MAX_MESSAGES = self._env_int(
            "CONVERSATION_MAX_SENT_SCAN_MESSAGES", 300
        )
        self.SENT_SCAN_MAX_BATCHES = self._env_int(
            "CONVERSATION_MAX_SENT_SCAN_BATCHES", 20
        )
        self.SENT_SCAN_BATCH_SIZE = self._env_int(
            "CONVERSATION_SENT_SCAN_BATCH_SIZE", 25
        )
        self.SENT_SCAN_LOOKBACK_DAYS = self._env_int(
            "CONVERSATION_SENT_LOOKBACK_DAYS", 14
        )
        self.gmail_reader = GmailImapReader(
            gmail_user=self.gmail_user,
            gmail_password=self.gmail_password,
            socket_timeout_seconds=self.IMAP_SOCKET_TIMEOUT_SECONDS,
            sent_scan_max_seconds=self.SENT_SCAN_MAX_SECONDS,
            sent_scan_max_messages=self.SENT_SCAN_MAX_MESSAGES,
            sent_scan_max_batches=self.SENT_SCAN_MAX_BATCHES,
            sent_scan_batch_size=self.SENT_SCAN_BATCH_SIZE,
            sent_scan_lookback_days=self.SENT_SCAN_LOOKBACK_DAYS,
        )
        self.reply_classifier = ReplyClassifier(self.client)
        self.reply_router = ReplyRouter()
        self.reply_processor = ReplyProcessor(
            classifier=self.reply_classifier,
            router=self.reply_router,
            unsubscribe_handler=self.unsubscribe_handler,
        )

    @property
    def mail(self):
        return self.gmail_reader.mail

    @mail.setter
    def mail(self, value):
        self.gmail_reader.mail = value

    def connect_gmail(self):
        """Connect to Gmail IMAP."""
        return self.gmail_reader.connect_gmail()

    def disconnect_gmail(self):
        """Disconnect from Gmail."""
        self.gmail_reader.disconnect_gmail()

    def check_inbox(self) -> List[Dict]:
        """
        Check Gmail inbox for new replies from sent email addresses.

        Returns:
            List of reply emails with sender info
        """
        return self.gmail_reader.check_inbox()

    def check_sent_folder(self) -> Dict[str, Tuple[str, str]]:
        """
        Check Gmail Sent folder for outbound threading context.

        Returns:
            Dict of email -> (subject, timestamp)
        """
        return self.gmail_reader.check_sent_folder()

    def classify_reply(self, email_body: str, lead: Dict, email_record: Dict) -> Dict:
        """
        Classify inbound reply via Claude AI.

        Args:
            email_body: Raw reply email text
            lead: Lead data for context
            email_record: Original outbound email

        Returns:
            Classification data (category, sentiment, confidence, reasoning)
        """
        return self.reply_classifier.classify_reply(email_body, lead, email_record)

    def analyze_sentiment(self, email_body: str) -> str:
        """
        Analyze sentiment of reply (positive/neutral/negative).

        Args:
            email_body: Reply text

        Returns:
            Sentiment label
        """
        return self.reply_classifier.analyze_sentiment(email_body)

    def extract_referrals(self, email_body: str) -> List[Dict]:
        """
        Extract referenced person/company if classification = 'referral'.

        Args:
            email_body: Reply text

        Returns:
            List of referrals (name, email, company if available)
        """
        return self.reply_classifier.extract_referrals(email_body)

    def process_referrals(self, referrals: List[Dict], company_id: int, source_lead_id: int, cursor):
        """
        Route extracted referrals into the pipeline.

        - If the referred person has an email: insert as new lead (status=contact_found)
          so the qualification agent can score and route them.
        - If no email but company name is known: store as a note on the company for
          manual follow-up.
        - Skips referrals already in the leads table.

        Args:
            referrals: List of dicts with name/email/company/title
            company_id: Company of the referring lead
            source_lead_id: Lead that triggered the referral
            cursor: Active DB cursor (within existing transaction)
        """
        self.reply_router.process_referrals(referrals, company_id, source_lead_id, cursor)

    def update_company_memory(self, company_id: int, lead_id: int, classification: str):
        """
        Update company.last_replied_at and engagement history.

        Args:
            company_id: Company of replying lead
            lead_id: Lead that replied
            classification: Reply classification
        """
        self.reply_processor.update_company_memory(company_id, lead_id, classification)

    def post_slack_alert(self, classification: str, lead: Dict, reply: Dict):
        """
        Post Slack alert for interested/referral/other classifications.

        Args:
            classification: Reply type
            lead: Lead data
            reply: Original reply data
        """
        self.reply_router.post_slack_alert(classification, lead, reply)

    def run(self):
        """Execute reply monitoring and classification."""
        print("\n" + "="*80)
        print("▶️  CONVERSATION AGENT — Processing Replies")
        print("="*80)
        
        # Get recent sent emails for threading
        sent_emails = self.check_sent_folder()
        print(f"📨 Cached {len(sent_emails)} sent emails for threading")
        
        # Check inbox for new replies
        new_replies = self.check_inbox()
        print(f"📬 Found {len(new_replies)} new emails in inbox")
        
        if not new_replies:
            print("✅ No new replies to process")
            return

        stats = self.reply_processor.process_replies(new_replies)
        
        # Summary
        print(f"\n📊 Conversation Agent Statistics:")
        print(f"  ✓ Processed: {stats['processed']}")
        print(f"  ✓ Classified: {stats['classified']}")
        print(f"  ✓ Updated: {stats['updated']}")
        print(f"  ✓ Slack alerts: {stats['alerts']}")
        for classification, count in sorted(stats["classifications"].items()):
            print(f"    - {classification}: {count}")
        
        print(f"\n✅ Conversation Agent complete!")


if __name__ == "__main__":
    agent = ConversationAgent()
    agent.run()
