from __future__ import annotations

import email
import imaplib
import socket
from datetime import datetime, timedelta
from email.header import decode_header
from email.utils import getaddresses
from time import monotonic
from typing import Dict, List, Optional, Tuple


class GmailImapReader:
    """Read inbound and sent Gmail folders for conversation handling."""

    def __init__(
        self,
        *,
        gmail_user: str,
        gmail_password: str,
        socket_timeout_seconds: int,
        sent_scan_max_seconds: int,
        sent_scan_max_messages: int,
        sent_scan_max_batches: int,
        sent_scan_batch_size: int,
        sent_scan_lookback_days: int,
    ):
        self.gmail_user = gmail_user
        self.gmail_password = gmail_password
        self.socket_timeout_seconds = socket_timeout_seconds
        self.sent_scan_max_seconds = sent_scan_max_seconds
        self.sent_scan_max_messages = sent_scan_max_messages
        self.sent_scan_max_batches = sent_scan_max_batches
        self.sent_scan_batch_size = sent_scan_batch_size
        self.sent_scan_lookback_days = sent_scan_lookback_days
        self.mail: Optional[imaplib.IMAP4_SSL] = None

    def connect_gmail(self) -> bool:
        """Connect to Gmail IMAP."""
        try:
            self.mail = imaplib.IMAP4_SSL(
                "imap.gmail.com",
                993,
                timeout=self.socket_timeout_seconds,
            )
            self.mail.login(self.gmail_user, self.gmail_password)
            print(f"✅ Gmail IMAP connected: {self.gmail_user}")
        except Exception as exc:
            print(f"❌ Gmail connect failed: {exc}")
            return False
        return True

    def disconnect_gmail(self):
        """Disconnect from Gmail."""
        if not self.mail:
            return

        try:
            if getattr(self.mail, "state", None) == "SELECTED":
                self.mail.close()
        except Exception:
            pass

        try:
            self.mail.logout()
        except Exception:
            pass

        self.mail = None

    @staticmethod
    def _decode_subject(subject: str) -> str:
        if not isinstance(subject, str):
            return subject

        try:
            decoded = decode_header(subject)
            return "".join(
                part.decode(encoding or "utf-8") if isinstance(part, bytes) else part
                for part, encoding in decoded
            )
        except Exception:
            return subject

    @staticmethod
    def _extract_body(message) -> str:
        if message.is_multipart():
            for part in message.walk():
                if part.get_content_type() == "text/plain":
                    payload = part.get_payload(decode=True) or b""
                    return payload.decode("utf-8", errors="ignore")
            return ""

        payload = message.get_payload(decode=True) or b""
        return payload.decode("utf-8", errors="ignore")

    def check_inbox(self) -> List[Dict]:
        """
        Check Gmail inbox for new replies from sent email addresses.

        Returns:
            List of reply emails with sender info
        """
        if not self.connect_gmail():
            return []

        replies: List[Dict] = []
        try:
            self.mail.select("INBOX")
            status, messages = self.mail.search(None, "UNSEEN")

            if status == "OK":
                for msg_id in messages[0].split():
                    status, msg_data = self.mail.fetch(msg_id, "(RFC822)")
                    if status != "OK":
                        continue

                    self.mail.store(msg_id, "+FLAGS", "\\Seen")
                    msg = email.message_from_bytes(msg_data[0][1])
                    subject = self._decode_subject(msg.get("Subject", ""))

                    replies.append(
                        {
                            "msg_id": msg_id,
                            "message_id": msg.get("Message-ID", ""),
                            "sender": msg.get("From", "unknown"),
                            "subject": subject,
                            "body": self._extract_body(msg)[:1000],
                            "date": msg.get("Date", ""),
                        }
                    )
        except Exception as exc:
            print(f"❌ Inbox check failed: {exc}")
        finally:
            self.disconnect_gmail()

        return replies

    def _select_sent_mailbox(self) -> bool:
        for mailbox in ("[Gmail]/Sent Mail", "Sent Mail", "Sent"):
            status, _ = self.mail.select(mailbox)
            if status == "OK":
                return True

        print("❌ Sent folder select failed")
        return False

    def check_sent_folder(self) -> Dict[str, Tuple[str, str]]:
        """
        Check Gmail Sent folder for outbound threading context.

        Returns:
            Dict of email -> (subject, timestamp)
        """
        if not self.connect_gmail():
            return {}

        sent_emails: Dict[str, Tuple[str, str]] = {}
        started_at = monotonic()
        scanned_count = 0
        matched_count = 0
        batches_scanned = 0
        abort_reason = "completed"

        def elapsed() -> float:
            return monotonic() - started_at

        def timeout_reached() -> bool:
            return elapsed() >= self.sent_scan_max_seconds

        try:
            if timeout_reached():
                abort_reason = "timeout"
                return sent_emails

            if not self._select_sent_mailbox():
                abort_reason = "select_failed"
                return sent_emails

            if timeout_reached():
                abort_reason = "timeout"
                return sent_emails

            since_dt = datetime.now() - timedelta(days=self.sent_scan_lookback_days)
            since_imap = since_dt.strftime("%d-%b-%Y")

            status, messages = self.mail.search(None, "SINCE", since_imap)
            if status != "OK":
                abort_reason = "search_failed"
                print(f"❌ Sent folder search failed (SINCE {since_imap})")
                return sent_emails

            msg_ids = list(messages[0].split())
            if not msg_ids:
                return sent_emails

            msg_ids.reverse()
            max_ids = msg_ids[: self.sent_scan_max_messages]

            for batch_start in range(0, len(max_ids), self.sent_scan_batch_size):
                if timeout_reached():
                    abort_reason = "timeout"
                    break
                if batches_scanned >= self.sent_scan_max_batches:
                    abort_reason = "batch_cap"
                    break
                if scanned_count >= self.sent_scan_max_messages:
                    abort_reason = "message_cap"
                    break

                batch_ids = max_ids[batch_start : batch_start + self.sent_scan_batch_size]
                batches_scanned += 1

                for msg_id in batch_ids:
                    if timeout_reached():
                        abort_reason = "timeout"
                        break
                    if scanned_count >= self.sent_scan_max_messages:
                        abort_reason = "message_cap"
                        break

                    scanned_count += 1
                    status, msg_data = self.mail.fetch(
                        msg_id,
                        "(BODY.PEEK[HEADER.FIELDS (TO SUBJECT DATE)])",
                    )
                    if status != "OK" or not msg_data or not msg_data[0]:
                        continue

                    if timeout_reached():
                        abort_reason = "timeout"
                        break

                    raw_header = msg_data[0][1]
                    if not raw_header:
                        continue

                    msg = email.message_from_bytes(raw_header)
                    subject = msg.get("Subject", "")
                    date = msg.get("Date", "")
                    to_header = msg.get("To", "")
                    to_addresses = [
                        addr.strip().lower()
                        for _, addr in getaddresses([to_header])
                        if addr and addr.strip()
                    ]

                    for to_addr in to_addresses:
                        if timeout_reached():
                            abort_reason = "timeout"
                            break
                        sent_emails[to_addr] = (subject, date)
                        matched_count += 1

                    if abort_reason == "timeout":
                        break

                if abort_reason in {"timeout", "message_cap"}:
                    break
        except (socket.timeout, TimeoutError):
            abort_reason = "timeout"
            print("❌ Sent folder check aborted: timeout")
        except imaplib.IMAP4.error as exc:
            abort_reason = "imap_error"
            print(f"❌ Sent folder check failed (imap_error): {exc}")
        except Exception as exc:
            abort_reason = "unknown_error"
            print(f"❌ Sent folder check failed: {exc}")
        finally:
            print(
                "📨 Sent scan summary: "
                f"scanned={scanned_count}, matched={matched_count}, "
                f"batches={batches_scanned}, elapsed={elapsed():.1f}s, reason={abort_reason}"
            )
            self.disconnect_gmail()

        return sent_emails
