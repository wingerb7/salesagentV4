#!/usr/bin/env python3
"""
SALESAGENT V4 — COMPLETE DOCUMENTATION

A signal-first, outbound sales automation system for B2B.
Composed of 6 sequential agents that work together to identify, qualify, and 
reach out to target prospects with personalized emails.

VERSION: 4.0
DATE: 17 March 2026
STATUS: ✅ All 6 agents complete and tested
"""

# ============================================================================
# 📋 ARCHITECTURE OVERVIEW
# ============================================================================

"""
SIGNAL-FIRST PIPELINE
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Unlike V2/V3 which polled contact lists, V4 begins with external events:

    Tier 1 Signals          →  Tier 2 Fallback        →  Tier 3 Fallback
    (Google News RSS,         (ICP match at 14 days)     (Website observation
     LinkedIn Jobs)                                       at 30 days)
            ↓                         ↓                         ↓
    External events         → Companies without       → Companies still
    (Funding rounds,           recent activity           without signals
     Hiring spikes,           get rescored via ICP       get re-examined
     Leadership changes)      matching                   for changes

    COST MODEL: Only spend Lusha credits AFTER signal + ICP match
    Savings: 60-70% fewer lookups vs V2/V3


THE 5 ACTIVE AGENTS
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

STAP 0: PROSPECTING V2             Task: Build the company universe
  Input:  seed/example companies + weekly Lusha prospecting capacity
  Output: qualified companies in the companies table
  File:   app/pipeline_v2/prospecting/flow.py
  Run:    python orchestrator.py run prospecting

STAP 1: SIGNAL DISCOVERY            Task: Find external triggers
  Input:  companies table (status='new')
  Tier 1: Google News + LinkedIn Job postings
  Tier 2: ICP match fallback (14 days with no signal)
  Tier 3: Website observation (30 days with no signal)
  Output: signals table with type, score, hash (dedup)
  File:   app/workflows/signal_discovery/discovery.py
  Run:    python3 -m app.workflows.signal_discovery.discovery

STAP 2: COMPANY DETECTION           Task: Apply ICP gate before paying for leads
  Input:  signals table (status='new')
  Gate:   5-step filter (geo ✓ industry ✓ size ✓ exclusions ✓ contact_limit ✓)
  Enrich: requests + BeautifulSoup website scraping (optional)
  Output: companies.status='qualified', signals.status updated
  File:   app/workflows/company_gate/discovery_gate.py
  Run:    python3 -m app.workflows.company_gate.discovery_gate

STAP 3: CONTACT DISCOVERY           Task: Find target contacts via Lusha
  Input:  companies table (status='qualified')
  Search: Priority job titles (CDO → VP → Head → Director)
  Enrich: LinkedIn URL, seniority level
  Output: leads table linked to signals
  Cost:   ~€0.10 per contact via Lusha API
  File:   app/workflows/contact_discovery/discovery.py
  Run:    python3 -m app.workflows.contact_discovery.discovery

STAP 4: QUALIFICATION               Task: Score leads for routing
  Input:  leads table (contact_found), signals table
  Score:  priority_score = ICP(50%) + Signal(35%) + Timing(15%)
          Timing decays exponentially: 100 × e^(-0.05 × days_old)
  Route:  Tier 1 ≥70 → signal_ready | Tier 2/3 → always signal_ready
  Output: leads.priority_score, leads.status='signal_ready'
  File:   app/workflows/lead_qualification/qualification.py
  Run:    python3 -m app.workflows.lead_qualification.qualification

STAP 5: PERSONALIZATION             Task: Generate signal-based emails
  Input:  leads table (signal_ready), signals table
  Model:  Claude 3.5 Sonnet
  Tiers:  Tier 1 (signal-focused), Tier 2 (observation), Tier 3 (website)
  QA:     Name included ✓ Word count ✓ No forbidden words ✓
  Output: emails table with subject, body, status='draft'
  File:   app/agents/personalization_agent.py
  Run:    python3 -m app.agents.personalization_agent

STAP 6: ORCHESTRATION               Task: Route to review or send queue
  Input:  emails table (drafts)
  Mode 1: Tier 1 score 70-84 + all Tier 2/3 → Slack for manual review
  Mode 2: Tier 1 score ≥85 → Auto-send queue (after calibration)
  Limits: Warmup (5/15/30/50), Geo quota, Bounce rate check
  Window: Tue-Thu 08:45-10:15 random per prospect TZ
  Output: emails.review_status, emails.scheduled_at, emails.status
  File:   app/agents/orchestration_agent.py
  Run:    python3 -m app.agents.orchestration_agent
"""


# ============================================================================
# 🚀 HOW TO RUN
# ============================================================================

"""
MANUAL EXECUTION
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Option A: Run single agent
  $ python3 orchestrator.py run prospecting
  $ python3 orchestrator.py run signal_discovery
  $ python3 orchestrator.py run contact_discovery
  $ python3 orchestrator.py run outreach
  $ python3 orchestrator.py run reply_handling

Option B: Run full pipeline
  $ python3 orchestrator.py
  Starts APScheduler with weekly + daily jobs


SCHEDULED EXECUTION (APScheduler)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Monday 06:30 (local timezone):
  - Prospecting (Lusha ICP search)

Daily:
  - 07:00 signal discovery + company detection
  - 08:00 contact discovery
  - random outreach run within send window (08:45-10:15 local)
  - 14:00 signal agent
  - 17:00 reply handling
  - 17:30 dormant scanner
  - 23:55 daily digest

(See app/core/scheduler.py for implementation)
"""


# ============================================================================
# 🎯 ICP DEFINITION
# ============================================================================

"""
Countries (weighted):
  • Netherlands (NL) — 60% quota — Primary market
  • Nordics (NO, DK, SE) — 25% quota — 8.3% each
  • DACH (DE, AT, CH) — 15% quota — 5% each

Industries:
  • Manufacturing
  • Retail / E-commerce
  • Healthcare
  • Financial Services

Company Profile:
  • Minimum 250 employees
  • Founded before 2021 (no startups)
  • Not government, non-profit, or financial advisory

Target Personas (in order):
  • Chief Data Officer (CDO)
  • Head of Analytics
  • Head of Data
  • Chief Technology Officer (CTO)
  • Chief Operating Officer (COO)
  • VP Strategy / VP Operations
  • Director of Operations
"""


# ============================================================================
# 📊 DATABASE SCHEMA
# ============================================================================

"""
TABLES
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

companies
  - domain (PK):            IKEA.com
  - name:                   IKEA
  - icp_qualified:          1 (0/1)
  - icp_score:              64 (0-100)
  - status:                 new | qualified | paused | archive
  - signal_count:           Number of signals detected
  - total_contacts_sent:    Cumulative email count
  - last_contacted_at:      ISO datetime

signals
  - id (PK):                Auto
  - company_id (FK):        Ref to companies
  - signal_type:            funding_round | hiring_spike | etc.
  - signal_score:           100 (quality of signal)
  - signal_hash (UNIQUE):   MD5(domain|type|date) for dedup
  - status:                 new | used | expired
  - signal_date:            When signal occurred

leads
  - id (PK):                Auto
  - company_id (FK):        Ref to companies
  - email (UNIQUE):         per@example.com
  - job_title:              Chief Technology Officer
  - priority_score:         82 (0-100 for routing)
  - signal_id (FK):         Which signal triggered this lead
  - status:                 contact_found | signal_ready | unsubscribed
  - duplicate_flag:         1 if duplicate across 30 days

emails
  - id (PK):                Auto
  - lead_id (FK):           Ref to leads
  - signal_id (FK):         Which signal was referenced
  - subject:                Email subject
  - body_text:              Email body
  - review_status:          pending | pending_slack_review | auto_approved | auto_sent
  - status:                 draft | queued | sent | bounced
  - scheduled_at:           ISO datetime (when to send)
  - sent_at:                ISO datetime (when sent)
  - slack_ts:               Slack message timestamp (for review thread)

events
  - event_type:             open | click | bounce | reply | unsubscribe
  - email_id (FK):          Which email triggered event
  - occurred_at:            Timestamp

replies
  - raw_body:               Inbound email text
  - classification:         Interested | Not interested | Question | Out of office
  - sentiment:              Positive | Neutral | Negative

unsubscribe_log
  - token:                  Unique token for compliance
  - method:                 Link click | Email reply | API
"""


# ============================================================================
# ⚙️ KEY CONFIGURATION
# ============================================================================

"""
File: config.py

AUTO_SEND_THRESHOLD = 0
  • 0   = Always manual review (Mode 1)
  • 85+ = Auto-send for Tier 1 ≥85 score (Mode 2)

WARMUP_SCHEDULE = {1: 5, 2: 15, 3: 30, 4: 50}
  • Week 1: Max 5 emails/day
  • Week 2: Max 15 emails/day
  • Week 3: Max 30 emails/day
  • Week 4+: Max 50 emails/day

GEO_DISTRIBUTION = {"NL": 0.60, "NO": 0.083, ...}
  • Geographic quota allocation per day

SEND_WINDOW_START = "08:45"
SEND_WINDOW_END = "10:15"
  • Random send time in prospect's local timezone

PREFERRED_SEND_DAYS = [1, 2, 3]
  • 0=Mon, 1=Tue, 2=Wed, 3=Thu, 4=Fri
  • No Monday or Friday (tests show lower engagement)

COMPANY_CONTACT_LIMIT = 2
  • Max 2 active leads per company per 30 days

DAILY_BUDGET_EUR = 3.00
  • Stop all API calls if budget exceeded

LUSHA_DAILY_CAP = 15
  • Max 15 contact lookups per day
"""


# ============================================================================
# 🔗 API INTEGRATIONS
# ============================================================================

"""
Required (for full functionality):
  • ANTHROPIC_API_KEY       - Claude email generation
  • LUSHA_API_KEY           - Contact discovery
  • SLACK_WEBHOOK_URL       - Review notifications

Optional (for enrichment):
  • CRUNCHBASE_API_KEY      - Funding signals
  • FIRECRAWL_API_KEY       - Website scraping

Email sending:
  • EMAIL_SENDER_ADDRESS    - Gmail/Outlook address
  • EMAIL_SENDER_PASSWORD   - App password (not Gmail password)

Cost tracking:
  • Anthropic: ~$0.01 per email (3.5 Sonnet)
  • Lusha: ~$0.10 per contact lookup
  • Total: ~€0.12-0.15 per prospect end-to-end
"""


# ============================================================================
# 📈 METRICS & MONITORING
# ============================================================================

"""
Daily Dashboard Shows:
  • Signals detected (Tier 1/2/3 split)
  • Companies qualified (ICP pass rate)
  • Leads found (via Lusha)
  • Emails generated + quality checks
  • Emails sent + bounce rate
  • Engagement (opens, clicks, replies)
  • Cost tracking (daily spend vs budget)

Weekly Review:
  • Reply classification (interested vs not)
  • Prospect engagement patterns
  • Signal correlation with response rates
  • Cost per lead vs cost per reply
  • Warmup graduation readiness

(See monitoring/dashboard.py)
"""


# ============================================================================
# 🛠️ TROUBLESHOOTING
# ============================================================================

"""
"No signals detected"
  → Check Google News RSS feed and LinkedIn Jobs sources are reachable
  → Check company universe has populated (run Stap 0)
  → Try manual signal insertion for testing

"Lusha returns 0 contacts"
  → API key not configured or missing credits
  → Try test_contact_discovery.py
  → Create test lead manually

"Email generation fails"
  → ANTHROPIC_API_KEY not set
  → Claude API quota exceeded
  → Check Internet connection

"Slack review not working"
  → SLACK_WEBHOOK_URL not configured
  → Workspace doesn't have incoming webhooks permission
  → Check webhook URL format correct

"Send window calculation wrong"
  → leads.country must be populated (should be from company)
  → Timezone name must be valid (check _get_time_zone mapping)

"Bounce rate too high"
  → Check email content for spam triggers
  → Verify sender reputation with ISP
  → Reduce daily volume (warmup schedule)
"""


print(__doc__)
