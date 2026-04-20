# SalesAgent V4 — Architecture Overview

> Generated 2026-04-02. Senior-engineer review format.

---

## Architectural Summary

- **Signal-first B2B outreach automation** — discovers external buying signals (hiring, leadership change, M&A) _before_ spending money on contact enrichment, inverting the traditional lead-first funnel
- **Core pipeline is linear and staged**: Prospecting → Signal Discovery → Company Detection → Contact Discovery → Qualification → Personalization → Orchestration → Send → Engagement → Dormant Scan
- **SQLite as the single source of truth** with 8 tables; all pipeline stages communicate through database state transitions, not direct function calls
- **Three external paid services**: Lusha (company + contact enrichment), Anthropic Claude Sonnet 4 (email copy generation, reply classification), Gmail SMTP/IMAP (send + reply ingestion)
- **APScheduler** drives the daily cadence with staggered jobs from 06:30–23:55 UTC; outreach send window is randomized within 08:45–10:15 to mimic human behavior
- **Hard budget caps enforced at runtime**: €10/day Lusha, €1.50/day Claude, €12.50/day total — pipeline auto-pauses on overage
- **Two review modes**: Phase 1 = all drafts routed to Slack + local Flask dashboard for human approval; Phase 2 (future) = auto-send for emails scoring ≥85
- **Engagement loop is fully tracked** via an immutable `events` table; follow-up triggers fire on clicks (same day), 3+ opens (Day 3), or 7-day silence (breakup email)
- **GDPR-compliant**: Unsubscribe tokens in every email, opt-out recorded in `unsubscribe_log`, hard bounces auto-archive
- **ConversationAgent (reply classification) is built but disabled** in Phase 1 — the reply handling loop is not yet closed

---

## System Architecture Diagram

```mermaid
graph TD
    CSV[CSV Universe / Sample Companies] --> UB[Universe Builder]
    UB --> DB_CO[(companies table)]

    LUSH_SEARCH[Lusha Company Search API] --> PA[Prospecting Agent\nMon 06:30]
    PA --> DB_CO

    RSS[Google News RSS] --> SDA[Signal Discovery Agent\nDaily 07:00]
    DB_CO --> SDA
    SDA --> DB_SIG[(signals table)]

    DB_SIG --> CDA[Company Detection Agent\nDaily 07:30]
    CDA -->|scrape| WEB[Website Scraping\nBeautifulSoup]
    CDA -->|qualified| DB_CO

    DB_CO --> CTA[Contact Discovery Agent\nDaily 08:00]
    LUSH_ENRICH[Lusha Contact Search + Enrich API] --> CTA
    CTA --> DB_LD[(leads table)]

    DB_LD --> QA[Qualification Agent\nDaily outreach window]
    QA -->|priority_score| DB_LD

    DB_LD --> PER[Personalization Agent\nClaude Sonnet 4]
    CLAUDE[Anthropic API] --> PER
    PER --> DB_EM[(emails table\ndraft)]

    DB_EM --> ORCH[Orchestration Agent\nMode 1: Manual\nMode 2: Auto-send]
    SLACK[Slack Webhook] --> ORCH
    DASH[Flask Dashboard :8080] --> ORCH
    ORCH --> SENDER[Email Sender\nGmail SMTP]
    SENDER --> DB_EM_SENT[(emails table\nsent)]
    DB_EM_SENT --> DB_EV[(events table\nopen / click / bounce)]

    DB_EV --> SIGAGT[Signal Agent\nDaily 14:00]
    SIGAGT -->|follow-up drafts| DB_EM
    SIGAGT -->|bounces| DB_LD

    GMAIL_IMAP[Gmail IMAP] --> CONV[Conversation Agent\nDISABLED Phase 1]
    CONV --> DB_REP[(replies table)]
    CONV --> DB_LD

    DB_CO --> DORM[Dormant Scanner\nDaily 17:30]
    DB_LD --> DORM
    DORM -->|reactivate| DB_LD
    DORM -->|pause| DB_CO

    DB_EM_SENT --> DIGEST[Daily Digest\n23:55 UTC]
    DB_EV --> DIGEST
    DIGEST --> SLACK

    subgraph Cost Control
        CT[Cost Tracker] --> LUSHA_CAP[Lusha: €10/day]
        CT --> CLAUDE_CAP[Claude: €1.50/day]
        CT --> SLACK
    end

    PA --> CT
    CTA --> CT
    PER --> CT
```

---

## Module Breakdown

### `orchestrator.py` — Entry Point & CLI
- Initializes APScheduler, registers all jobs, provides CLI commands (`run`, `status`, `import`, `preflight`, `reset_budget`)
- **Inputs:** CLI args, `.env` config
- **Outputs:** Spawns pipeline stages on schedule

---

### `app/core/database.py` — Schema & State Machine
- Defines all 8 tables and manages status lifecycle transitions
- Key helpers: `add_signal()`, `update_lead_status()`, `log_event()`
- **Inputs:** Nothing external — pure DDL + helpers
- **Outputs:** SQLite DB at `data/salesagent_v4.db`

**Status lifecycles:**

| Entity | Flow |
|--------|------|
| Company | `new` → `qualified` → `paused` / `archived` |
| Signal | `new` → `used` / `rejected` |
| Lead | `contact_found` → `signal_ready` → `emailed` / `in_conversation` / `dormant` / `unsubscribed` / `archived` |
| Email | `draft` → `queued` → `sent` / `bounced` / `rejected` |

---

### `app/core/scheduler.py` — Timing Layer
- Wraps APScheduler, registers cron jobs, calculates random outreach window
- In-memory job store (no persistence across restarts)

**Job schedule:**

| Time (UTC) | Job | Stage |
|------------|-----|-------|
| Mon 06:30 | `prospecting_weekly` | Lusha company search |
| Daily 07:00 | `signal_discovery_daily` | Google News RSS + fallback signals |
| Daily 08:00 | `contact_discovery_daily` | Lusha contact enrichment |
| Daily 00:05 | `schedule_outreach_window` | Pick random time 08:45–10:15 |
| Daily 08:45–10:15 | `outreach_job` | Qualify + Personalize + Send |
| Daily 14:00 | `signal_agent_daily` | Behavior triggers + bounce handling |
| Daily 17:30 | `dormant_scanner_daily` | Company/lead lifecycle |
| Daily 23:55 | `daily_digest_daily` | Slack summary |

---

### `app/pipeline/prospecting.py` — Company Universe Builder
- Calls Lusha `/company/search`, applies ICP filters and lookalike scoring against a seed profile
- Hard filters: service firms, government, wrong country, duplicate domain
- Soft filters: segment mismatch (defer, not hard reject)
- Lookalike thresholds: mid-market ≥0.45, multinational ≥0.25
- **Inputs:** Seed companies CSV, Lusha API
- **Outputs:** `companies` rows + `prospecting_backlog` rows
- Supporting modules: [prospecting_acceptance.py](app/pipeline/prospecting_acceptance.py), [prospecting_normalization.py](app/pipeline/prospecting_normalization.py), [seed_profile.py](app/pipeline/seed_profile.py)

---

### `app/pipeline/signal_discovery.py` — Signal Engine

**Three-tier architecture:**

| Tier | Type | Score | Trigger | Max Age |
|------|------|-------|---------|---------|
| 1 | `hiring_spike` | 80 | Google News RSS | 60 days |
| 1 | `leadership_change` | 90 | Google News RSS | 60 days |
| 1 | `acquisition_merge` | 95 | Google News RSS | 90 days |
| 1 | `data_analytics_vacancy` | 70 | Google News RSS | 30 days |
| 2 | `icp_match` | 55 | Company in universe 14+ days | — |
| 3 | `website_observation` | 45 | Company in universe 30+ days | — |

- **Inputs:** `companies` table, RSS feeds
- **Outputs:** `signals` table rows

---

### `app/pipeline/company_detection.py` — Post-Signal ICP Gate
- Scrapes company website with BeautifulSoup, confirms ICP fit, promotes company to `qualified`
- Website content cached for 90 days
- **Inputs:** `signals` (new), `companies`
- **Outputs:** `companies.status = 'qualified'`, cached website summary

---

### `app/pipeline/contact_discovery.py` — On-Demand Lead Enrichment
- Lusha contact search by domain + title priority list, then enrich for email
- Title priority: CDO → Head of Data/Analytics → CTO → COO/VP Strategy → Head of Operations
- Max 2 active leads per company per 30 days
- **Inputs:** Qualified companies with new signals
- **Outputs:** `leads` rows with email + job title

---

### `app/pipeline/qualification_agent.py` — Priority Scorer

```
priority_score = (icp_score × 0.50) + (signal_score × 0.35) + (timing_score × 0.15)
timing_score   = 100 × e^(−0.05 × days_old)
```

- Tier 1 signals: score ≥70 → `signal_ready`, else `dormant`
- Tier 2/3 signals: always → `signal_ready`
- **Inputs:** `leads` (contact_found)
- **Outputs:** Updated `leads.priority_score` + status

---

### `app/agents/personalization_agent.py` — Copy Generator
- Calls Claude Sonnet 4 with signal context; validates output before accepting
- Quality checks: signal mention, length ≤120 words, forbidden words, no unsourced numeric claims, opening not repeated from last 20 emails
- Max 2 regeneration attempts before routing to manual review
- **Inputs:** `leads` (signal_ready), `signals`
- **Outputs:** `emails` (draft) with tracking pixel + unsubscribe token

---

### `app/agents/orchestration_agent.py` — Send Gate
- Mode 1 (Phase 1): all drafts → Slack notification → dashboard review
- Mode 2 (Phase 2): auto-send queue for emails scoring ≥85
- Warmup throttle: 5 → 10 → 15 emails/day
- Geo quotas: NL 60%, Nordics 25%, DACH 15%
- Circuit breaker: bounce rate >5% → pause all sends + Slack alert
- **Inputs:** `emails` (draft)
- **Outputs:** `emails` (sent), `events` (sent)

---

### `app/agents/signal_agent.py` — Engagement Reactor
- Monitors `events` table; triggers follow-ups based on engagement patterns
- Click → follow-up same day
- 3+ opens + 3+ days elapsed → gentle follow-up
- 7-day silence → breakup email
- Hard bounces (5xx) → immediate unsubscribe; soft bounces ≥2× → archive lead
- Max 3 follow-ups per sequence
- **Inputs:** `events`, `emails` (sent)
- **Outputs:** New `emails` (draft) for follow-up, updated `leads`

---

### `app/agents/conversation_agent.py` — Reply Classifier *(disabled Phase 1)*
- Gmail IMAP poll, `In-Reply-To` thread matching, Claude classification into 7 intent buckets
- Buckets: `interested` / `not_now` / `out_of_office` / `wrong_person` / `unsubscribe` / `referral` / `other`
- **Inputs:** Gmail Sent folder (IMAP)
- **Outputs:** `replies` table, `leads.status = 'in_conversation'`

---

### `app/modules/dormant_scanner.py` — Lifecycle Janitor
- Pauses companies with no activity in 45 days
- Reactivates dormant leads when a new signal arrives at their company
- Archives leads after 180 days of inactivity
- Schedules re-engagement: positive reply sentiment → +90 days, neutral → +180 days
- **Inputs:** `companies`, `leads`, `signals`
- **Outputs:** Status updates across both tables

---

### `mailing/` — Send Infrastructure

| File | Responsibility |
|------|---------------|
| [email_sender.py](mailing/email_sender.py) | Gmail SMTP, signature embedding, bounce classification |
| [generate_outreach.py](mailing/generate_outreach.py) | Claude API wrapper, prompt templates per signal tier |
| [tracking_utils.py](mailing/tracking_utils.py) | Tracking pixel generation, link wrapping |
| [signal_copy_helpers.py](mailing/signal_copy_helpers.py) | Signal mention detection, validation utilities |

---

### `monitoring/` — Observability Layer

| File | Responsibility |
|------|---------------|
| [cost_tracker.py](monitoring/cost_tracker.py) | Per-service budget enforcement, Slack alerts at 80%/100% |
| [dashboard.py](monitoring/dashboard.py) | Flask UI at `:8080` — review queue, pipeline stats, manual actions |
| [daily_digest.py](monitoring/daily_digest.py) | End-of-day Slack summary with full metrics breakdown |
| [health_check.py](monitoring/health_check.py) | Preflight validation of API keys, DB connectivity, budget status |

---

## Weak Spots & Architectural Risks

### 1. SQLite under concurrent write load
All pipeline stages share a single SQLite file with no connection pooling. APScheduler runs up to 4 parallel workers — concurrent writes will hit lock contention under load. WAL mode is not configured by default.

### 2. In-memory scheduler state lost on crash
Jobs are registered fresh on every startup. A crash between the `schedule_outreach_window` job (00:05) and actual outreach execution (08:45–10:15) loses the randomized send time — the outreach window simply won't fire that day.

### 3. Bounce detection is post-hoc only
Bounces are detected by scanning the `events` log, not from SMTP DSN messages. Hard bounces that arrive as Gmail delivery failures are invisible to the system — only bounces that show up as tracked events are caught.

### 4. ConversationAgent disabled but reply state is untracked
Reply handling is implemented but not running. There's no system-level indicator that a lead has replied. A human reviewing the Slack queue has no way to know a lead is already `in_conversation` until the agent is enabled, creating a risk of double-outreach to hot leads.

### 5. No email template versioning or A/B testing
All prompt templates and copy logic live as inline Python strings in `generate_outreach.py`. There's no version tracking and no way to correlate copy variations with reply rates.

### 6. Dashboard has no authentication enforced
`DASHBOARD_PASSWORD` exists in config but is not applied. Anyone with local network access can approve/reject emails or view all prospect data.

### 7. Lusha fallback still calls deprecated `/person` endpoint
`contact_discovery.py` attempts a legacy enrich endpoint before falling back to the current search-then-enrich flow. Failed lookups make two API calls (and spend two credits) before giving up.

### 8. Signal dedup can miss duplicate events
Signals are deduplicated by `signal_hash` (company_id + signal_type + date). But company name alias matching in `signal_discovery.py` uses fuzzy string matching against domain-derived names — the same real-world event can match under two slightly different aliases, producing two signals with different hashes.

### 9. Website scraping cache has no event-based invalidation
The 90-day TTL cache for company websites has no invalidation trigger. A company that rebrands, changes focus, or goes through M&A mid-cache will be enriched with stale data for up to 3 months.

### 10. No dead-letter handling for failed Claude calls
If personalization fails after 2 regeneration attempts, the email is marked for manual review — but there's no retry queue, no dedicated Slack alert for generation failures, and no way to distinguish "failed quality check" from "API error" in the dashboard.
