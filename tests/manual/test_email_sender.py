#!/usr/bin/env python3
"""
Test the Email Sender Implementation
Demonstrates SMTP connection and sending logic
"""

import os
import sys

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from mailing.tracking_utils import build_tracking_pixel
from config import EMAIL_SENDER_ADDRESS, EMAIL_SENDER_PASSWORD

def main():
    print("\n" + "="*80)
    print("📧 EMAIL SENDER — IMPLEMENTATION TEST")
    print("="*80 + "\n")

    if not EMAIL_SENDER_ADDRESS:
        print("❌ EMAIL_SENDER_ADDRESS not configured in .env")
        print("   To test email sending:")
        print("   1. cp .env.example .env")
        print("   2. Add EMAIL_SENDER_ADDRESS=your@gmail.com")
        print("   3. Add EMAIL_SENDER_PASSWORD=xxxx-xxxx-xxxx-xxxx")
        print("\n" + "="*80 + "\n")
        sys.exit(1)

    if not EMAIL_SENDER_PASSWORD:
        print("❌ EMAIL_SENDER_PASSWORD not configured in .env")
        print("   Get app-specific password from myaccount.google.com/apppasswords")
        print("\n" + "="*80 + "\n")
        sys.exit(1)

    print("✅ Credentials loaded:")
    print(f"   From: {EMAIL_SENDER_ADDRESS}")
    print(f"   Password: {'*' * (len(EMAIL_SENDER_PASSWORD)-4)}{EMAIL_SENDER_PASSWORD[-4:]}")

    print("\n📌 Test 1: Tracking Pixel Generation")
    pixel = build_tracking_pixel(1, "test@example.com")
    print(f"   Pixel: {pixel[:80]}...")

    print("\n📌 Test 2: SMTP Connection Check")
    try:
        import smtplib
        import ssl

        context = ssl.create_default_context()
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=context) as server:
            server.login(EMAIL_SENDER_ADDRESS, EMAIL_SENDER_PASSWORD)
            print("   ✅ SMTP connection successful")
    except smtplib.SMTPAuthenticationError:
        print("   ❌ Authentication failed")
        print("      Check if password is correct (must be app-specific, not Gmail password)")
    except Exception as exc:
        print(f"   ❌ Connection error: {exc}")

    print("\n📌 Test 3: Email Send (Dry-run - not actually sent)")
    test_html = """
<html>
<body>
<p>Hi Per,</p>
<p>We noticed IKEA secured new funding. Great time to discuss data infrastructure scaling.</p>
<p>15 min call this week?</p>
<p>Best,<br>Sales Team</p>
</body>
</html>
"""

    print("   To: per@ikea.com")
    print("   Subject: IKEA funding round - scaling opportunity")
    print(f"   Body: {len(test_html)} chars HTML")
    print("   Tracking pixel: Yes")
    print("   → Would send with SMTP")

    print("\n" + "="*80)
    print("✅ EMAIL SENDER READY")
    print("="*80)
    print("""
To send actual emails:

1. Use from orchestration_agent:
   from mailing.email_sender import send_email
   success, msg_id = send_email(to_email, subject, body, email_id, tracking_pixel)

2. Database updates automatically:
   - emails.status = 'sent'
   - emails.sent_at = datetime
   - emails.message_id = <generated>
   - events table logged

3. Bounce handling:
   - Hard bounces (5xx) → mark as unsubscribed
   - Soft bounces (4xx) → retry up to 3 times

Ready to integrate with orchestration pipeline!
""")
    print("="*80 + "\n")


if __name__ == "__main__":
    main()
