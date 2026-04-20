# SalesAgent V4 - Signal Discovery Engine

**Version:** 4.0  
**Architecture Date:** 16 March 2026  
**README Sync:** 31 March 2026 (updated to current code behavior)

Signal-first outbound system with SQLite + APScheduler + Gmail SMTP + Claude.

Current architecture deltas vs older docs:

- Crunchbase is removed from the active pipeline.
- Firecrawl is removed; website enrichment uses `requests` + `BeautifulSoup`.
- Prospecting is now Lusha-first via `app/pipeline/prospecting.py` (weekly), with CSV import as optional bootstrap only.
- `ConversationAgent` still exists in the repo, but `reply_handling` is disabled in the current Phase 1 scheduler and manual run path.
- APScheduler job persistence is currently disabled; jobs are rebuilt in memory on each process start.
- The dashboard is a local control surface on `http://127.0.0.1:8080`; `DASHBOARD_PASSWORD` exists in `config.py` but is not enforced in `monitoring/dashboard.py`.

---

## Core Runtime Flow (Current)

```
Weekly Prospecting (free Lusha search)
    -> companies/leads stored as universe pool
    -> no email enrichment in this step

Daily Signal Discovery
    -> Tier 1 external signals + Tier 2/3 fallback signals

Company Detection (ICP gate)
    -> signals.status: new -> rejected (or company stays qualified)

Contact Discovery (daily stage)
    -> tries existing universe leads first (/person enrich)
    -> fallback uses Lusha search -> enrich (requestId + contactIds)
    -> only stores leads with real email
    -> links contact_found leads to pending signal_id

Outreach stage
    -> optional pre-step: run contact_discovery when pending work exists
    -> Qualification (contact_found -> signal_ready/dormant)
    -> Personalization (signal_ready -> email draft)
    -> Orchestration (manual review queue by default)
    -> Send queued emails

Reply Handling (implemented, but disabled in current Phase 1 run path)
    -> ConversationAgent exists for Gmail IMAP ingest + Claude classification
    -> no daily scheduler registration at the moment

Engagement + Lifecycle
    -> Signal Agent (behavior triggers + bounce handling)
    -> Dormant Scanner (pause/reactivate/archive logic)
    -> Daily Digest (Slack summary)

No signal case
    -> company stays in universe
    -> Tier 2/3 fallback can still create internal signals after configured delays (`+14 days` / `+30 days` in current production config)
```

---

## Scheduler Jobs (Actual)

Scheduler timezone comes from `SCHEDULER_TIMEZONE` in `config.py` (default: `Europe/Amsterdam`).

Note: APScheduler persistence is currently disabled in `app/core/scheduler.py`, so jobs are recreated on startup instead of being restored from a persistent job store.

Registered APScheduler jobs (`app/core/scheduler.py`):

- Monday 06:30: `prospecting_weekly` (`ProspectingAgent.run_weekly_prospecting`)
- Daily 00:05: `schedule_outreach_window_daily` (plan random outreach run between `08:45-10:15`)
- Daily 07:00: `signal_discovery_daily` (`SignalDiscoveryAgent` + `CompanyDetectionAgent`)
- Daily 08:00: `contact_discovery_daily` (`ContactDiscoveryAgent.run_discovery_pipeline`)
- Daily random in send window: outreach window job (`Qualification` + `Personalization` + `Orchestration` + `Send`)
- Daily 14:00: `signal_agent_daily` (`SignalAgent.run`)
- Daily 17:30: `dormant_scanner_daily` (`DormantScanner.run`)
- Daily 23:55: `daily_digest_daily` (`post_daily_digest`)
- Not currently registered: `reply_handling_daily` (`ConversationAgent.run`)

Compact schedule view:

```text
MONDAY 06:30   prospecting.py         - Lusha ICP search (weekly)
DAILY 07:00    signal_discovery.py    - Google News RSS + Tier 2/3 fallbacks
DAILY 08:00    contact_discovery.py   - Lusha enrichment on-demand
DAILY 08:45-10:15 outreach            - Qualification + Personalization + Orchestration + Send
DAILY 14:00    signal_agent.py        - Behavior triggers + bounce handling
DAILY 17:30    dormant_scanner.py     - Re-activation + pausing + archival
DAILY 23:55    daily_digest.py        - Slack summary
```

Manual-only scripts:

- `health_check`

---

## CLI Commands (Actual)

```bash
# Run scheduler (24/7)
python orchestrator.py

# Run one stage manually
python orchestrator.py run prospecting
python orchestrator.py run signal_discovery
python orchestrator.py run contact_discovery
python orchestrator.py run outreach
python orchestrator.py run reply_handling  # currently logs skip (Phase 1 disabled)
python orchestrator.py run signal_agent
python orchestrator.py run dormant_scanner
python orchestrator.py run daily_digest

# Show aggregated DB status counts
python orchestrator.py status

# Reset daily api_usage rows (optional, useful during local testing / budget resets)
python orchestrator.py reset_budget
python orchestrator.py reset_budget 2026-03-30
python orchestrator.py reset_budget 2026-03-30 lusha

# Validate runtime prerequisites
python orchestrator.py preflight
```

---

## Project Structure

```text
salesagent_v4/
├── config.py
├── orchestrator.py
├── requirements.txt
├── app/
│   ├── core/
│   │   ├── database.py
│   │   └── scheduler.py
│   ├── pipeline/
│   │   ├── prospecting.py             # primary prospecting (Lusha ICP search + enrich path)
│   │   ├── signal_discovery.py
│   │   ├── company_detection.py
│   │   ├── contact_discovery.py
│   │   └── qualification_agent.py
│   ├── pipeline_v2/
│   │   └── prospecting/
│   │       └── flow.py                # source of truth for universe building via v2 prospecting
│   ├── agents/
│   │   ├── personalization_agent.py
│   │   ├── orchestration_agent.py
│   │   ├── conversation_agent.py
│   │   └── signal_agent.py
│   └── modules/
│       ├── behavior_triggers.py
│       ├── dormant_scanner.py
│       └── unsubscribe_handler.py
├── mailing/
│   ├── generate_outreach.py
│   ├── email_sender.py
│   └── tracking_utils.py
├── monitoring/
│   ├── dashboard.py
│   ├── cost_tracker.py
│   ├── health_check.py
│   ├── daily_digest.py
│   └── pilot_kpi_report.py
├── scripts/
│   └── reset_pipeline.py
└── data/
    └── salesagent_v4.db
```

---

## Database Schema

`app/core/database.py` defines **8** core tables:

1. `companies`
2. `signals`
3. `leads`
4. `emails`
5. `events`
6. `replies`
7. `unsubscribe_log`
8. `api_usage`

---

## Setup

### 1. Environment

```bash
python3 -m venv .venv
source .venv/bin/activate  # macOS/Linux
pip install -r requirements.txt
```

### 2. Configure `.env`

No `.env.example` file is currently in the repo. Create `.env` manually with at least:

- `LUSHA_API_KEY`
- `ANTHROPIC_API_KEY`
- `EMAIL_SENDER_ADDRESS`
- `EMAIL_SENDER_PASSWORD`
- `SLACK_WEBHOOK_URL` (recommended for Slack review notifications, digest, and alerts)
- `SCHEDULER_TIMEZONE` (optional, default: `Europe/Amsterdam`)
- `PHASE1_LAUNCH_DATE` (optional, default: `2026-03-31`)
- `DASHBOARD_BASE_URL` (optional, used in unsubscribe links; default: `http://localhost:8080`)

Important current-code notes:

- `TEST_RECIPIENT_EMAIL` only matters when `TEST_MODE` is enabled.
- `TEST_MODE` is read from `.env` via `config.py`; when it is `true`, outbound mail is redirected to `TEST_RECIPIENT_EMAIL`.
- `DASHBOARD_PASSWORD` is defined in `config.py`, but the Flask dashboard does not currently enforce password auth.

### 3. Preflight / initialize DB

```bash
python orchestrator.py preflight
python orchestrator.py status
```

`SalesAgentV4` init calls `init_database()` automatically. Running `status` is a safe way to create/check the SQLite schema locally.

---

## Monitoring and Ops

### Dashboard

```bash
python monitoring/dashboard.py
```

Runs on `http://127.0.0.1:8080` with:

- pipeline summary
- cost and budget usage
- bounce rate
- pending review queue
- review actions: edit, approve/send, regenerate, reject
- recent replies

Security / behavior notes:

- The dashboard is not read-only; it changes email state.
- Treat it as local-only. Password auth is not active in the current Flask app, so do not expose it publicly.

### Other operational scripts

```bash
python monitoring/health_check.py
python monitoring/daily_digest.py
python monitoring/cost_tracker.py
python monitoring/pilot_kpi_report.py
```

Pilot planning and go/no-go criteria:
- `MODE1_PILOT_RUNBOOK.md`

### Datasette

```bash
datasette data/salesagent_v4.db
```

The dashboard footer assumes Datasette is available at `http://localhost:8001/salesagent_v4`.

---

## Implementation Status (Code Reality)

Implemented:

- database schema + indexes
- universe CSV import
- weekly Lusha prospecting (`search`) + on-demand enrich
- signal discovery (Google News RSS + Tier 2/3 fallback generation)
- company detection (ICP + contact limit + website scrape caching)
- contact discovery (search -> enrich via requestId/contactIds + no-empty-email guard)
- qualification scoring/routing
- personalization with quality checks
- orchestration + send pipeline + Slack review notifications
- conversation agent (Gmail IMAP + Claude classification + referral routing; implemented but not scheduled in current Phase 1)
- dashboard, cost tracker, digest, health check modules
- offline integration test suite (`test_pipeline.py`, with mocks)

Partial / pending:

- `reply_handling` is intentionally disabled in the current Phase 1 scheduler/manual run path
- Tier 2/3 fallback timing only uses immediate SQL behavior when `TEST_MODE=true`

---

## Known Gaps / Limitations

- `contact_discovery` still tries legacy universe enrichment via `/person` first; this often returns no match and then falls back to search+enrich.
- Lusha data coverage is incomplete: not every matched contact has an email available in Lusha.
- daily budget guardrails can stop `contact_discovery` mid-run when caps are reached.
- APScheduler job-store persistence is disabled; jobs are rebuilt in memory after each restart.
- `conversation_agent` sent-folder scan can be slow if reply handling is re-enabled (default guardrails: 300 messages, 20 batches, 25 seconds).
- `TEST_MODE=true` redirects outbound mail to `TEST_RECIPIENT_EMAIL`; switch it off in `.env` before live sending.
- The dashboard currently has no enforced auth; keep it bound to localhost/private access only.
- Slack Block Kit interactive buttons are not used; manual review actions happen in the local dashboard (`http://127.0.0.1:8080`).

---

## References

- `SalesAgent_V4_ARCHITECTURE.md`
- `config.py`
- `app/core/database.py`
- docstrings in pipeline/agent modules
