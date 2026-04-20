#!/usr/bin/env python3
"""
Test Orchestration Agent (Stap 6) with existing pipeline data
"""

import os
import sys

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from app.agents.orchestration_agent import OrchestrationAgent
from config import SEND_WINDOW_START, SEND_WINDOW_END, AUTO_SEND_THRESHOLD


def main():
    print("="*75)
    print("🚀 STAP 6 — ORCHESTRATION AGENT")
    print("="*75)

    agent = OrchestrationAgent()

    print(f"\n📊 Pipeline Status:")
    print(f"   Week: {agent.week_number} (Warmup)")
    print(f"   Today: {agent.today}")
    print(f"   Send Window: {SEND_WINDOW_START} - {SEND_WINDOW_END}")

    print(f"\n🎯 Constraints:")
    daily_limit = agent.calculate_daily_limit()
    print(f"   Daily Limit: {daily_limit} emails")
    print(f"   Bounce Rate Pause: {'YES ⚠️' if agent.check_bounce_rate() else 'No ✓'}")
    print(f"   Auto-Send Threshold: {AUTO_SEND_THRESHOLD} (0 = always review)")

    print(f"\n📍 Geographic Quota Today:")
    quota = agent.calculate_geo_quota()
    for country, count in sorted(quota.items(), key=lambda x: x[1], reverse=True):
        print(f"   {country}: {count} emails")

    print(f"\n▶️  Running orchestration pipeline...")
    agent.run_orchestration_pipeline()

    print("="*75 + "\n")


if __name__ == "__main__":
    main()
