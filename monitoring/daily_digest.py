"""
SalesAgent V4 — Daily Digest Module

Posts daily summary to Slack #digest channel.

Metrics reported:
  - Signals found (Tier 1/2/3 breakdown)
  - Companies qualified
  - Contacts found via Lusha
  - Emails sent (geo breakdown)
  - Auto-sent vs manual review split
  - Opens, clicks, replies count
  - Cost breakdown (Lusha, Claude, other)
  - Pipeline health (dormant, bounce rate, errors)

Format: Slack message with emoji, bold text, tables

Execution: Daily at 23:55
"""

import os
import sys
from datetime import datetime, date
import sqlite3

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core.database import get_connection
from config import SLACK_WEBHOOK_URL
import requests


def query_db(query: str, params: tuple = ()):
    """Execute query and return results."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(query, params)
    results = cursor.fetchall()
    conn.close()
    return results


def get_daily_metrics():
    """Compile all daily metrics from database."""
    today = date.today().isoformat()
    
    # Signals breakdown
    signals = query_db("""
        SELECT signal_type, COUNT(*) as count
        FROM signals
        WHERE DATE(detected_at) = ?
        GROUP BY signal_type
    """, (today,))
    
    # Companies qualified
    companies_qualified = query_db("""
        SELECT COUNT(*) 
        FROM companies 
        WHERE status = 'qualified' 
        AND DATE(updated_at) = ?
    """, (today,))[0][0]
    
    # Contacts found (Lusha)
    contacts_found = query_db("""
        SELECT COUNT(*) 
        FROM leads 
        WHERE DATE(found_via_lusha_at) = ?
    """, (today,))[0][0]
    
    # Emails sent with geo
    emails_sent = query_db("""
        SELECT c.country, COUNT(*) as count
        FROM emails e
        JOIN leads l ON l.id = e.lead_id
        JOIN companies c ON c.id = l.company_id
        WHERE DATE(e.sent_at) = ? AND e.status = 'sent'
        GROUP BY c.country
    """, (today,))
    
    total_emails_sent = sum([e[1] for e in emails_sent])
    
    # Mode split
    auto_sent = query_db("""
        SELECT COUNT(*) 
        FROM emails 
        WHERE DATE(sent_at) = ? AND review_status IN ('auto_sent', 'auto_approved')
    """, (today,))[0][0]
    
    manual_sent = total_emails_sent - auto_sent
    
    # Events (opens, clicks, replies)
    opens = query_db("""
        SELECT COUNT(*) 
        FROM events 
        WHERE DATE(occurred_at) = ? AND event_type = 'open'
    """, (today,))[0][0]
    
    clicks = query_db("""
        SELECT COUNT(*) 
        FROM events 
        WHERE DATE(occurred_at) = ? AND event_type = 'click'
    """, (today,))[0][0]
    
    replies = query_db("""
        SELECT COUNT(*) 
        FROM replies 
        WHERE DATE(received_at) = ?
    """, (today,))[0][0]
    
    # Costs
    costs = query_db("""
        SELECT service, SUM(calls_today) as calls, SUM(cost_today_eur) as cost
        FROM api_usage
        WHERE date = ?
        GROUP BY service
    """, (today,))
    
    total_cost = sum([c[2] for c in costs])
    
    # Bounce rate
    emails_total = query_db("""
        SELECT COUNT(*) 
        FROM emails 
        WHERE DATE(sent_at) = ? AND status IN ('sent', 'bounced')
    """, (today,))[0][0]
    
    bounces = query_db("""
        SELECT COUNT(*) 
        FROM emails 
        WHERE DATE(sent_at) = ? AND status = 'bounced'
    """, (today,))[0][0]
    
    bounce_rate = (bounces / emails_total * 100) if emails_total > 0 else 0
    
    # Recent interested replies
    interested_replies = query_db("""
        SELECT l.first_name, l.last_name, c.name, r.received_at
        FROM replies r
        JOIN leads l ON l.id = r.lead_id
        JOIN companies c ON c.id = r.company_id
        WHERE DATE(r.received_at) = ? AND r.classification = 'interested'
        ORDER BY r.received_at DESC
    """, (today,))
    
    # Dormant count
    dormant = query_db("""
        SELECT COUNT(*) 
        FROM leads 
        WHERE status = 'dormant'
    """)[0][0]
    
    return {
        "date": today,
        "signals": {
            "total": sum([s[1] for s in signals]),
            "by_type": {s[0]: s[1] for s in signals},
        },
        "companies_qualified": companies_qualified,
        "contacts_found": contacts_found,
        "emails": {
            "total_sent": total_emails_sent,
            "auto_sent": auto_sent,
            "manual_sent": manual_sent,
            "by_country": {e[0]: e[1] for e in emails_sent},
        },
        "engagement": {
            "opens": opens,
            "clicks": clicks,
            "replies": replies,
            "interested": len(interested_replies),
        },
        "costs": {
            "total": round(total_cost, 2),
            "by_service": {c[0]: round(c[2], 2) for c in costs},
        },
        "health": {
            "bounce_rate": round(bounce_rate, 1),
            "dormant_leads": dormant,
        },
        "recent_interested": interested_replies,
    }


def post_daily_digest():
    """
    Compile and post daily digest to Slack.
    """
    if not SLACK_WEBHOOK_URL:
        print("❌ SLACK_WEBHOOK_URL not configured")
        return False
    
    metrics = get_daily_metrics()
    
    # Build Slack message
    sections = []
    
    # Header
    sections.append({
        "type": "section",
        "text": {
            "type": "mrkdwn",
            "text": f"📊 *SalesAgent V4 Daily Digest*\n_{metrics['date']}_"
        }
    })
    
    # Signals & Companies
    signal_text = f"*Signals:* {metrics['signals']['total']}"
    for sig_type, count in metrics['signals']['by_type'].items():
        signal_text += f"\n  • {sig_type}: {count}"
    
    sections.append({
        "type": "section",
        "fields": [
            {
                "type": "mrkdwn",
                "text": signal_text
            },
            {
                "type": "mrkdwn",
                "text": f"*Bedrijven:* {metrics['companies_qualified']}\n*Contacten:* {metrics['contacts_found']}"
            }
        ]
    })
    
    # Emails sent
    email_text = f"*Emails Sent:* {metrics['emails']['total_sent']}\n"
    email_text += f"  • Auto-sent: {metrics['emails']['auto_sent']}\n"
    email_text += f"  • Manual review: {metrics['emails']['manual_sent']}"
    
    for country, count in metrics['emails']['by_country'].items():
        email_text += f"\n  • {country}: {count}"
    
    sections.append({
        "type": "section",
        "fields": [
            {
                "type": "mrkdwn",
                "text": email_text
            },
            {
                "type": "mrkdwn",
                "text": f"*Opens:* {metrics['engagement']['opens']}\n*Clicks:* {metrics['engagement']['clicks']}\n*Replies:* {metrics['engagement']['replies']}\n*Interested:* 🎯 {metrics['engagement']['interested']}"
            }
        ]
    })
    
    # Costs
    cost_text = f"*Today's Cost:* €{metrics['costs']['total']}\n"
    for service, cost in metrics['costs']['by_service'].items():
        cost_text += f"  • {service}: €{cost}\n"
    
    sections.append({
        "type": "section",
        "text": {
            "type": "mrkdwn",
            "text": cost_text
        }
    })
    
    # Health
    health_emoji = "✓" if metrics['health']['bounce_rate'] < 5 else "⚠️"
    health_text = f"{health_emoji} *Bounce Rate:* {metrics['health']['bounce_rate']}%\n"
    health_text += f"  Dormant leads: {metrics['health']['dormant_leads']}"
    
    sections.append({
        "type": "section",
        "text": {
            "type": "mrkdwn",
            "text": health_text
        }
    })
    
    # Recent interested replies
    if metrics['recent_interested']:
        interested_text = "🎯 *Interested Replies:*\n"
        for reply in metrics['recent_interested'][:3]:
            interested_text += f"  • {reply[0]} {reply[1]} @ {reply[2]}\n"

        sections.append({
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": interested_text
            }
        })

    # Pending review
    pending_review = query_db("""
        SELECT COUNT(*) FROM emails
        WHERE review_status IN ('pending', 'pending_slack_review')
    """)[0][0]

    if pending_review > 0:
        sections.append({
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"📬 *{pending_review} email{'s' if pending_review != 1 else ''} klaar voor review* → <http://localhost:8080|Open dashboard>"
            }
        })

    # Dashboard link
    sections.append({"type": "divider"})
    sections.append({
        "type": "section",
        "text": {
            "type": "mrkdwn",
            "text": "<http://localhost:8080|Open dashboard>"
        }
    })

    message = {
        "text": "SalesAgent V4 Daily Report",
        "blocks": sections
    }
    
    try:
        response = requests.post(SLACK_WEBHOOK_URL, json=message, timeout=10)
        if response.status_code == 200:
            print(f"✅ Daily digest posted to Slack")
            return True
        else:
            print(f"❌ Slack post failed: {response.status_code}")
            return False
    
    except Exception as e:
        print(f"❌ Slack post error: {e}")
        return False


def compile_digest_metrics() -> dict:
    """
    Compile all daily metrics from database.

    Returns:
        Dict with all digest metrics
    """
    return get_daily_metrics()


if __name__ == "__main__":
    print("=" * 80)
    print("📊 Daily Digest Module")
    print("=" * 80)
    success = post_daily_digest()
    exit(0 if success else 1)
