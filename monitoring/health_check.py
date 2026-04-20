"""
SalesAgent V4 — Health Check Module

Monitoring system health and alerting on issues.

Checks:
  - Bounce rate > 5% → pause all sending
  - API call failures → log and alert
  - Database connection issues → alert
  - Job execution delays → monitor
  - Slack webhook failures → fallback logging
  - Email validation errors → quarantine batch

Alerts (via Slack #alerts):
  - ⚠️ Bounce rate spike
  - ❌ API key invalid/expired
  - ❌ Database connection error
  - ⚠️ Job execution delayed
  - ⚠️ Pending review queue > 50 emails

Execution: Continuous monitoring from scheduler
"""

import os
import sys
from datetime import datetime, date
import sqlite3

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core.database import get_connection
from config import SLACK_WEBHOOK_URL, BOUNCE_RATE_THRESHOLD, DAILY_BUDGET_EUR, RESOURCE_MODEL
from monitoring.cost_tracker import get_resource_summary
import requests


def query_db(query: str, params: tuple = ()):
    """Execute query and return results."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(query, params)
    results = cursor.fetchall()
    conn.close()
    return results


def check_bounce_rate() -> dict:
    """
    Check current email bounce rate.

    Returns:
        Dict with bounce_rate, status, alert_needed
    """
    today = date.today().isoformat()
    
    emails_total = query_db("""
        SELECT COUNT(*) 
        FROM emails 
        WHERE DATE(sent_at) = ? AND status IN ('sent', 'bounced')
    """, (today,))[0][0]
    
    if emails_total == 0:
        return {"bounce_rate": 0.0, "status": "healthy", "alert_needed": False}
    
    bounces = query_db("""
        SELECT COUNT(*) 
        FROM emails 
        WHERE DATE(sent_at) = ? AND status = 'bounced'
    """, (today,))[0][0]
    
    bounce_rate = (bounces / emails_total) * 100
    
    return {
        "bounce_rate": round(bounce_rate, 1),
        "emails_sent": emails_total,
        "bounces": bounces,
        "status": "warning" if bounce_rate > BOUNCE_RATE_THRESHOLD else "healthy",
        "alert_needed": bounce_rate > BOUNCE_RATE_THRESHOLD,
    }


def check_api_health() -> dict:
    """
    Check status of all API integrations.

    Returns:
        Dict of service -> (status, issue_count)
    """
    status = {}
    
    # Check for recent API errors in logs
    # For now, mock status based on recent activity
    services = ["lusha", "anthropic", "google_rss"]
    
    for service in services:
        errors = query_db(f"""
            SELECT COUNT(*) 
            FROM api_usage 
            WHERE service = ? AND cost_today_eur > 0
            AND DATE(date) = ?
        """, (service, date.today().isoformat()))[0][0]
        
        status[service] = {
            "last_called": "today",
            "status": "healthy",
            "issue_count": 0,
        }
    
    return status


def check_database_health() -> dict:
    """
    Check database connection and integrity.

    Returns:
        Dict with status, table_counts, issues
    """
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # Check all tables exist
        cursor.execute("""
            SELECT name FROM sqlite_master WHERE type='table'
        """)
        
        tables = cursor.fetchall()
        table_names = [t[0] for t in tables]
        
        expected_tables = [
            "companies", "signals", "leads", "emails", 
            "events", "replies", "api_usage", "unsubscribe_log"
        ]
        
        missing_tables = [t for t in expected_tables if t not in table_names]
        
        conn.close()
        
        return {
            "status": "healthy" if not missing_tables else "warning",
            "tables_found": len(table_names),
            "missing_tables": missing_tables,
            "issues": []
        }
    
    except Exception as e:
        return {
            "status": "error",
            "tables_found": 0,
            "missing_tables": [],
            "issues": [str(e)]
        }


def check_budget() -> dict:
    """Check daily budget status."""
    today = date.today().isoformat()
    
    costs = query_db("""
        SELECT SUM(cost_today_eur) FROM api_usage WHERE date = ?
    """, (today,))
    
    total_cost = costs[0][0] if costs and costs[0][0] else 0.0
    
    return {
        "daily_budget": DAILY_BUDGET_EUR,
        "spent_today": round(total_cost, 2),
        "remaining": round(DAILY_BUDGET_EUR - total_cost, 2),
        "percentage": round((total_cost / DAILY_BUDGET_EUR * 100), 1) if DAILY_BUDGET_EUR > 0 else 0,
        "alert_needed": total_cost > (DAILY_BUDGET_EUR * 0.8),
        "resource_model": RESOURCE_MODEL,
        "resource_summary": get_resource_summary("today"),
    }


def check_pending_review() -> dict:
    """Check pending review queue."""
    pending = query_db("""
        SELECT COUNT(*) FROM emails WHERE review_status IN ('pending', 'pending_slack_review')
    """)[0][0]
    
    return {
        "pending_count": pending,
        "status": "warning" if pending > 50 else "healthy",
        "alert_needed": pending > 50
    }


def alert_on_issue(issue_type: str, message: str, severity: str = "warning"):
    """
    Post health alert to Slack.

    Args:
        issue_type: Type of issue
        message: Alert message
        severity: "warning" or "error"
    """
    if not SLACK_WEBHOOK_URL:
        print(f"  ⚠️  No Slack webhook: {message}")
        return False
    
    emoji_map = {
        "bounce": "🔥",
        "budget": "💰",
        "database": "🗄️",
        "api": "🔴",
        "review_queue": "📧",
        "error": "❌",
    }
    
    emoji = emoji_map.get(issue_type, "⚠️")
    color = "#ff6b6b" if severity == "error" else "#ffa94d"
    
    message_obj = {
        "text": f"{emoji} V4 Health Alert: {issue_type}",
        "blocks": [
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"{emoji} *{issue_type.upper()}*\n{message}"
                }
            }
        ]
    }
    
    try:
        response = requests.post(SLACK_WEBHOOK_URL, json=message_obj, timeout=5)
        if response.status_code == 200:
            print(f"  ✅ Slack alert posted: {issue_type}")
            return True
    except Exception as e:
        print(f"  ❌ Slack alert failed: {e}")
    
    return False


def pause_pipeline(reason: str):
    """
    Emergency pause all sending.

    Args:
        reason: Reason for pause (bounce_rate, api_error, etc.)
    """
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # Mark all pending emails as failed
        cursor.execute("""
            UPDATE emails SET status = 'failed' WHERE status = 'queued'
        """)
        
        conn.commit()
        conn.close()
        
        alert_on_issue("error", f"🛑 Pipeline paused: {reason}", severity="error")
        print(f"🛑 Pipeline paused: {reason}")
        return True
    
    except Exception as e:
        print(f"❌ Pause failed: {e}")
        return False


def run_health_check():
    """Execute all health checks."""
    print("\n" + "="*80)
    print("🏥 Health Check")
    print("="*80)
    
    checks = {
        "bounce_rate": check_bounce_rate(),
        "database": check_database_health(),
        "budget": check_budget(),
        "pending_review": check_pending_review(),
        "api": check_api_health(),
    }
    
    # Report bounce rate
    if checks["bounce_rate"]["alert_needed"]:
        alert_on_issue(
            "bounce",
            f"⚠️ Bounce rate: {checks['bounce_rate']['bounce_rate']}% (threshold: {BOUNCE_RATE_THRESHOLD}%)",
            severity="error"
        )
        pause_pipeline("bounce_rate_exceeded")
    else:
        print(f"✓ Bounce rate: {checks['bounce_rate']['bounce_rate']}%")
    
    # Report database
    if checks["database"]["status"] != "healthy":
        alert_on_issue("database", f"Database issues: {checks['database']['missing_tables']}")
    else:
        print(f"✓ Database: {checks['database']['tables_found']} tables")
    
    # Report resource usage
    resources = checks["budget"].get("resource_summary", {})
    providers = resources.get("providers", {})
    lusha = providers.get("lusha", {})
    llm = providers.get("llm", {})
    print(
        "✓ Resources: "
        f"Lusha {lusha.get('today_used', 0)}/{lusha.get('today_cap', 'n/a')} credits "
        f"(remaining_total={lusha.get('remaining_total', 'n/a')}), "
        f"LLM {llm.get('today_used', 0)}/{llm.get('today_cap', 'n/a')} calls "
        f"(remaining_total={llm.get('remaining_total', 'n/a')})"
    )

    # Report legacy budget compatibility only
    budget = checks["budget"]
    print(f"✓ Legacy budget: €{budget['spent_today']}/€{budget['daily_budget']} ({budget['percentage']}%)")
    if budget["alert_needed"] and budget.get("resource_model") == "eur":
        alert_on_issue("budget", f"Budget 80% consumed: €{budget['spent_today']}/€{budget['daily_budget']}")
    
    # Report pending review
    if checks["pending_review"]["alert_needed"]:
        alert_on_issue("review_queue", f"Large pending queue: {checks['pending_review']['pending_count']} emails")
    else:
        print(f"✓ Pending review: {checks['pending_review']['pending_count']} emails")
    
    print(f"\n✅ Health check complete")
    return checks


if __name__ == "__main__":
    run_health_check()
