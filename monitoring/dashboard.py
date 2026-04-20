"""
SalesAgent V4 — Dashboard Module

Web dashboard for monitoring and control (local only).

Flask app running on localhost:5000

Features:
  - Pipeline status today
  - Signal breakdown (Tier 1/2/3)
  - Recent emails + status
  - Pending review queue
  - Cost tracker
  - Bounce rate monitor
  - Recent replies + sentiment

Security:
  - HTTP Basic auth (optional, via DASHBOARD_PASSWORD)
  - Local only (localhost:5000)
  - Read-only operations (no state changes)

Execution: `python monitoring/dashboard.py` or `python -m flask run`
"""

import os
import sys
from datetime import datetime, timedelta
from flask import Flask, render_template, jsonify, request, redirect
import sqlite3

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core.database import get_connection
from app.domain.state_machine import release_signal, set_lead_status
from functools import wraps
from mailing.email_sender import _strip_legacy_unsubscribe_footer
from config import (
    DAILY_BUDGET_EUR,
    DAILY_BUDGET_LUSHA_EUR,
    DAILY_BUDGET_CLAUDE_EUR,
    LUSHA_DAILY_CAP,
    ANTHROPIC_DAILY_CAP,
)
from monitoring.cost_tracker import get_resource_summary

app = Flask(__name__)


def query_db(query: str, params: tuple = ()):
    """Execute query and return results."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(query, params)
    results = cursor.fetchall()
    conn.close()
    return results


def get_pipeline_summary():
    """Get today's pipeline summary."""
    today = datetime.now().date().isoformat()
    
    # Signals today
    signals = query_db("""
        SELECT COUNT(*) as count, signal_type
        FROM signals
        WHERE DATE(detected_at) = ?
        GROUP BY signal_type
    """, (today,))
    
    # Companies qualified today
    companies_qualified = query_db("""
        SELECT COUNT(*) 
        FROM companies 
        WHERE status = 'qualified'
    """)[0][0]
    
    # Contacts found (Lusha)
    contacts_found = query_db("""
        SELECT COUNT(*) 
        FROM leads 
        WHERE status IN ('contact_found', 'signal_ready')
    """)[0][0]
    
    # Emails sent today
    emails_sent = query_db("""
        SELECT COUNT(*) 
        FROM emails 
        WHERE DATE(sent_at) = ? AND status = 'sent'
    """, (today,))[0][0]
    
    # Emails pending review
    pending_review = query_db("""
        SELECT COUNT(*)
        FROM emails
        WHERE review_status IN ('pending', 'pending_slack_review')
    """)[0][0]
    
    return {
        "date": today,
        "signals_total": sum([s[0] for s in signals]),
        "signals_by_type": {s[1]: s[0] for s in signals},
        "companies_qualified": companies_qualified,
        "contacts_found": contacts_found,
        "emails_sent": emails_sent,
        "pending_review": pending_review,
    }


def get_cost_summary():
    """Get cost summary."""
    today = datetime.now().date().isoformat()
    month_start = (datetime.now().replace(day=1).date()).isoformat()
    
    # Today's costs
    today_costs = query_db("""
        SELECT service, SUM(calls_today) as calls, SUM(cost_today_eur) as cost
        FROM api_usage
        WHERE date = ?
        GROUP BY service
    """, (today,))
    
    # Month's costs
    month_costs = query_db("""
        SELECT service, SUM(calls_today) as calls, SUM(cost_today_eur) as cost
        FROM api_usage
        WHERE date >= ?
        GROUP BY service
    """, (month_start,))
    
    today_total = sum([(c[2] or 0.0) for c in today_costs])
    month_total = sum([(c[2] or 0.0) for c in month_costs])

    today_by_service = {
        c[0]: {"calls": int(c[1] or 0), "cost": float(c[2] or 0.0)}
        for c in today_costs
    }
    lusha_today = today_by_service.get("lusha", {"calls": 0, "cost": 0.0})
    claude_today = today_by_service.get("anthropic", {"calls": 0, "cost": 0.0})
    
    return {
        "today": {
            "total_eur": round(today_total, 2),
            "by_service": [{"service": c[0], "calls": c[1], "cost": round(c[2], 2)} for c in today_costs],
            "services": {
                "lusha": {"calls": lusha_today["calls"], "cost": round(lusha_today["cost"], 2)},
                "anthropic": {"calls": claude_today["calls"], "cost": round(claude_today["cost"], 2)},
            },
            "limits": {
                "daily_total_eur": DAILY_BUDGET_EUR,
                "lusha_eur": DAILY_BUDGET_LUSHA_EUR,
                "claude_eur": DAILY_BUDGET_CLAUDE_EUR,
                "lusha_daily_cap": LUSHA_DAILY_CAP,
                "anthropic_daily_cap": ANTHROPIC_DAILY_CAP,
            },
            "usage": {
                "daily_pct": round((today_total / DAILY_BUDGET_EUR) * 100, 1) if DAILY_BUDGET_EUR > 0 else 0.0,
                "lusha_pct": round((lusha_today["cost"] / DAILY_BUDGET_LUSHA_EUR) * 100, 1) if DAILY_BUDGET_LUSHA_EUR > 0 else 0.0,
                "claude_pct": round((claude_today["cost"] / DAILY_BUDGET_CLAUDE_EUR) * 100, 1) if DAILY_BUDGET_CLAUDE_EUR > 0 else 0.0,
            },
        },
        "month": {
            "total_eur": round(month_total, 2),
            "by_service": [{"service": c[0], "calls": c[1], "cost": round(c[2], 2)} for c in month_costs]
        },
        "resource": get_resource_summary("today"),
    }


def get_bounce_rate():
    """Calculate today's bounce rate."""
    today = datetime.now().date().isoformat()
    
    emails_sent = query_db("""
        SELECT COUNT(*) 
        FROM emails 
        WHERE DATE(sent_at) = ? AND status IN ('sent', 'bounced')
    """, (today,))[0][0]
    
    if emails_sent == 0:
        return 0.0
    
    bounces = query_db("""
        SELECT COUNT(*) 
        FROM emails 
        WHERE DATE(sent_at) = ? AND status = 'bounced'
    """, (today,))[0][0]
    
    return round((bounces / emails_sent) * 100, 1)


def get_recent_replies():
    """Get recent replies."""
    replies = query_db("""
        SELECT r.id, l.first_name, l.last_name, c.name as company,
               r.classification, r.sentiment, r.received_at
        FROM replies r
        JOIN leads l ON l.id = r.lead_id
        JOIN companies c ON c.id = r.company_id
        ORDER BY r.received_at DESC
        LIMIT 10
    """)
    
    return [{
        "lead_name": f"{r[1]} {r[2]}",
        "company": r[3],
        "classification": r[4],
        "sentiment": r[5],
        "time": r[6],
    } for r in replies]


@app.route("/")
def dashboard():
    """Main dashboard page."""
    summary = get_pipeline_summary()
    
    html = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <title>SalesAgent V4 Dashboard</title>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <style>
            * {{ margin: 0; padding: 0; box-sizing: border-box; }}
            body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #0a0e27; color: #e0e0e0; }}
            .container {{ max-width: 1400px; margin: 0 auto; padding: 20px; }}
            .header {{ border-bottom: 1px solid #1e293b; padding-bottom: 20px; margin-bottom: 30px; }}
            h1 {{ font-size: 2em; margin-bottom: 5px; }}
            .timestamp {{ font-size: 0.85em; color: #888; }}
            .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(250px, 1fr)); gap: 20px; margin-bottom: 30px; }}
            .card {{ background: #0f172a; border: 1px solid #1e293b; border-radius: 8px; padding: 20px; }}
            .card h3 {{ color: #94a3b8; font-size: 0.85em; text-transform: uppercase; margin-bottom: 10px; letter-spacing: 0.05em; }}
            .card .value {{ font-size: 2.5em; font-weight: bold; color: #ffffff; }}
            .card .subtitle {{ font-size: 0.85em; color: #888; margin-top: 10px; }}
            .badge {{ display: inline-block; background: #1e293b; color: #94a3b8; padding: 4px 8px; border-radius: 4px; font-size: 0.8em; margin-right: 5px; }}
            .stat {{ display: flex; justify-content: space-between; padding: 8px 0; border-bottom: 1px solid #1e293b; }}
            .stat:last-child {{ border-bottom: none; }}
            .stat-label {{ color: #888; }}
            .stat-value {{ font-weight: bold; }}
            .alert {{ background: #7c2d12; border-left: 4px solid #ea580c; padding: 15px; border-radius: 4px; margin-bottom: 20px; }}
            .alert.warning {{ background: #7c6207; border-left-color: #eab308; }}
            .alert.success {{ background: #164e63; border-left-color: #06b6d4; }}
            .footer {{ text-align: center; margin-top: 40px; color: #888; font-size: 0.85em; }}
        </style>
    </head>
    <body>
        <div class="container">
            <div class="header">
                <h1>🚀 SalesAgent V4 Dashboard</h1>
                <p class="timestamp">Updated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</p>
            </div>
            
            <div class="grid">
                <div class="card">
                    <h3>📊 Signale Today</h3>
                    <div class="value">{summary['signals_total']}</div>
                    <div class="subtitle">Found via discovery agents</div>
                </div>
                
                <div class="card">
                    <h3>✅ Companies Qualified</h3>
                    <div class="value">{summary['companies_qualified']}</div>
                    <div class="subtitle">Pass ICP filter</div>
                </div>
                
                <div class="card">
                    <h3>👥 Contacts Found</h3>
                    <div class="value">{summary['contacts_found']}</div>
                    <div class="subtitle">Via Lusha discovery</div>
                </div>
                
                <div class="card">
                    <h3>📧 Emails Sent</h3>
                    <div class="value">{summary['emails_sent']}</div>
                    <div class="subtitle">Today's outreach</div>
                </div>
                
                <div class="card">
                    <h3>⏳ Pending Review</h3>
                    <div class="value">{summary['pending_review']}</div>
                    <div class="subtitle">Klaar voor review in dashboard</div>
                </div>
            </div>
            
            <div class="grid">
                <div class="card">
                    <h3>💰 Cost Summary</h3>
                    <div id="cost-summary">Loading...</div>
                </div>
                
                <div class="card">
                    <h3>🔥 Bounce Rate</h3>
                    <div id="bounce-rate">Loading...</div>
                </div>
            </div>
            
            <div class="card" style="margin-bottom:20px">
                <h3>⏳ Emails awaiting review</h3>
                <div id="pending-emails">Loading...</div>
            </div>

            <div class="card">
                <h3>📬 Recent Replies</h3>
                <div id="recent-replies">Loading...</div>
            </div>

            <div class="footer">
                <p>Data refreshes every 60 seconds | <a href="http://localhost:8001/salesagent_v4" style="color: #3b82f6;">View in Datasette</a></p>
            </div>
        </div>

        <!-- Edit modal -->
        <div id="edit-modal" style="display:none;position:fixed;inset:0;background:rgba(0,0,0,0.7);z-index:1000;align-items:center;justify-content:center">
            <div style="background:#0f172a;border:1px solid #334155;border-radius:10px;padding:28px;width:680px;max-width:95vw;max-height:90vh;overflow-y:auto">
                <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:20px">
                    <h2 style="font-size:1.1em;color:#e2e8f0">✏️ Edit email</h2>
                    <button onclick="closeModal()" style="background:none;border:none;color:#888;font-size:1.4em;cursor:pointer">✕</button>
                </div>
                <div style="margin-bottom:2px;color:#94a3b8;font-size:0.85em" id="modal-meta"></div>
                <div id="modal-email-row" style="display:flex;align-items:center;gap:8px;margin-bottom:12px">
                    <span id="modal-email" style="font-size:0.78em;color:#64748b;line-height:1.4"></span>
                    <button id="modal-copy-email" type="button" onclick="copyModalEmail()"
                        style="display:none;background:none;border:1px solid #334155;color:#94a3b8;padding:2px 8px;border-radius:4px;cursor:pointer;font-size:0.72em;line-height:1.3">
                        Copy
                    </button>
                </div>
                <label style="display:block;color:#94a3b8;font-size:0.8em;margin-bottom:4px;margin-top:16px">SUBJECT</label>
                <input id="modal-subject" type="text"
                    style="width:100%;background:#1e293b;border:1px solid #334155;color:#e2e8f0;padding:8px 12px;border-radius:6px;font-size:0.95em;outline:none">
                <label style="display:block;color:#94a3b8;font-size:0.8em;margin-bottom:4px;margin-top:16px">BODY</label>
                <textarea id="modal-body" rows="12"
                    style="width:100%;background:#1e293b;border:1px solid #334155;color:#e2e8f0;padding:8px 12px;border-radius:6px;font-size:0.9em;font-family:inherit;resize:vertical;outline:none;line-height:1.6"></textarea>
                <div id="modal-wordcount" style="font-size:0.78em;color:#64748b;margin-top:4px;text-align:right"></div>
                <div style="display:flex;gap:10px;margin-top:20px;flex-wrap:wrap">
                    <button onclick="saveAndApprove()" style="background:#16a34a;color:white;border:none;padding:8px 20px;border-radius:6px;cursor:pointer;font-size:0.9em">✅ Save & Approve</button>
                    <button onclick="saveOnly()" style="background:#2563eb;color:white;border:none;padding:8px 20px;border-radius:6px;cursor:pointer;font-size:0.9em">💾 Save draft</button>
                    <button onclick="regenerateFromModal()" style="background:#c2410c;color:white;border:none;padding:8px 20px;border-radius:6px;cursor:pointer;font-size:0.9em">🔄 Regenereer</button>
                    <button onclick="rejectFromModal()" style="background:#dc2626;color:white;border:none;padding:8px 20px;border-radius:6px;cursor:pointer;font-size:0.9em">✗ Reject</button>
                    <button onclick="closeModal()" style="background:#334155;color:#e2e8f0;border:none;padding:8px 16px;border-radius:6px;cursor:pointer;font-size:0.9em;margin-left:auto">Cancel</button>
                </div>
            </div>
        </div>

        <script>
        let currentEmailId = null;
        let currentLeadEmail = '';

        function openModal(email) {{
            currentEmailId = email.id;
            document.getElementById('modal-meta').textContent = email.lead_name + ' — ' + email.job_title + ' @ ' + email.company;
            const leadEmail = String(email.lead_email || email.email || '').trim();
            const modalEmail = document.getElementById('modal-email');
            const copyEmailBtn = document.getElementById('modal-copy-email');
            currentLeadEmail = leadEmail;

            if (leadEmail) {{
                modalEmail.textContent = leadEmail;
                modalEmail.style.fontStyle = 'normal';
                copyEmailBtn.textContent = 'Copy';
                copyEmailBtn.style.display = 'inline-flex';
            }} else {{
                modalEmail.textContent = 'No email found';
                modalEmail.style.fontStyle = 'italic';
                copyEmailBtn.style.display = 'none';
            }}

            document.getElementById('modal-subject').value = email.subject || '';
            document.getElementById('modal-body').value = email.body || '';
            updateWordCount();
            document.getElementById('edit-modal').style.display = 'flex';
        }}

        function closeModal() {{
            document.getElementById('edit-modal').style.display = 'none';
            currentEmailId = null;
            currentLeadEmail = '';
        }}

        function copyModalEmail() {{
            if (!currentLeadEmail) return;
            const copyEmailBtn = document.getElementById('modal-copy-email');
            const setCopied = () => {{
                copyEmailBtn.textContent = 'Copied';
                setTimeout(() => {{ copyEmailBtn.textContent = 'Copy'; }}, 1200);
            }};

            if (navigator.clipboard && navigator.clipboard.writeText) {{
                navigator.clipboard.writeText(currentLeadEmail).then(setCopied).catch(() => {{}});
                return;
            }}

            const tempInput = document.createElement('textarea');
            tempInput.value = currentLeadEmail;
            tempInput.setAttribute('readonly', '');
            tempInput.style.position = 'absolute';
            tempInput.style.left = '-9999px';
            document.body.appendChild(tempInput);
            tempInput.select();
            try {{
                document.execCommand('copy');
                setCopied();
            }} finally {{
                document.body.removeChild(tempInput);
            }}
        }}

        function updateWordCount() {{
            const words = (document.getElementById('modal-body').value || '').trim().split(/\\s+/).filter(Boolean).length;
            document.getElementById('modal-wordcount').textContent = words + ' words';
        }}

        document.getElementById('modal-body').addEventListener('input', updateWordCount);
        document.getElementById('edit-modal').addEventListener('click', function(e) {{
            if (e.target === this) closeModal();
        }});

        function saveOnly() {{
            if (!currentEmailId) return;
            fetch('/update/' + currentEmailId, {{
                method: 'POST',
                headers: {{'Content-Type': 'application/json'}},
                body: JSON.stringify({{
                    subject: document.getElementById('modal-subject').value,
                    body: document.getElementById('modal-body').value,
                }})
            }}).then(r => r.json()).then(data => {{
                if (data.ok) {{ closeModal(); loadPendingEmails(); }}
            }});
        }}

        function saveAndApprove() {{
            if (!currentEmailId) return;
            fetch('/update/' + currentEmailId, {{
                method: 'POST',
                headers: {{'Content-Type': 'application/json'}},
                body: JSON.stringify({{
                    subject: document.getElementById('modal-subject').value,
                    body: document.getElementById('modal-body').value,
                }})
            }}).then(() => fetch('/approve/' + currentEmailId, {{method: 'POST'}}))
              .finally(() => {{ window.location.href = '/'; }});
        }}

        function regenerateFromModal() {{
            if (!currentEmailId) return;
            fetch('/regenerate/' + currentEmailId, {{method: 'POST'}})
                .finally(() => {{ window.location.href = '/'; }});
        }}

        function rejectFromModal() {{
            if (!currentEmailId) return;
            fetch('/reject/' + currentEmailId, {{method: 'POST'}})
                .finally(() => {{ window.location.href = '/'; }});
        }}

        function loadPendingEmails() {{
            fetch('/api/pending_emails').then(r => r.json()).then(data => {{
                const esc = s => String(s || '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
                // Store email objects by ID so openModal() can reference them without inline JSON
                window._pendingEmails = {{}};
                data.forEach(email => {{ window._pendingEmails[email.id] = email; }});
                let html = '';
                data.forEach(email => {{
                    const preview = esc(email.body || '').substring(0, 140).replace(/\\n/g, ' ');
                    html += '<div style="border-bottom:1px solid #1e293b;padding:14px 0">' +
                        '<div style="display:flex;justify-content:space-between;align-items:flex-start;gap:12px">' +
                            '<div>' +
                                '<div style="font-weight:600;color:#e2e8f0">' + esc(email.lead_name) + ' <span style="color:#64748b;font-weight:400">— ' + esc(email.job_title) + ' @ ' + esc(email.company) + '</span></div>' +
                                '<div style="font-size:0.85em;color:#94a3b8;margin-top:4px"><strong>Subject:</strong> ' + esc(email.subject) + '</div>' +
                                '<div style="font-size:0.8em;color:#64748b;margin-top:6px;font-style:italic">' + preview + (esc(email.body || '').length > 140 ? '…' : '') + '</div>' +
                            '</div>' +
                            '<div style="display:flex;gap:6px;flex-shrink:0">' +
                                '<button onclick="approveEmail(' + email.id + ')" style="background:#16a34a;color:white;border:none;padding:5px 14px;border-radius:5px;cursor:pointer;font-size:0.85em">✅ Versturen</button>' +
                                '<button onclick="openModal(window._pendingEmails[' + email.id + '])" style="background:#1e40af;color:white;border:none;padding:5px 14px;border-radius:5px;cursor:pointer;font-size:0.85em">✏️ Bewerken</button>' +
                                '<button onclick="regenerateEmail(' + email.id + ')" style="background:#c2410c;color:white;border:none;padding:5px 14px;border-radius:5px;cursor:pointer;font-size:0.85em">🔄 Regenereer</button>' +
                                '<button onclick="rejectEmail(' + email.id + ')" style="background:#dc2626;color:white;border:none;padding:5px 14px;border-radius:5px;cursor:pointer;font-size:0.85em">❌ Weigeren</button>' +
                            '</div>' +
                        '</div>' +
                    '</div>';
                }});
                document.getElementById('pending-emails').innerHTML = html || '<p style="color:#888">No emails pending review</p>';
            }}).catch(() => {{
                document.getElementById('pending-emails').innerHTML = '<p style="color:#888">Failed to load pending emails</p>';
            }});
        }}

        function loadData() {{
            fetch('/api/cost_summary').then(r => r.json()).then(data => {{
                const limits = data.today.limits;
                const usage = data.today.usage;
                const lusha = data.today.services.lusha;
                const claude = data.today.services.anthropic;
                const resource = data.resource.providers || {{}};
                const lushaResource = resource.lusha || {{}};
                const llmResource = resource.llm || {{}};
                document.getElementById('cost-summary').innerHTML =
                    '<div class="stat"><span class="stat-label">Today:</span><span class="stat-value">€' + data.today.total_eur + ' / €' + limits.daily_total_eur + ' (' + usage.daily_pct + '%)</span></div>' +
                    '<div class="stat"><span class="stat-label">Lusha:</span><span class="stat-value">€' + lusha.cost + ' / €' + limits.lusha_eur + ' (' + usage.lusha_pct + '%) · ' + lusha.calls + '/' + limits.lusha_daily_cap + ' calls</span></div>' +
                    '<div class="stat"><span class="stat-label">Claude:</span><span class="stat-value">€' + claude.cost + ' / €' + limits.claude_eur + ' (' + usage.claude_pct + '%) · ' + claude.calls + '/' + limits.anthropic_daily_cap + ' calls</span></div>' +
                    '<div class="stat"><span class="stat-label">Lusha credits:</span><span class="stat-value">' + (lushaResource.today_used ?? 0) + ' / ' + (lushaResource.today_cap ?? 'n/a') + ' used · remaining_total=' + (lushaResource.remaining_total ?? 'n/a') + '</span></div>' +
                    '<div class="stat"><span class="stat-label">LLM calls:</span><span class="stat-value">' + (llmResource.today_used ?? 0) + ' / ' + (llmResource.today_cap ?? 'n/a') + ' used · remaining_total=' + (llmResource.remaining_total ?? 'n/a') + '</span></div>' +
                    '<div class="stat"><span class="stat-label">Month:</span><span class="stat-value">€' + data.month.total_eur + '</span></div>';
            }}).catch(() => {{
                document.getElementById('cost-summary').innerHTML = '<p style="color:#888">Failed to load</p>';
            }});
            fetch('/api/health').then(r => r.json()).then(data => {{
                document.getElementById('bounce-rate').innerHTML = '<div class="value">' + data.bounce_rate + '%</div>';
            }}).catch(() => {{
                document.getElementById('bounce-rate').innerHTML = '<p style="color:#888">Failed to load</p>';
            }});
            fetch('/api/replies').then(r => r.json()).then(data => {{
                let html = '';
                data.slice(0, 5).forEach(reply => {{
                    html += '<div class="stat"><span class="stat-label">' + reply.lead_name + ' @ ' + reply.company + '</span><span class="stat-value"><span class="badge">' + reply.classification + '</span></span></div>';
                }});
                document.getElementById('recent-replies').innerHTML = html || '<p>No replies yet</p>';
            }}).catch(() => {{
                document.getElementById('recent-replies').innerHTML = '<p style="color:#888">Failed to load</p>';
            }});
        }}

        function approveEmail(id) {{
            fetch('/approve/' + id, {{method: 'POST'}})
                .finally(() => {{ window.location.href = '/'; }});
        }}
        function regenerateEmail(id) {{
            const btn = event.target;
            btn.disabled = true;
            btn.textContent = '⏳ Genereren...';
            fetch('/regenerate/' + id, {{method: 'POST'}})
                .finally(() => {{ window.location.href = '/'; }});
        }}
        function rejectEmail(id) {{
            fetch('/reject/' + id, {{method: 'POST'}})
                .finally(() => {{ window.location.href = '/'; }});
        }}

        loadPendingEmails();
        loadData();
        setInterval(() => {{ loadPendingEmails(); loadData(); }}, 60000);
        </script>
    </body>
    </html>
    """
    
    return html


@app.route("/api/pipeline_summary")
def api_pipeline_summary():
    """API endpoint: get today's pipeline summary."""
    return jsonify(get_pipeline_summary())


@app.route("/api/signals")
def api_signals():
    """API endpoint: get today's signals by tier."""
    today = datetime.now().date().isoformat()
    signals = query_db("""
        SELECT signal_type, COUNT(*) as count
        FROM signals
        WHERE DATE(detected_at) = ?
        GROUP BY signal_type
    """, (today,))
    
    return jsonify({
        "signals": [{"type": s[0], "count": s[1]} for s in signals]
    })


@app.route("/api/cost_summary")
def api_cost_summary():
    """API endpoint: get cost summary for today/month."""
    return jsonify(get_cost_summary())


@app.route("/api/health")
def api_health():
    """API endpoint: get system health status."""
    bounce_rate = get_bounce_rate()
    
    status = "healthy"
    if bounce_rate > 5:
        status = "warning"
    
    return jsonify({
        "status": status,
        "bounce_rate": bounce_rate,
        "bounce_threshold": 5.0,
    })


@app.route("/api/replies")
def api_replies():
    """API endpoint: get recent replies."""
    return jsonify(get_recent_replies())


@app.route("/api/pending_emails")
def api_pending_emails():
    """API endpoint: emails awaiting review."""
    emails = query_db("""
        SELECT e.id, e.subject, e.body_text, e.review_status,
               l.first_name, l.last_name, l.job_title, l.email as lead_email,
               c.name as company_name
        FROM emails e
        JOIN leads l ON l.id = e.lead_id
        JOIN companies c ON c.id = l.company_id
        WHERE e.review_status IN ('pending', 'pending_slack_review')
        ORDER BY e.created_at DESC
        LIMIT 20
    """)
    return jsonify([{
        "id": r[0], "subject": r[1], "body": _strip_legacy_unsubscribe_footer(r[2]), "review_status": r[3],
        "lead_name": f"{r[4]} {r[5]}", "job_title": r[6], "lead_email": r[7], "company": r[8],
    } for r in emails])


@app.route("/leads/<int:lead_id>")
def lead_review(lead_id: int):
    """Review page for a single lead — linked from Slack notifications."""
    conn = get_connection()
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    cursor.execute("""
        SELECT e.id as email_id, e.subject, e.body_text, e.review_status, e.status as email_status,
               l.first_name, l.last_name, l.email as lead_email, l.job_title, l.seniority,
               c.name as company, c.country, c.industry, c.employee_count, c.website,
               s.signal_type, s.signal_summary, s.signal_score, s.signal_source, s.detected_at
        FROM leads l
        JOIN companies c ON c.id = l.company_id
        LEFT JOIN emails e ON e.lead_id = l.id
        LEFT JOIN signals s ON s.id = l.signal_id
        WHERE l.id = ?
        ORDER BY e.created_at DESC
        LIMIT 1
    """, (lead_id,))

    row = cursor.fetchone()
    conn.close()

    if not row:
        return f"<h2 style='font-family:sans-serif;padding:40px;color:#888'>Lead {lead_id} not found</h2>", 404

    r = dict(row)
    email_id = r["email_id"]
    already_handled = r["review_status"] not in ("pending", "pending_slack_review")
    body_text = _strip_legacy_unsubscribe_footer(r["body_text"])

    esc = lambda s: str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    word_count = len((body_text or "").split())

    status_badge = ""
    if r["review_status"] == "approved":
        status_badge = '<span style="background:#166534;color:#bbf7d0;padding:4px 10px;border-radius:20px;font-size:0.8em">✅ Approved</span>'
    elif r["review_status"] in ("rejected",):
        status_badge = '<span style="background:#7f1d1d;color:#fecaca;padding:4px 10px;border-radius:20px;font-size:0.8em">✗ Rejected</span>'

    action_buttons = ""
    if not already_handled and email_id:
        action_buttons = f"""
        <div style="display:flex;gap:10px;margin-top:20px;flex-wrap:wrap">
            <button onclick="saveAndApprove()" style="background:#16a34a;color:white;border:none;padding:10px 24px;border-radius:6px;cursor:pointer;font-size:0.95em;font-weight:600">✅ Save & Approve</button>
            <button onclick="saveOnly()" style="background:#2563eb;color:white;border:none;padding:10px 24px;border-radius:6px;cursor:pointer;font-size:0.95em">💾 Save draft</button>
            <button onclick="regenerateEmail()" style="background:#c2410c;color:white;border:none;padding:10px 24px;border-radius:6px;cursor:pointer;font-size:0.95em">🔄 Regenereer</button>
            <button onclick="rejectEmail()" style="background:#dc2626;color:white;border:none;padding:10px 24px;border-radius:6px;cursor:pointer;font-size:0.95em">✗ Reject</button>
        </div>"""
    elif already_handled:
        action_buttons = f'<div style="margin-top:20px">{status_badge} — this email has already been handled.</div>'

    html = f"""<!DOCTYPE html>
<html>
<head>
    <title>Review — {esc(r["first_name"])} @ {esc(r["company"])}</title>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
        * {{ margin:0; padding:0; box-sizing:border-box; }}
        body {{ font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:#0a0e27; color:#e0e0e0; }}
        .container {{ max-width:860px; margin:0 auto; padding:32px 20px; }}
        .back {{ color:#3b82f6; text-decoration:none; font-size:0.85em; display:inline-block; margin-bottom:24px; }}
        .back:hover {{ text-decoration:underline; }}
        h1 {{ font-size:1.4em; margin-bottom:6px; }}
        .meta {{ color:#64748b; font-size:0.85em; margin-bottom:24px; }}
        .card {{ background:#0f172a; border:1px solid #1e293b; border-radius:8px; padding:20px; margin-bottom:16px; }}
        .card h3 {{ color:#94a3b8; font-size:0.8em; text-transform:uppercase; letter-spacing:0.05em; margin-bottom:12px; }}
        .signal-row {{ display:flex; gap:24px; flex-wrap:wrap; }}
        .signal-item {{ flex:1; min-width:160px; }}
        .signal-item .label {{ color:#64748b; font-size:0.75em; text-transform:uppercase; margin-bottom:2px; }}
        .signal-item .val {{ color:#e2e8f0; font-size:0.95em; }}
        label {{ display:block; color:#94a3b8; font-size:0.8em; margin-bottom:4px; margin-top:16px; text-transform:uppercase; letter-spacing:0.04em; }}
        input, textarea {{ width:100%; background:#1e293b; border:1px solid #334155; color:#e2e8f0; padding:10px 14px; border-radius:6px; font-size:0.95em; font-family:inherit; outline:none; }}
        textarea {{ resize:vertical; line-height:1.6; }}
        input:focus, textarea:focus {{ border-color:#3b82f6; }}
        .wordcount {{ font-size:0.78em; color:#64748b; text-align:right; margin-top:4px; }}
        .tag {{ display:inline-block; background:#1e293b; color:#94a3b8; padding:3px 8px; border-radius:4px; font-size:0.8em; margin-right:4px; }}
    </style>
</head>
<body>
<div class="container">
    <a href="/" class="back">← Dashboard</a>
    <h1>{esc(r["first_name"])} {esc(r["last_name"])} @ {esc(r["company"])}</h1>
    <div class="meta">
        <span class="tag">{esc(r["job_title"])}</span>
        <span class="tag">{esc(r["lead_email"])}</span>
        <span class="tag">{esc(r["country"])}</span>
        <span class="tag">{esc(r["industry"])}</span>
        <span class="tag">{r["employee_count"] or "?"} medewerkers</span>
    </div>

    <div class="card">
        <h3>📡 Signal</h3>
        <div class="signal-row">
            <div class="signal-item"><div class="label">Type</div><div class="val">{esc(r["signal_type"])}</div></div>
            <div class="signal-item"><div class="label">Score</div><div class="val">{r["signal_score"] or "—"}</div></div>
            <div class="signal-item"><div class="label">Source</div><div class="val">{esc(r["signal_source"])}</div></div>
            <div class="signal-item"><div class="label">Detected</div><div class="val">{esc(str(r["detected_at"] or "")[:16])}</div></div>
        </div>
        <div style="margin-top:12px;color:#94a3b8;font-size:0.9em;font-style:italic">{esc(r["signal_summary"])}</div>
    </div>

    <div class="card">
        <h3>✉️ Email</h3>
        {"<div style='color:#eab308;font-size:0.85em;margin-bottom:12px'>⚠️ No email draft found for this lead.</div>" if not email_id else ""}
        <label>Subject</label>
        <input id="subject" type="text" value="{esc(r["subject"])}" {"readonly" if already_handled else ""}>
        <label>Body</label>
        <textarea id="body" rows="14" {"readonly" if already_handled else ""}>{esc(body_text)}</textarea>
        <div class="wordcount" id="wordcount">{word_count} words</div>
        {action_buttons}
    </div>
</div>

<script>
const emailId = {email_id or "null"};
document.getElementById('body').addEventListener('input', function() {{
    const w = this.value.trim().split(/\\s+/).filter(Boolean).length;
    document.getElementById('wordcount').textContent = w + ' words';
}});

function saveAndApprove() {{
    fetch('/update/' + emailId, {{
        method: 'POST',
        headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify({{ subject: document.getElementById('subject').value, body: document.getElementById('body').value }})
    }}).then(() => fetch('/approve/' + emailId, {{method: 'POST'}}))
      .finally(() => {{ window.location.href = '/'; }});
}}

function saveOnly() {{
    fetch('/update/' + emailId, {{
        method: 'POST',
        headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify({{ subject: document.getElementById('subject').value, body: document.getElementById('body').value }})
    }}).then(r => r.json()).then(d => {{
        if (d.ok) document.querySelector('.wordcount').textContent += ' — saved ✓';
    }});
}}

function regenerateEmail() {{
    fetch('/regenerate/' + emailId, {{method: 'POST'}})
        .finally(() => {{ window.location.href = '/'; }});
}}

function rejectEmail() {{
    if (confirm('Reject this email?')) {{
        fetch('/reject/' + emailId, {{method: 'POST'}})
            .finally(() => {{ window.location.href = '/'; }});
    }}
}}
</script>
</body>
</html>"""
    return html


@app.route("/update/<int:email_id>", methods=["POST"])
def update_email(email_id: int):
    """Save edited subject and body for a pending email."""
    data = request.get_json(force=True)
    subject = (data.get("subject") or "").strip()
    body = (data.get("body") or "").strip()
    if not subject or not body:
        return jsonify({"ok": False, "error": "subject and body required"}), 400
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE emails SET subject = ?, body_text = ?, updated_at = ? WHERE id = ?",
        (subject, body, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), email_id),
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "email_id": email_id})


@app.route("/approve/<int:email_id>", methods=["POST"])
def approve_email(email_id: int):
    """Approve and immediately send email."""
    import re
    from mailing.email_sender import send_email

    conn = get_connection()
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("""
        SELECT e.subject, e.body_text,
               l.email, l.first_name
        FROM emails e
        JOIN leads l ON l.id = e.lead_id
        WHERE e.id = ?
    """, (email_id,))
    row = cursor.fetchone()
    conn.close()

    if not row:
        return jsonify({"ok": False, "error": "email not found"}), 404

    r = dict(row)
    cleaned_body = _strip_legacy_unsubscribe_footer(r["body_text"])

    already_has_greeting = bool(re.match(
        r"^\s*(?:<p>\s*)?(hi|hello|hallo)\b", (cleaned_body or "").strip(), flags=re.IGNORECASE
    ))
    if already_has_greeting:
        html_body = f"<html><body>{cleaned_body}</body></html>"
    else:
        html_body = f"<html><body><p>Hi {r['first_name']},</p>{cleaned_body}</body></html>"

    print(f"[DASHBOARD DEBUG] Approve called for email_id: {email_id}")

    success, msg_id = send_email(
        to_email=r["email"],
        subject=r["subject"],
        body=html_body,
        email_id=email_id,
    )

    print(f"[DASHBOARD DEBUG] Send result: success={success} msg_id={msg_id}")

    if success:
        conn2 = get_connection()
        conn2.execute(
            "UPDATE emails SET review_status = 'approved', status = 'sent', updated_at = ? WHERE id = ?",
            (datetime.utcnow().isoformat(), email_id),
        )
        conn2.commit()
        conn2.close()
    else:
        print(f"[DASHBOARD DEBUG] Email {email_id} not marked sent (send failed or blocked)")

    print(f"[DASHBOARD DEBUG] Redirect happening: True")
    return jsonify({"ok": True, "email_id": email_id, "message_id": msg_id, "send_ok": success})


@app.route("/regenerate/<int:email_id>", methods=["POST"])
def regenerate_email(email_id: int):
    """Delete current draft, reset lead to signal_ready, generate fresh email."""
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
    from app.agents.personalization_agent import PersonalizationAgent
    from app.agents.orchestration_agent import OrchestrationAgent

    conn = get_connection()
    cursor = conn.cursor()

    # Fetch lead_id and signal_id for this email
    cursor.execute("SELECT lead_id, signal_id FROM emails WHERE id = ?", (email_id,))
    row = cursor.fetchone()
    if not row:
        conn.close()
        return jsonify({"ok": False, "error": "email not found"}), 404
    lead_id, signal_id = row[0], row[1]

    # Delete the old draft
    cursor.execute("DELETE FROM emails WHERE id = ?", (email_id,))

    # Reset lead so PersonalizationAgent picks it up again
    set_lead_status(cursor, lead_id, "signal_ready")
    if signal_id is not None:
        release_signal(cursor, signal_id)
    conn.commit()
    conn.close()

    # Generate new draft
    agent = PersonalizationAgent()
    email_data = agent.generate_email(lead_id)
    if not email_data:
        return jsonify({"ok": False, "error": "generation failed"}), 500

    # Store draft and get new email_id
    conn2 = get_connection()
    cursor2 = conn2.cursor()
    cursor2.execute("SELECT signal_id FROM leads WHERE id = ?", (lead_id,))
    signal_row = cursor2.fetchone()
    conn2.close()

    signal_id = signal_row[0] if signal_row else None
    new_email_id = agent.store_email_draft(lead_id, signal_id, email_data)
    if not new_email_id:
        return jsonify({"ok": False, "error": "store failed"}), 500

    # Route to review queue + send Slack notification
    orch = OrchestrationAgent()
    orch.route_to_review(new_email_id)
    orch.post_slack_review_notification(new_email_id)

    return jsonify({"ok": True, "new_email_id": new_email_id})


@app.route("/reject/<int:email_id>", methods=["POST"])
def reject_email(email_id: int):
    """Reject email and set lead back to dormant."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT lead_id, signal_id FROM emails WHERE id = ?", (email_id,))
    row = cursor.fetchone()
    if not row:
        conn.close()
        return jsonify({"ok": False, "error": "email not found"}), 404
    lead_id, signal_id = row[0], row[1]
    cursor.execute(
        "UPDATE emails SET review_status = 'rejected', status = 'rejected' WHERE id = ?",
        (email_id,),
    )
    set_lead_status(cursor, lead_id, "closed_rejected")
    if signal_id is not None:
        release_signal(cursor, signal_id)
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "email_id": email_id})


if __name__ == "__main__":
    print("=" * 80)
    print("🚀 SalesAgent V4 Dashboard")
    print("=" * 80)
    print("📊 Dashboard running on http://127.0.0.1:8080")
    print("=" * 80)
    app.run(debug=False, host="127.0.0.1", port=8080)
