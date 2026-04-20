# SalesAgent V4 - Audit Rapport + Fix Plan

**Datum:** 30 maart 2026  
**Scope:** volledige codebase-audit, pipeline-integratiecheck, end-to-end test, emailkwaliteit, database-integriteit, configuratie, ongebruikte scripts, verbeterplan.

---

## Update uitvoering (30 maart 2026, ronde 2)

Volgende fixes uit het plan zijn inmiddels doorgevoerd:

- ✅ `outreach` draait nu met automatische pre-step `contact_discovery` als er pending werk is.
- ✅ Signal lifecycle geactiveerd in code: `new -> linked -> used` (incl. `used_in_email_id`).
- ✅ `email_sender` compose-fix: signature + unsubscribe footer + tracking pixel blijven allemaal behouden.
- ✅ Unsubscribe-flow gecentraliseerd via `UnsubscribeHandler` voor hard bounces en unsubscribe replies.
- ✅ Scheduler uitgebreid met:
  - `contact_discovery_daily` (08:00)
  - `signal_agent_daily` (14:00)
  - `dormant_scanner_daily` (17:30)
  - `daily_digest_daily` (23:55)
- ✅ `signal_agent` hard-bounce pad gerepareerd (geen kapotte DB-call meer zonder token).
- ✅ ICP single source verder doorgetrokken in `company_detection.py` en `qualification_agent.py` (config-gedreven).
- ✅ Timing parser in `qualification_agent` gefixt voor RSS/RFC-datums zoals `Thu, 20 Nov 2025 08:00:00 GMT`.
- ✅ `requirements.txt` opgeschoond: `firecrawl` verwijderd.
- ✅ Legacy scripts verwijderd:
  - `show_emails.py`
  - `view_emails.py`
  - `dry_run_data.py`
  - `insert_test_leads.py`
- ✅ README en DOCUMENTATION deels gesynchroniseerd met actuele runtime-flow.
- ✅ `test_pipeline.py` omgezet van stubs naar werkende offline integratietests (8 tests, mocks).
- ✅ Statuslabel-harmonisatie doorgevoerd:
  - send-flow zet `auto_approved -> auto_sent` bij succesvolle verzending
  - historische sent records worden genormaliseerd in orchestrator startup
  - digest telt zowel legacy als nieuwe labels correct
- ✅ Preflight checks toegevoegd aan orchestrator (`python3 orchestrator.py preflight`).
- ✅ Basis error-taxonomie toegevoegd voor Lusha request errors (network/auth/rate-limit/http/timeout) in prospecting/contact discovery.
- ✅ Stage-level observability verbeterd: orchestrator logt nu in/out deltas + duur per handmatige stage-run.
- ✅ Mode 1 pilot assets toegevoegd:
  - `MODE1_PILOT_RUNBOOK.md`
  - `monitoring/pilot_kpi_report.py`

Nog open uit plan (niet afgerond):

- ⚠️ Verdere metrics-verdieping in dashboard (visuele funnel/drop-off per stage) is nog niet volledig.

---

## 1) Codebase audit

### Bestandstatus (Python-bestanden)

- ✅ `app/__init__.py`
- ✅ `app/agents/__init__.py`
- ✅ `app/core/__init__.py`
- ✅ `app/modules/__init__.py`
- ✅ `app/pipeline/__init__.py`
- ✅ `mailing/__init__.py`
- ✅ `monitoring/__init__.py`
- ✅ `config.py`
- ✅ `orchestrator.py`
- ✅ `app/core/database.py`
- ⚠️ `app/core/scheduler.py` (logica actief, maar runtime blokkeert door ontbrekende `apscheduler` in huidige env)
- 🗑️ legacy CSV universe import route (vervangen door `app/pipeline_v2/prospecting/flow.py`)
- ✅ `app/pipeline/prospecting.py`
- ✅ `app/pipeline/signal_discovery.py`
- ✅ `app/pipeline/company_detection.py`
- ✅ `app/pipeline/contact_discovery.py`
- ✅ `app/pipeline/qualification_agent.py`
- ✅ `app/agents/personalization_agent.py`
- ✅ `app/agents/orchestration_agent.py`
- ✅ `app/agents/conversation_agent.py`
- ⚠️ `app/agents/signal_agent.py` (niet gescheduled, plus bug)
- ⚠️ `app/modules/behavior_triggers.py` (alleen via `signal_agent`, niet scheduler)
- ⚠️ `app/modules/dormant_scanner.py` (niet scheduler)
- ⚠️ `app/modules/unsubscribe_handler.py` (gedeeltelijk wired)
- ✅ `mailing/generate_outreach.py`
- ✅ `mailing/email_sender.py`
- ✅ `mailing/tracking_utils.py`
- ✅ `monitoring/cost_tracker.py`
- ⚠️ `monitoring/daily_digest.py` (manual script)
- ✅ `monitoring/dashboard.py`
- ⚠️ `monitoring/health_check.py` (manual script)
- ⚠️ `dry_run_data.py` (utility script, niet pipeline)
- ⚠️ `insert_test_leads.py` (utility script, niet pipeline)
- 🗑️ `show_emails.py` (los hulpmiddel, niet aangeroepen)
- 🗑️ `view_emails.py` (los hulpmiddel, niet aangeroepen)
- ⚠️ `test_email_sender.py` (ad-hoc testscript)
- ⚠️ `test_lusha.py` (ad-hoc testscript)
- ⚠️ `test_orchestration.py` (ad-hoc testscript)
- ❌ `test_pipeline.py` (NotImplemented stubs)

### Imports / stubs / conflicten

- ❌ Scheduler import faalt door missende dependency: `ModuleNotFoundError: apscheduler`.
- ⚠️ Meerdere unused imports/variabelen (pyflakes) in o.a. `signal_discovery`, `orchestration`, `dashboard`, `health_check`.
- ⚠️ Fragiele importstijl in orchestration via `from core.database ...` i.p.v. `app.core.database`.
- ❌ `test_pipeline.py` bevat nog `NotImplementedError` op alle testcases.
- ⚠️ Conflicterende/verouderde docstrings over oude schedules in `orchestrator.py`, `scheduler.py`, `cost_tracker.py`.
- ⚠️ ICP-logica is verspreid over config + hardcoded blokken in `company_detection.py`.

---

## 2) Pipeline integratie check

- ✅ `orchestrator.py` roept handmatige stages in logische volgorde aan.
- ⚠️ Niet alle stappen zijn in scheduler geregistreerd.
- ❌ `contact_discovery` is nog manual-only (niet als scheduled job).
- ❌ `outreach` pad roept `contact_discovery` niet aan (verwacht reeds `contact_found` leads).
- ❌ `unsubscribe_handler` wordt niet direct gebruikt vanuit `email_sender.py` of `orchestration_agent.py`.
- ⚠️ `behavior_triggers.py` wordt alleen via `signal_agent` gebruikt.
- ❌ `signal_agent` zelf is niet in scheduler opgenomen.
- ❌ `dormant_scanner.py` wordt niet in scheduler aangeroepen.

---

## 3) End-to-end test op bestaande testdata

### Uitgevoerde commando's

```bash
python3 orchestrator.py run signal_discovery
python3 orchestrator.py run contact_discovery
python3 orchestrator.py run outreach
```

### Waarnemingen

- `signal_discovery`:
  - Tier 1 nieuw: 0
  - Tier 2 nieuw: 0
  - Tier 3 nieuw: 0
  - Company detection verwerkte 100 signals
- `contact_discovery`:
  - stopte direct met `Daily budget exceeded`
  - companies processed: 1
  - contacts found: 0
- `outreach`:
  - qualification processed: 0
  - personalization generated: 0
  - orchestration/send: niets te verwerken

### Lead drop-off

- Voor/na runs bleef:
  - `leads.universe = 50`
  - `leads.signal_ready = 5`
  - `leads.contact_found = 0`
- Hoofdreden: budget guardrail blokkeert contact discovery.

### Voorbeeld gegenereerde email (uit DB)

- Subject: `Quick idea for Allianz Technology`
- Body bevat signaalopening + pitch + sign-off (`Best, Bart`)
- Status: `draft / pending_slack_review`

---

## 4) Email kwaliteit beoordeling

### 3 testmails gegenereerd (Tier 1/2/3)

#### Tier 1 (NL)

```text
Subject: Quick idea for Nexora

Hi Sanne,

I noticed Nexora appointed a new CTO focused on data platform modernization..
We help companies like Nexora build and implement data platforms that actually work in production — not just strategy, but hands-on execution and delivery.

Open to a focused 15-minute call next week?
```

#### Tier 2 (DE)

```text
Subject: Quick idea for FabrikOne

Hi Lukas,

I noticed ICP fit due to size and sector..
We help companies like FabrikOne build and implement data platforms that actually work in production — not just strategy, but hands-on execution and delivery.

Open to a focused 15-minute call next week?
```

#### Tier 3 (SE)

```text
Subject: Quick idea for NordRetail

Hi Anna,

I noticed Website indicates expansion of digital self-service experiences..
We help companies like NordRetail build and implement data platforms that actually work in production — not just strategy, but hands-on execution and delivery.

Open to a focused 15-minute call next week?
```

### Beoordeling

- ❌ NL-case was Engels (taallogica niet betrouwbaar in output).
- ⚠️ Pitch is aanwezig maar vrij generiek over tiers.
- ✅ Geen sign-off in deze 3 testmails.
- ⚠️ In send-layer gaat signature verloren zodra tracking pixel wordt toegevoegd (overschrijflogica).

---

## 5) Database integriteit check

- ❌ `signal_ready` leads zonder email: **1**
- ⚠️ `pending_slack_review` emails: **1** (ongeveer 1.3 uur wachtend, >24 uur: 0)
- ⚠️ signalen zonder gekoppelde lead: **575**
- ✅ companies 45+ dagen zonder contact en nog niet paused: **0** in huidige testdata

### `python3 orchestrator.py status` (samenvatting)

- companies: `qualified 50`
- signals: `new 580`
- leads: `universe 50`, `signal_ready 5`
- emails: `rejected 3`, `draft 1`, `sent 1`
- review: `rejected 3`, `pending_slack_review 1`, `approved 1`

---

## 6) Configuratie check

- ✅ `TEST_MODE=True`
- ✅ `TEST_RECIPIENT_EMAIL` ingevuld
- ✅ keys aanwezig voor Lusha / Anthropic / Gmail / Slack (presence check)
- ⚠️ ICP:
  - `config.py` is bron
  - `prospecting.py` leest config, maar gebruikt niet alle ICP-filters in search payload
  - `pipeline_v2/prospecting/flow.py` is de huidige route voor universe-opbouw
  - `company_detection.py` gebruikt hardcoded `ICP_CONFIG` (drift-risico)

---

## 7) Ongebruikte scripts

Niet aangeroepen vanuit orchestrator/scheduler:

- `dry_run_data.py`
- `insert_test_leads.py`
- `show_emails.py`
- `view_emails.py`
- `test_email_sender.py`
- `test_lusha.py`
- `test_orchestration.py`
- `test_pipeline.py` (stubbed)

Veilig te verwijderen (als ze niet handmatig nodig zijn):

- `show_emails.py`
- `view_emails.py`
- `dry_run_data.py`
- `insert_test_leads.py`
- stale `__pycache__` bestanden

---

## 8) Eerlijke conclusie

### Wat nu kapot / incompleet is

- ❌ Scheduler draait niet in huidige omgeving (`apscheduler` ontbreekt runtime).
- ❌ `contact_discovery` is niet geautomatiseerd in dagelijkse flow.
- ❌ Daily budget is overschreden en blokkeert contact discovery.
- ❌ Onjuiste state bestaat: `signal_ready` zonder email.
- ❌ End-to-end test suite is niet geïmplementeerd (`test_pipeline.py`).

### Wat werkt maar suboptimaal is

- ⚠️ ICP-definitie staat op meerdere plekken.
- ⚠️ Email output is vaak generiek.
- ⚠️ Signature/tracking compositie in sender is foutgevoelig.
- ⚠️ Veel signals blijven hangen als `new`.
- ⚠️ Unsubscribe-flow is niet centraal afgedwongen.

### Wat ontbreekt voor productie-waardige eerste run

- 🔧 Werkende scheduler setup + startup healthcheck.
- 🔧 Volledige automatische keten met contact discovery.
- 🔧 Data guards op lead/email status transitions.
- 🔧 Werkende testset (unit/integratie/e2e).
- 🔧 Opschoning dependency- en docs-drift.

---

# Fix plan (geprioriteerd)

## P0 - Direct blokkades oplossen (vandaag)

1. **Scheduler runtime fix**
- Actie: omgeving corrigeren zodat `apscheduler` importeerbaar is.
- Waarom: zonder scheduler geen 24/7 pipeline.
- Acceptatie: `python3 orchestrator.py` start zonder `Scheduler unavailable`.

2. **Automatiseer contact discovery**
- Actie: voeg `contact_discovery` toe als scheduled job of neem het op in outreach-sequentie.
- Waarom: zonder dit blijven leads in `universe`/`signal_ready` hangen.
- Acceptatie: na daily run worden nieuwe `contact_found` leads zichtbaar.

3. **Budget gate reset + guard verbeteren**
- Actie: fix budgetstate (`api_usage` reset voor testdag) en voeg duidelijker budget logging toe.
- Waarom: huidige flow stopt direct op budget.
- Acceptatie: `orchestrator.py run contact_discovery` verwerkt >0 bedrijven bij geldige key.

4. **State guard: geen `signal_ready` zonder email**
- Actie: afdwingen in qualification of database helper.
- Waarom: foutieve state breekt downstream logic.
- Acceptatie: query `signal_ready without email` geeft 0.

## P1 - Kritieke kwaliteit/integriteit (kort daarna)

5. **Outreach flow robuust maken**
- Actie: zorg dat outreach pad optioneel eerst `contact_discovery` triggert als needed.
- Acceptatie: handmatige `run outreach` kan end-to-end van signal -> email.

6. **Signal lifecycle opruimen**
- Actie: definieer transities (`new -> linked/used/rejected`) en implementeer updates.
- Acceptatie: ratio `signals without linked lead` daalt structureel.

7. **Email sender compositiefix**
- Actie: signature + tracking pixel altijd beiden opnemen.
- Acceptatie: verzonden email bevat zowel signature als pixel.

8. **Unsubscribe centraliseren**
- Actie: laat bounce/reply unsubscribe via `UnsubscribeHandler` lopen.
- Acceptatie: uniforme logging in `unsubscribe_log` + consistente status updates.

## P2 - Consistentie en maintainability

9. **ICP single source of truth**
- Actie: haal hardcoded ICP uit `company_detection.py`; gebruik config constants.
- Acceptatie: ICP wijzigt op 1 plek (`config.py`) en werkt overal door.

10. **Dependency cleanup**
- Actie: verwijder ongebruikte packages (`firecrawl`, etc.) uit `requirements.txt`.
- Acceptatie: requirements bevat alleen daadwerkelijk gebruikte deps.

11. **Docstring/documentatie sync**
- Actie: update oude schedule/Crunchbase/Firecrawl verwijzingen in codecomments en docs.
- Acceptatie: geen inhoudelijke mismatch tussen runtime en documentatie.

12. **Test suite echt maken**
- Actie: implementeer `test_pipeline.py` met werkende tests + mocks.
- Acceptatie: tests draaien groen in CI/local.

## P3 - Productie readiness hardening

13. **Observability**
- Actie: voeg stage-level metrics toe (in/out/drop-off reason) per run.
- Acceptatie: dashboard toont funnel per stage.

14. **Retry/backoff + error taxonomie**
- Actie: standaardiseer API-fouten, retries, en dead-letter situaties.
- Acceptatie: minder stille uitval, duidelijke reden per skipped lead.

15. **Preflight checks**
- Actie: voeg startup checks toe voor env vars, DB schema, scheduler deps, SMTP.
- Acceptatie: pipeline start niet zonder minimale vereisten.

---

## Aanbevolen uitvoervolgorde (praktisch)

1. P0.1 Scheduler fix  
2. P0.2 Contact discovery in schedule  
3. P0.3 Budget reset/guard  
4. P0.4 State guard email verplicht  
5. P1.5 Outreach chain robuust  
6. P1.6 Signal lifecycle  
7. P1.7 + P1.8 Email/unsubscribe integriteit  
8. P2 + P3 cleanup/hardening
