"""
SalesAgent V4 — Email Sender Module

Sends emails via Gmail SMTP with tracking integration.

Features:
  - Rate limiting (configurable seconds between sends)
  - Bounce detection and handling
  - Warmup schedule adherence
  - Message-ID tracking for reply threading

Output: Updates email record with:
  - message_id (SMTP Message-ID header for threading)
  - sent_at timestamp
  - status = 'sent'
"""

import smtplib
import ssl
import time
import uuid
import re
import email
import imaplib
import socket
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.image import MIMEImage
from email.header import decode_header
from email.utils import getaddresses, parsedate_to_datetime
from datetime import datetime
from datetime import timedelta
from typing import Optional, Tuple
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from config import (
    EMAIL_SENDER_ADDRESS,
    EMAIL_SENDER_PASSWORD,
    TEST_MODE,
    TEST_RECIPIENT_EMAIL,
    get_daily_send_limit,
)
from app.core.database import get_connection, db_connection
from app.modules.unsubscribe_handler import UnsubscribeHandler
from app.domain.state_machine import is_post_send_lead_status, release_signal, set_lead_status, use_signal

# Rate limiting: seconds between sends
SEND_DELAY = 2
IMAP_LOOKBACK_DAYS = 2
IMAP_POLL_ATTEMPTS = 3
IMAP_POLL_DELAY_SECONDS = 0.5
IMAP_SOCKET_TIMEOUT_SECONDS = 10
EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

_ASSETS_DIR = os.path.join(os.path.dirname(__file__), "signature_assets")


def _load_image(filename: str) -> bytes | None:
    path = os.path.join(_ASSETS_DIR, filename)
    if os.path.exists(path):
        with open(path, "rb") as f:
            return f.read()
    return None


EMAIL_SIGNATURE_HTML = """<br><br>
--<br><br>
Kind Regards,<br><br>
<img src="cid:profile" width="110" height="110" style="border-radius:50%"><br><br>
<strong>Bart Wingelaar</strong><br>
Co-Founder<br><br>
06 - 15456873 | <a href="https://www.linkedin.com/in/bartwingelaar/">LinkedIn</a><br><br>
<img src="cid:logo" height="100">
"""
LEGACY_UNSUBSCRIBE_LINE_RE = re.compile(
    r"(?:\s|<br\s*/?>)*-*(?:\s|<br\s*/?>)*"
    r"Wil je geen e-mails meer ontvangen\?\s*Klik hier om je uit te schrijven:\s*"
    r"https?://localhost:8080/unsubscribe/[^\s<\"']+",
    flags=re.IGNORECASE,
)
LEGACY_UNSUBSCRIBE_URL_RE = re.compile(
    r"https?://localhost:8080/unsubscribe/[^\s<\"']+",
    flags=re.IGNORECASE,
)
LEGACY_TRACKING_PIXEL_RE = re.compile(
    r"<img\b[^>]*src\s*=\s*[\"']https?://salesagent\.local/pixel/[^\"']+[\"'][^>]*\/?>",
    flags=re.IGNORECASE,
)
LEGACY_TRACKING_PIXEL_URL_RE = re.compile(
    r"https?://salesagent\.local/pixel/[^\s<\"']+",
    flags=re.IGNORECASE,
)


class EmailSendError(Exception):
    """Custom exception for email sending errors"""
    def __init__(self, code: int, msg: str):
        self.code = code
        self.msg = msg
        super().__init__(f"[{code}] {msg}")


def _is_valid_email(value: str) -> bool:
    return bool(EMAIL_REGEX.match((value or "").strip()))


def _strip_legacy_unsubscribe_footer(body: str) -> str:
    """Remove the old localhost unsubscribe footer from legacy bodies."""
    cleaned = body or ""
    cleaned = LEGACY_UNSUBSCRIBE_LINE_RE.sub("", cleaned)
    cleaned = re.sub(
        r"Wil je geen e-mails meer ontvangen\?\s*Klik hier om je uit te schrijven:\s*",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = LEGACY_UNSUBSCRIBE_URL_RE.sub("", cleaned)
    cleaned = re.sub(r"(?:\n\s*){3,}", "\n\n", cleaned)
    cleaned = re.sub(r"(?:<br\s*/?>\s*){3,}", "<br><br>", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"(?:\s|<br\s*/?>)*---(?:\s|<br\s*/?>)*$", "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


def _strip_legacy_tracking_pixel(body: str) -> str:
    """Remove the old localhost tracking pixel from legacy HTML bodies."""
    cleaned = body or ""
    cleaned = LEGACY_TRACKING_PIXEL_RE.sub("", cleaned)
    cleaned = LEGACY_TRACKING_PIXEL_URL_RE.sub("", cleaned)
    cleaned = re.sub(r"(?:<br\s*/?>\s*){2,}", "<br>", cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


def _emails_sent_today_count() -> int:
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT COUNT(*) FROM emails
                WHERE status = 'sent'
                  AND DATE(sent_at) = DATE('now', 'localtime')
                """
            )
            row = cursor.fetchone()
            return int(row[0] or 0) if row else 0
    except Exception as e:
        print(f"⚠️  Failed to count emails sent today: {e}")
        return 0


def _normalize_status(value: object) -> str:
    return str(value or "").strip().lower()


def _email_is_already_sent(status: object, sent_at: object) -> bool:
    return _normalize_status(status) == "sent" or sent_at is not None


def _get_reply_parent_message_id(email_id: int) -> str | None:
    """
    Return the message_id of the most recent sent email for the same lead.

    Only follow-up emails (sequence_step > 1 and trigger_type present) are threaded.
    """
    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT parent.message_id
            FROM emails current
            JOIN emails parent ON parent.lead_id = current.lead_id
            WHERE current.id = ?
              AND current.sequence_step > 1
              AND current.trigger_type IS NOT NULL
              AND parent.id != current.id
              AND parent.sent_at IS NOT NULL
              AND parent.message_id IS NOT NULL
              AND parent.message_id NOT LIKE '%@salesagent.local%'
            ORDER BY datetime(parent.sent_at) DESC, parent.id DESC
            LIMIT 1
            """,
            (email_id,),
        )
        row = cursor.fetchone()
        return row[0] if row else None


def _decode_header_value(value: str) -> str:
    if not isinstance(value, str):
        return str(value or "")

    try:
        decoded = decode_header(value)
        return "".join(
            part.decode(encoding or "utf-8") if isinstance(part, bytes) else part
            for part, encoding in decoded
        )
    except Exception:
        return value


def _select_sent_mailbox(mail) -> bool:
    for mailbox in ("[Gmail]/Sent Mail", "Sent Mail", "Sent"):
        status, _ = mail.select(mailbox)
        if status == "OK":
            return True
    return False


def _fetch_actual_sent_message_id(
    *,
    actual_recipient: str,
    subject: str,
    sent_started_at: datetime,
) -> str | None:
    """
    Read the canonical Message-ID from Gmail's Sent folder after SMTP send.

    This is a best-effort lookup: if IMAP is unavailable or Gmail has not yet
    exposed the sent copy, we fall back to the locally generated value.
    """
    recipient = (actual_recipient or "").strip().lower()
    expected_subject = (subject or "").strip()
    if not recipient or not expected_subject:
        return None

    since_dt = (sent_started_at - timedelta(days=IMAP_LOOKBACK_DAYS)).strftime("%d-%b-%Y")
    sent_started_at_aware = sent_started_at.astimezone()
    cutoff_dt = sent_started_at_aware - timedelta(minutes=2)

    for attempt in range(IMAP_POLL_ATTEMPTS):
        mail = None
        try:
            mail = imaplib.IMAP4_SSL(
                "imap.gmail.com",
                993,
                timeout=IMAP_SOCKET_TIMEOUT_SECONDS,
            )
            mail.login(EMAIL_SENDER_ADDRESS, EMAIL_SENDER_PASSWORD)
            if not _select_sent_mailbox(mail):
                return None

            status, messages = mail.search(None, "SINCE", since_dt)
            if status != "OK" or not messages:
                return None

            msg_ids = list(messages[0].split())
            msg_ids.reverse()
            for msg_id in msg_ids:
                status, msg_data = mail.fetch(
                    msg_id,
                    "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID TO SUBJECT DATE)])",
                )
                if status != "OK" or not msg_data or not msg_data[0]:
                    continue

                raw_header = msg_data[0][1]
                if not raw_header:
                    continue

                msg = email.message_from_bytes(raw_header)
                to_header = msg.get("To", "")
                to_addresses = [
                    addr.strip().lower()
                    for _, addr in getaddresses([to_header])
                    if addr and addr.strip()
                ]
                decoded_subject = _decode_header_value(msg.get("Subject", ""))
                if recipient not in to_addresses or decoded_subject.strip() != expected_subject:
                    continue

                date_value = msg.get("Date", "")
                if date_value:
                    try:
                        parsed_date = parsedate_to_datetime(date_value)
                        if parsed_date.tzinfo is None:
                            parsed_date = parsed_date.astimezone()
                        else:
                            parsed_date = parsed_date.astimezone(sent_started_at_aware.tzinfo)
                        if parsed_date < cutoff_dt:
                            continue
                    except Exception:
                        pass

                message_id_value = (msg.get("Message-ID", "") or "").strip()
                if message_id_value:
                    return message_id_value
        except (imaplib.IMAP4.error, OSError, socket.timeout, TimeoutError) as exc:
            print(f"⚠️  IMAP message-id lookup failed attempt={attempt + 1}: {exc}")
        except Exception as exc:
            print(f"⚠️  IMAP message-id lookup failed attempt={attempt + 1}: {exc}")
        finally:
            if mail is not None:
                try:
                    if getattr(mail, "state", None) == "SELECTED":
                        mail.close()
                except Exception:
                    pass
                try:
                    mail.logout()
                except Exception:
                    pass

        if attempt + 1 < IMAP_POLL_ATTEMPTS:
            time.sleep(IMAP_POLL_DELAY_SECONDS)

    return None


def send_email(
    to_email: str,
    subject: str,
    body: str,
    email_id: int = None,
    message_id: str = None,
) -> Tuple[bool, Optional[str]]:
    """
    Send email via Gmail SMTP.

    Args:
        to_email: Recipient email address
        subject: Email subject
        body: Email body (HTML or plain)
        email_id: Database email record ID
        message_id: Optional SMTP Message-ID for threading

    Returns:
        Tuple of (success: bool, generated_message_id: str or None)
    """
    
    if not EMAIL_SENDER_ADDRESS or not EMAIL_SENDER_PASSWORD:
        return False, None

    if not _is_valid_email(to_email):
        print(f"⚠️  skip_send_invalid_recipient email_id={email_id} recipient={to_email!r}")
        return False, None
    if not (subject or "").strip():
        print(f"⚠️  skip_send_missing_subject email_id={email_id}")
        return False, None
    if not (body or "").strip():
        print(f"⚠️  skip_send_missing_body email_id={email_id}")
        return False, None
    body = _strip_legacy_unsubscribe_footer(body)
    body = _strip_legacy_tracking_pixel(body)
    if not body.strip():
        print(f"⚠️  skip_send_empty_body_after_cleanup email_id={email_id}")
        return False, None

    # TEST_MODE: redirect all outbound mail to TEST_RECIPIENT_EMAIL, never to real prospects
    if TEST_MODE:
        if not TEST_RECIPIENT_EMAIL:
            print("⚠️  TEST_MODE=True maar TEST_RECIPIENT_EMAIL niet ingesteld — email overgeslagen")
            return False, None
        actual_recipient = TEST_RECIPIENT_EMAIL
        subject = f"[TEST → {to_email}] {subject}"
        print(f"🧪 TEST_MODE: redirect {to_email} → {TEST_RECIPIENT_EMAIL}")
    else:
        actual_recipient = to_email

    # Idempotency check: if email_id given and already sent, don't send again
    if email_id:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT sent_at, status, message_id FROM emails WHERE id = ?", (email_id,))
        row = cursor.fetchone()
        conn.close()
        if row and _email_is_already_sent(row[1], row[0]):  # already sent
            print(
                f"⚠️  send_finalize_skipped_already_sent email_id={email_id} "
                f"status={row[1]!r} sent_at={row[0]!r}"
            )
            print(f"ℹ️  send_finalize_idempotent_noop email_id={email_id}")
            return True, row[2]

    # Generate a temporary Message-ID if not provided; replace it after send with
    # the canonical Gmail Message-ID from the Sent folder when available.
    msg_id = message_id or f"<{uuid.uuid4()}@salesagent.local>"
    try:
        # Outer wrapper: multipart/related to support inline images via cid:
        msg = MIMEMultipart("related")
        msg["From"] = EMAIL_SENDER_ADDRESS
        msg["To"] = actual_recipient
        msg["Subject"] = subject
        msg["Message-ID"] = msg_id

        parent_message_id = _get_reply_parent_message_id(email_id) if email_id else None
        if parent_message_id:
            msg["In-Reply-To"] = parent_message_id
            msg["References"] = parent_message_id

        # Inner alternative part (text/html body)
        alt = MIMEMultipart("alternative")
        msg.attach(alt)

        # Build HTML body: convert newlines and add signature.
        html_body = body.replace("\n", "<br>")
        html_body = html_body + EMAIL_SIGNATURE_HTML

        # Safety guard: ensure no tracking pixel ever reaches the wire.
        assert "pixel" not in html_body.lower(), (
            f"[SECURITY] Tracking pixel detected in outbound email body email_id={email_id}"
        )

        # Plain text fallback (no signature, no tracking)
        text_part = MIMEText(body, "plain")
        alt.attach(text_part)

        html_part = MIMEText(html_body, "html")
        alt.attach(html_part)

        # Attach inline images (load fresh per send; graceful skip if missing)
        profile_img = _load_image("profile.png")
        logo_img = _load_image("logo.jpg")

        if profile_img:
            img = MIMEImage(profile_img, "png")
            img.add_header("Content-ID", "<profile>")
            img.add_header("Content-Disposition", "inline", filename="profile.png")
            msg.attach(img)
        if logo_img:
            img = MIMEImage(logo_img, "jpeg")
            img.add_header("Content-ID", "<logo>")
            img.add_header("Content-Disposition", "inline", filename="logo.jpg")
            msg.attach(img)
        
        # Final send limit check (immediately before SMTP send).
        sent_today = _emails_sent_today_count()
        daily_limit = get_daily_send_limit()
        print(f"📊 emails_sent_today={sent_today} daily_limit={daily_limit}")
        if sent_today >= daily_limit:
            print(
                f"⚠️  daily_send_limit_reached email_id={email_id} "
                f"emails_sent_today={sent_today} daily_limit={daily_limit}"
            )
            return False, None

        sent_started_at = datetime.now()

        # Connect to Gmail SMTP
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=context) as server:
            server.login(EMAIL_SENDER_ADDRESS, EMAIL_SENDER_PASSWORD)
            server.sendmail(EMAIL_SENDER_ADDRESS, actual_recipient, msg.as_string())

        real_message_id = _fetch_actual_sent_message_id(
            actual_recipient=actual_recipient,
            subject=subject,
            sent_started_at=sent_started_at,
        )
        if real_message_id:
            msg_id = real_message_id
        else:
            print(
                f"❌ INVALID MESSAGE ID — NOT REPLACED email_id={email_id} "
                f"msg_id={msg_id!r} — IMAP lookup failed, local ID will NOT be persisted"
            )
            msg_id = None
        
        # Update database
        if email_id:
            with db_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT lead_id, company_id, signal_id, review_status, status, sent_at, message_id
                    FROM emails
                    WHERE id = ?
                    """,
                    (email_id,),
                )
                row = cursor.fetchone()
                if row:
                    lead_id, company_id, signal_id, review_status, email_status, sent_at, existing_message_id = row
                    if _email_is_already_sent(email_status, sent_at):
                        print(
                            f"⚠️  send_finalize_skipped_already_sent email_id={email_id} "
                            f"status={email_status!r} sent_at={sent_at!r}"
                        )
                        print(f"ℹ️  send_finalize_idempotent_noop email_id={email_id}")
                        return True, existing_message_id or msg_id

                    now = datetime.now().isoformat()
                    # The email row is the idempotency gate for this finalization path.
                    # We keep a conditional UPDATE here so a concurrent retry can only
                    # claim the row once; lead and signal state changes still use the
                    # centralized transition helpers below.
                    cursor.execute(
                        """
                        UPDATE emails
                        SET status = 'sent',
                            sent_at = ?,
                            review_status = CASE
                                WHEN review_status = 'auto_approved' THEN 'auto_sent'
                                ELSE review_status
                            END,
                            message_id = ?,
                            updated_at = ?
                        WHERE id = ?
                          AND status != 'sent'
                          AND sent_at IS NULL
                        """,
                        (now, msg_id, now, email_id),
                    )
                    if cursor.rowcount == 0:
                        cursor.execute(
                            """
                            SELECT status, sent_at, message_id
                            FROM emails
                            WHERE id = ?
                            """,
                            (email_id,),
                        )
                        retry_row = cursor.fetchone()
                        if retry_row and _email_is_already_sent(retry_row[0], retry_row[1]):
                            print(
                                f"⚠️  send_finalize_skipped_already_sent email_id={email_id} "
                                f"status={retry_row[0]!r} sent_at={retry_row[1]!r}"
                            )
                            print(f"ℹ️  send_finalize_idempotent_noop email_id={email_id}")
                            return True, retry_row[2] or msg_id
                        return True, msg_id

                    cursor.execute("SELECT status FROM leads WHERE id = ?", (lead_id,))
                    lead_row = cursor.fetchone()
                    if not lead_row:
                        raise ValueError(f"lead {lead_id} not found during send finalization")
                    lead_status = lead_row[0]
                    if is_post_send_lead_status(lead_status):
                        print(
                            f"⚠️  send_finalize_lead_already_finalized email_id={email_id} "
                            f"lead_id={lead_id} lead_status={lead_status!r}"
                        )
                    else:
                        set_lead_status(cursor, lead_id, "emailed")

                    if signal_id is not None:
                        cursor.execute(
                            "SELECT status, used_in_email_id FROM signals WHERE id = ?",
                            (signal_id,),
                        )
                        signal_row = cursor.fetchone()
                        if not signal_row:
                            raise ValueError(f"signal {signal_id} not found during send finalization")
                        signal_status, used_in_email_id = signal_row
                        if _normalize_status(signal_status) == "used":
                            print(
                                f"⚠️  send_finalize_signal_already_used email_id={email_id} "
                                f"signal_id={signal_id} used_in_email_id={used_in_email_id}"
                            )
                        else:
                            use_signal(cursor, signal_id, email_id=email_id)
                    cursor.execute(
                        """
                        INSERT INTO events (email_id, lead_id, company_id, event_type, occurred_at)
                        VALUES (?, ?, ?, 'sent', ?)
                        """,
                        (email_id, lead_id, company_id, now),
                    )
        
        print(f"✅ Email sent to {actual_recipient}")
        
        # Rate limiting
        time.sleep(SEND_DELAY)
        
        return True, msg_id
    
    except smtplib.SMTPAuthenticationError as e:
        print(f"❌ SMTP Auth failed: {e}")
        return False, None
    
    except smtplib.SMTPException as e:
        # Try to parse error code
        error_str = str(e)
        code = 500  # Default to server error
        
        if "550" in error_str:
            code = 550  # Hard bounce (no such user)
        elif "451" in error_str:
            code = 451  # Soft bounce (try again later)
        elif "421" in error_str:
            code = 421  # Soft bounce (service unavailable)
        
        if email_id:
            handle_bounce(code, error_str, email_id)
        
        return False, None
    
    except Exception as e:
        print(f"❌ Email send error: {e}")
        return False, None


def handle_bounce(error_code: int, error_msg: str, email_id: int):
    """
    Handle SMTP bounce responses.

    Hard bounce (5xx):
      - Mark lead as unsubscribed immediately
      - Log to unsubscribe_log

    Soft bounce (4xx):
      - Increment retry counter
      - After 3 retries, mark as failed

    Args:
        error_code: SMTP error code
        error_msg: Error message
        email_id: Email that bounced
    """
    
    unsubscribe_handler = UnsubscribeHandler()

    with db_connection() as conn:
        cursor = conn.cursor()
        
        # Get email details
        cursor.execute("""
            SELECT lead_id, company_id, signal_id FROM emails WHERE id = ?
        """, (email_id,))
        
        result = cursor.fetchone()
        if not result:
            return
        
        lead_id, company_id, signal_id = result
        
        if error_code >= 500:
            # Hard bounce - permanent failure
            print(f"🚫 Hard bounce ({error_code}): Email {email_id}")

            # Centralized unsubscribe handling (status + queued cancel + GDPR log).
            token = unsubscribe_handler.generate_unsubscribe_token(lead_id)
            unsubscribe_handler.process_unsubscribe(token, method="hard_bounce")
            
            # Update email status
            cursor.execute("""
                UPDATE emails SET status = 'bounced' WHERE id = ?
            """, (email_id,))
            if signal_id is not None:
                release_signal(cursor, signal_id)
            
        else:
            # Soft bounce - temporary failure
            print(f"⚠️  Soft bounce ({error_code}): Email {email_id} (will retry)")
            
            # Increment retry counter
            cursor.execute("""
                SELECT COUNT(*) FROM events 
                WHERE email_id = ? AND event_type = 'soft_bounce'
            """, (email_id,))
            
            retry_count = cursor.fetchone()[0]
            
            if retry_count >= 2:
                # Too many retries
                cursor.execute("""
                    UPDATE emails SET status = 'failed' WHERE id = ?
                """, (email_id,))
                if signal_id is not None:
                    release_signal(cursor, signal_id)
            else:
                # Still retryable
                cursor.execute("""
                    UPDATE emails SET status = 'queued' WHERE id = ?
                """, (email_id,))
            
            # Log bounce event
            cursor.execute("""
                INSERT INTO events (email_id, lead_id, company_id, event_type, occurred_at, meta)
                VALUES (?, ?, ?, 'soft_bounce', ?, ?)
            """, (email_id, lead_id, company_id, datetime.now().isoformat(), error_msg))
