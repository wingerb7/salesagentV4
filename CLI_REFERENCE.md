# SalesAgent V4 — CLI Reference

> Generated April 2026. All paths relative to project root.

---

## Quick Start

The 10 most-used commands for day-to-day operations:

```bash
# 1. Start the full scheduler (daemon / production)
python orchestrator.py

# 2. Run a single pipeline stage manually
python orchestrator.py run signal_discovery

# 3. Check pipeline status
python orchestrator.py status

# 4. Run a bounded Phase 1 batch (safest way to test)
python3 scripts/run_phase1_limited.py --target-drafts 10 --prospect-limit 20

# 5. Dry-run follow-ups (preview without writing drafts)
python3 scripts/run_followups.py --dry-run

# 6. Open the monitoring dashboard
python monitoring/dashboard.py          # → http://127.0.0.1:8080

# 7. Reset everything and start fresh (dev/test)
python3 scripts/reset_pipeline.py --leads 5

# 8. Inspect/reset Lusha page cursors
python3 scripts/prospecting_cursor_admin.py list

# 9. Validate prerequisites before a run
python orchestrator.py preflight

# 10. Reset today's API budget counters
python orchestrator.py reset_budget
```

---

## 1. Orchestrator (`orchestrator.py`)

Central scheduler and manual trigger. Run without arguments to start the 24/7 APScheduler daemon.

### Commands

| Command | Description |
|---------|-------------|
| `python orchestrator.py` | Start 24/7 scheduler (all configured jobs) |
| `python orchestrator.py run <stage>` | Execute one stage immediately, then exit |
| `python orchestrator.py status` | Print pipeline row-counts per status |
| `python orchestrator.py reset_budget [date] [service]` | Delete API usage rows for a date/service |
| `python orchestrator.py preflight` | Validate DB, env vars, and dependencies |

### `run` — valid stage names

| Stage | What runs |
|-------|-----------|
| `prospecting` | `ProspectingAgent.run_weekly_prospecting()` |
| `signal_discovery` | `SignalDiscoveryAgent` + `CompanyDetectionAgent` |
| `contact_discovery` | `ContactDiscoveryAgent.run_discovery_pipeline()` |
| `outreach` | QA → Personalization → Orchestration → Send |
| `reply_handling` | `ConversationAgent.run()` |
| `signal_agent` | `SignalAgent.run()` |
| `dormant_scanner` | `DormantScanner.run()` |
| `daily_digest` | Post Slack #digest summary |

### `reset_budget` arguments

| Argument | Format | Default | Example |
|----------|--------|---------|---------|
| `date` | `YYYY-MM-DD` | today | `2026-03-30` |
| `service` | string | all services | `lusha` |

```bash
python orchestrator.py reset_budget                        # today, all services
python orchestrator.py reset_budget 2026-03-30             # specific date, all
python orchestrator.py reset_budget 2026-03-30 lusha       # specific date + service
```

---

## 2. Scripts (`scripts/`)

### `run_phase1_limited.py` — Bounded Phase 1 Batch

Run a full Phase 1 funnel (prospect → qualify → personalize → draft) with explicit limits, without touching `config.py`.

```
python3 scripts/run_phase1_limited.py [OPTIONS]
```

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `--target-drafts N` | int | `10` | Reporting target for drafts to create |
| `--prospect-limit N` | int | `0` | Max companies to prospect (0 = skip prospecting) |
| `--no-prospecting` | flag | off | Skip prospecting stage entirely |
| `--prefer-contact-discovery-current-run` | flag | off | Prioritise companies from this run in contact discovery |
| `--since YYYY-MM-DD` | date | — | Only process companies prospected since this date |

```bash
# Standard bounded run
python3 scripts/run_phase1_limited.py --target-drafts 10 --prospect-limit 20

# Re-run without re-prospecting
python3 scripts/run_phase1_limited.py --target-drafts 5 --no-prospecting

# Only process recent prospects
python3 scripts/run_phase1_limited.py --target-drafts 15 --since 2026-04-10
```

---

### `run_followups.py` — Follow-up Engine

Create time-triggered follow-up drafts (4d / 9d / 21d silence triggers).

```
python3 scripts/run_followups.py [OPTIONS]
```

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `--dry-run` | flag | off | Evaluate eligibility only; do not insert drafts |
| `--limit N` | int | unlimited | Max follow-up drafts to create across the run |

```bash
python3 scripts/run_followups.py                   # live run, unlimited
python3 scripts/run_followups.py --dry-run         # preview only
python3 scripts/run_followups.py --dry-run --limit 10
```

---

### `reset_pipeline.py` — Full Pipeline Reset

Wipe all database tables and run a fresh bounded pipeline from scratch. Prompts for confirmation in production mode (`TEST_MODE=False`).

```
python3 scripts/reset_pipeline.py [OPTIONS]
```

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `--leads N` | int | `1` | Number of companies to prospect in the reset run |

```bash
python3 scripts/reset_pipeline.py             # reset + 1 prospect
python3 scripts/reset_pipeline.py --leads 10  # reset + 10 prospects
```

**Steps:** DB clear → prospecting (N leads) → signal discovery → contact discovery → qualification → personalization → orchestration.

---

### `prospecting_cursor_admin.py` — Lusha Page Cursor Admin

Inspect and reset the stored pagination cursors for Lusha prospecting queries.

```
python3 scripts/prospecting_cursor_admin.py [--db-path PATH] <subcommand> [OPTIONS]
```

**Global flag:**

| Flag | Default | Description |
|------|---------|-------------|
| `--db-path PATH` | `config.DB_PATH` | SQLite database path |

**Subcommands:**

| Subcommand | Flags | Description |
|------------|-------|-------------|
| `list` | `--query-variant VAR` (optional) | Show all cursor rows; filter by variant if given |
| `reset` | `--query-variant VAR` (required), `--page N` (default 0) | Reset one variant to a specific page |
| `reset-all` | `--page N` (default 0) | Reset all variants to the same page |

```bash
python3 scripts/prospecting_cursor_admin.py list
python3 scripts/prospecting_cursor_admin.py list --query-variant financial_infrastructure
python3 scripts/prospecting_cursor_admin.py reset --query-variant financial_infrastructure
python3 scripts/prospecting_cursor_admin.py reset --query-variant financial_infrastructure --page 3
python3 scripts/prospecting_cursor_admin.py reset-all
python3 scripts/prospecting_cursor_admin.py reset-all --page 2
```

---

### `audit_live_gates.py` — Funnel Gate Audit

Audit prospecting, contact, and qualification gates and write a markdown report.

```
python3 scripts/audit_live_gates.py [OPTIONS]
```

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `--output PATH` | path | `docs/gate_audit_phase1.md` | Output path for the markdown report |
| `--print-only` | flag | off | Print to stdout only; skip writing the file |

```bash
python3 scripts/audit_live_gates.py
python3 scripts/audit_live_gates.py --output reports/gates.md
python3 scripts/audit_live_gates.py --print-only
```

---

### `diagnose_lusha_company.py` — Lusha API Diagnostics

Fire raw Lusha API calls and inspect the responses. Useful for debugging search/enrich issues.

```
python3 scripts/diagnose_lusha_company.py [--api-key KEY] <subcommand> [OPTIONS]
```

**Global flag:**

| Flag | Default | Description |
|------|---------|-------------|
| `--api-key KEY` | `config.LUSHA_API_KEY` | Override Lusha API key |

**Subcommands:**

| Subcommand | Required flags | Optional flags | Description |
|------------|---------------|----------------|-------------|
| `company-search` | — | `--country` (NL), `--search-text` (enterprise), `--page` (0), `--page-size` (10), `--profile-name`, `--variant-label` | Execute a company search |
| `company-enrich` | `--request-id`, `--company-ids ID…` | — | Enrich company IDs from a prior search |
| `contact-search` | `--company-domain`, `--job-title` | — | Search contacts for a domain + title |
| `contact-enrich` | `--request-id`, `--contact-ids ID…` | — | Enrich contact IDs from a prior search |

```bash
python3 scripts/diagnose_lusha_company.py company-search --country NL --search-text "fintech"
python3 scripts/diagnose_lusha_company.py company-enrich --request-id req-123 --company-ids c-1 c-2
python3 scripts/diagnose_lusha_company.py contact-search --company-domain example.com --job-title "Head Analytics"
python3 scripts/diagnose_lusha_company.py contact-enrich --request-id req-456 --contact-ids p-1 p-2
```

---

### `run_prospecting_phase2_regression.py` — Regression Harness

Run Phase 2 prospecting extraction logic against a golden fixture.

```
python3 scripts/run_prospecting_phase2_regression.py [fixture_path]
```

| Argument | Default | Description |
|----------|---------|-------------|
| `fixture_path` (positional, optional) | `data/fixtures/prospecting_phase2_golden.json` | Path to the regression fixture JSON |

```bash
python3 scripts/run_prospecting_phase2_regression.py
python3 scripts/run_prospecting_phase2_regression.py data/fixtures/my_fixture.json
```

---

## 3. Monitoring (`monitoring/`)

| Script | Invocation | Description |
|--------|-----------|-------------|
| `dashboard.py` | `python monitoring/dashboard.py` | Flask dashboard on `http://127.0.0.1:8080` |
| `daily_digest.py` | `python monitoring/daily_digest.py` | Post daily KPI summary to Slack #digest |
| `health_check.py` | `python monitoring/health_check.py` | Run health checks and post alerts to Slack #alerts |
| `cost_tracker.py` | `python monitoring/cost_tracker.py` | Print today's resource/cost summary as JSON |
| `pilot_kpi_report.py` | `python monitoring/pilot_kpi_report.py` | Print Mode 1 Pilot KPIs to stdout |

None of these accept CLI flags. `dashboard.py` starts a persistent server; the rest run once and exit.

---

## 4. Direct Agent / Workflow Execution

These modules expose a `__main__` block that instantiates the agent and calls `.run()`. No flags accepted. Primarily useful for isolated testing of a single component.

| Module | Invocation | Agent / Method |
|--------|-----------|----------------|
| `app/agents/conversation_agent.py` | `python app/agents/conversation_agent.py` | `ConversationAgent().run()` |
| `app/agents/followup_agent.py` | `python app/agents/followup_agent.py` | `FollowUpAgent().run()` |
| `app/agents/orchestration_agent.py` | `python app/agents/orchestration_agent.py` | `OrchestrationAgent().run()` |
| `app/agents/personalization_agent.py` | `python app/agents/personalization_agent.py` | `PersonalizationAgent().run_personalization_pipeline()` |
| `app/agents/signal_agent.py` | `python app/agents/signal_agent.py` | `SignalAgent().run()` |
| `app/workflows/signal_discovery/discovery.py` | `python app/workflows/signal_discovery/discovery.py` | `SignalDiscoveryAgent().run_discovery_pipeline()` |
| `app/workflows/company_gate/discovery_gate.py` | `python app/workflows/company_gate/discovery_gate.py` | `CompanyDetectionAgent().run_detection_pipeline()` |
| `app/workflows/contact_discovery/discovery.py` | `python app/workflows/contact_discovery/discovery.py` | `ContactDiscoveryAgent().run_discovery_pipeline()` |
| `app/workflows/lead_qualification/qualification.py` | `python app/workflows/lead_qualification/qualification.py` | `QualificationAgent().run_qualification_pipeline()` |
| `app/modules/dormant_scanner.py` | `python app/modules/dormant_scanner.py` | `DormantScanner().run()` |
| `app/modules/behavior_triggers.py` | `python app/modules/behavior_triggers.py` | `BehaviorTriggerEngine()` init |

> Prefer `python orchestrator.py run <stage>` over direct invocation in production — it respects budget guards and scheduler state.

---

## 5. Scheduler Reference

The APScheduler jobs registered in `app/core/scheduler.py` (timezone: `Europe/Amsterdam`):

| Time | Job ID | Equivalent manual command |
|------|--------|--------------------------|
| Monday 06:30 | `prospecting_weekly` | `python orchestrator.py run prospecting` |
| Daily 07:00 | `signal_discovery_daily` | `python orchestrator.py run signal_discovery` |
| Daily 08:00 | `contact_discovery_daily` | `python orchestrator.py run contact_discovery` |
| Daily 08:45–10:15 (random) | outreach window | `python orchestrator.py run outreach` |
| Daily 14:00 | `signal_agent_daily` | `python orchestrator.py run signal_agent` |
| Daily 17:30 | `dormant_scanner_daily` | `python orchestrator.py run dormant_scanner` |
| Daily 23:55 | `daily_digest_daily` | `python orchestrator.py run daily_digest` |
| Daily 00:05 | `schedule_outreach_window_daily` | _(internal scheduling only)_ |

---

## 6. All Entry Points — Quick Reference Table

| File | Invocation | Flags / Subcommands |
|------|-----------|---------------------|
| `orchestrator.py` | `python orchestrator.py [cmd]` | `run <stage>`, `status`, `reset_budget`, `preflight` |
| `scripts/run_phase1_limited.py` | `python3 scripts/run_phase1_limited.py` | `--target-drafts`, `--prospect-limit`, `--no-prospecting`, `--prefer-contact-discovery-current-run`, `--since` |
| `scripts/run_followups.py` | `python3 scripts/run_followups.py` | `--dry-run`, `--limit` |
| `scripts/reset_pipeline.py` | `python3 scripts/reset_pipeline.py` | `--leads` |
| `scripts/prospecting_cursor_admin.py` | `python3 scripts/prospecting_cursor_admin.py` | `list`, `reset`, `reset-all`; `--db-path`, `--query-variant`, `--page` |
| `scripts/audit_live_gates.py` | `python3 scripts/audit_live_gates.py` | `--output`, `--print-only` |
| `scripts/diagnose_lusha_company.py` | `python3 scripts/diagnose_lusha_company.py` | `company-search`, `company-enrich`, `contact-search`, `contact-enrich`; `--api-key` |
| `scripts/run_prospecting_phase2_regression.py` | `python3 scripts/run_prospecting_phase2_regression.py` | `[fixture_path]` |
| `monitoring/dashboard.py` | `python monitoring/dashboard.py` | _(none)_ — serves on :8080 |
| `monitoring/daily_digest.py` | `python monitoring/daily_digest.py` | _(none)_ |
| `monitoring/health_check.py` | `python monitoring/health_check.py` | _(none)_ |
| `monitoring/cost_tracker.py` | `python monitoring/cost_tracker.py` | _(none)_ |
| `monitoring/pilot_kpi_report.py` | `python monitoring/pilot_kpi_report.py` | _(none)_ |
