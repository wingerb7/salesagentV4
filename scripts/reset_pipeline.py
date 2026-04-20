#!/usr/bin/env python3
"""
reset_pipeline.py — Schone lei + volledige pipeline run.

Gebruik:
  python3 scripts/reset_pipeline.py             # 1 lead (standaard)
  python3 scripts/reset_pipeline.py --leads 10  # 10 leads

Stappen:
  1. Database leegmaken (alle rijen, tabellen blijven intact)
  2. Prospecting v2: N leads ophalen via Lusha
  3. SignalDiscoveryAgent: signalen scannen voor alle companies
  4. ContactDiscovery → Qualification → Personalization → Orchestration
  5. Samenvatting + dashboard link
"""

import sys
import os
import argparse
import sqlite3

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.database import DB_PATH, get_connection, init_database
from config import TEST_MODE, TEST_RECIPIENT_EMAIL


# ---------------------------------------------------------------------------
# Stap 1 — Database leegmaken
# ---------------------------------------------------------------------------

TABLES_TO_CLEAR = [
    "emails",
    "leads",
    "signals",
    "companies",
    "events",
    "replies",
    "api_usage",
]

def reset_database():
    print("\n=== Stap 1 — Database leegmaken ===")
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("PRAGMA foreign_keys = OFF")
    for table in TABLES_TO_CLEAR:
        cur.execute(f"DELETE FROM {table}")
        print(f"  ✓ {table} leeggemaakt ({cur.rowcount} rijen verwijderd)")
    cur.execute("PRAGMA foreign_keys = ON")
    conn.commit()
    conn.close()
    print("  Database is schoon.\n")


# ---------------------------------------------------------------------------
# Stap 2 — Prospecting: N leads
# ---------------------------------------------------------------------------

def run_prospecting(lead_limit: int):
    print(f"=== Stap 2 — Prospecting (limiet: {lead_limit} leads) ===")
    import config as config_module
    from app.pipeline_v2.prospecting.flow import run_prospecting as run_prospecting_v2

    original_cap = config_module.LUSHA_WEEKLY_PROSPECT_CAP
    config_module.LUSHA_WEEKLY_PROSPECT_CAP = lead_limit

    try:
        run_prospecting_v2()
    finally:
        config_module.LUSHA_WEEKLY_PROSPECT_CAP = original_cap

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM leads")
    count = cur.fetchone()[0]
    conn.close()

    if count == 0:
        print("  ⚠️  Geen leads gevonden via Lusha — controleer API key en ICP filters.")
        print("  Script stopt hier.\n")
        sys.exit(1)

    print(f"  ✓ {count} lead(s) ingevoegd.\n")
    return count


# ---------------------------------------------------------------------------
# Stap 3 — Signal discovery voor alle companies
# ---------------------------------------------------------------------------

def run_signal_discovery():
    print("=== Stap 3 — Signal discovery (alle companies) ===")
    from app.workflows.signal_discovery.discovery import SignalDiscoveryAgent
    SignalDiscoveryAgent().run_discovery_pipeline()

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM signals WHERE status = 'new'")
    count = cur.fetchone()[0]
    conn.close()
    print(f"  ✓ {count} signaal/signalen aangemaakt.\n")


# ---------------------------------------------------------------------------
# Stap 4 — Contact discovery + outreach voor alle leads
# ---------------------------------------------------------------------------

def run_outreach():
    print("=== Stap 4 — Contact discovery + outreach (alle leads) ===")

    from app.agents.personalization_agent import PersonalizationAgent
    from app.agents.orchestration_agent import OrchestrationAgent
    from app.workflows.contact_discovery.discovery import ContactDiscoveryAgent
    from app.workflows.lead_qualification.qualification import QualificationAgent

    print("  → Contact discovery...")
    ContactDiscoveryAgent().run_discovery_pipeline()

    print("  → Kwalificatie...")
    QualificationAgent().run_qualification_pipeline()

    print("  → Personalisatie (email drafts genereren)...")
    PersonalizationAgent().run_personalization_pipeline()

    print("  → Orchestratie (Slack review notificaties)...")
    OrchestrationAgent().run_orchestration_pipeline()

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM emails WHERE review_status IN ('pending', 'pending_slack_review')")
    pending = cur.fetchone()[0]
    conn.close()
    return pending


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Reset SalesAgent pipeline")
    parser.add_argument("--leads", type=int, default=1, metavar="N",
                        help="Aantal leads om op te halen (standaard: 1)")
    args = parser.parse_args()
    lead_limit = max(1, args.leads)

    print("=" * 60)
    print("  SALESAGENT V4 — PIPELINE RESET")
    print("=" * 60)

    if not TEST_MODE:
        print("\n⚠️  WAARSCHUWING: TEST_MODE=False — echte emails worden verstuurd!")
        antwoord = input("  Doorgaan? (ja/nee): ").strip().lower()
        if antwoord != "ja":
            print("  Afgebroken.")
            sys.exit(0)
    else:
        if not TEST_RECIPIENT_EMAIL:
            print("\n❌ TEST_MODE=True maar TEST_RECIPIENT_EMAIL is niet ingesteld.")
            sys.exit(1)
        print(f"\n  TEST_MODE: aan — emails gaan naar {TEST_RECIPIENT_EMAIL}")
        print(f"  Leads limiet: {lead_limit}")

    init_database()

    reset_database()
    leads_verwerkt = run_prospecting(lead_limit)
    run_signal_discovery()
    emails_klaar = run_outreach()

    print("=" * 60)
    print(f"  ✅ Klaar — {leads_verwerkt} leads verwerkt, {emails_klaar} emails klaar voor review")
    print(f"   Open dashboard: http://localhost:8080")
    print("=" * 60)


if __name__ == "__main__":
    main()
