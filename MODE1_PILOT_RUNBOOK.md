# Mode 1 Pilot Runbook (Live Outreach)

Dit runbook is voor een gecontroleerde eerste live pilot met **manual review**.

## Doel

- Valideren dat de live keten stabiel draait (van signal -> contact -> draft -> send -> reply).
- Deliverability valideren met laag volume.
- Kwaliteit van outreach valideren voordat auto-send overwogen wordt.

## Huidige status (31 maart 2026)

- `AUTO_SEND_THRESHOLD = 0` (dus manual review / Mode 1).
- Scheduler + pipeline tests zijn groen.
- Je staat nu nog in `TEST_MODE` (alle mail redirect naar test recipient).

## Fase 0: Go-live voorbereiding (1x)

1. Maak `.env` live-ready:
- Zet `TEST_MODE=false`.
- Laat `TEST_RECIPIENT_EMAIL` staan (niet gebruikt als TEST_MODE=false).
- Controleer keys: `LUSHA_API_KEY`, `ANTHROPIC_API_KEY`, `EMAIL_SENDER_ADDRESS`, `EMAIL_SENDER_PASSWORD`, `SLACK_WEBHOOK_URL`.

2. Run technische checks:
```bash
python3 orchestrator.py preflight
python3 test_pipeline.py
python3 orchestrator.py status
```

3. Zet budget conservatief voor pilot:
- Laat voorlopig dagbudget laag (huidig €5 is prima).
- Houd volume laag: 5-15 sends/dag.

## Fase 1: Dagelijkse pilot routine (2-5 dagen)

Gebruik dagelijks deze volgorde:

```bash
python3 orchestrator.py run signal_discovery
python3 orchestrator.py run contact_discovery
python3 orchestrator.py run outreach
python3 orchestrator.py run reply_handling
python3 orchestrator.py run signal_agent
python3 orchestrator.py run dormant_scanner
```

Daarna:

```bash
python3 monitoring/pilot_kpi_report.py
python3 orchestrator.py status
```

En in dashboard (`http://127.0.0.1:8080`):
- pending review drafts nalopen
- goedkeuren/afkeuren
- copykwaliteit checken

## KPI’s en beslisregels

### Dagelijks monitoren

- `contacts_found` (nieuw gevonden contacten)
- `draft_emails` (nieuw gegenereerd)
- `emails_sent` (verstuurd)
- `bounce_rate_7d`
- `replies_today`
- `interested_today`

### Go/No-Go voor opschalen

**GO (opschalen naar volgende daglimiet) als 2 opeenvolgende dagen:**
- `bounce_rate_7d < 3%`
- geen harde technische fouten in critical stages
- >0 valide drafts en normale handmatige reviewflow

**HOLD (zelfde volume) als:**
- `bounce_rate_7d` tussen `3%` en `5%`
- te weinig coverage (veel `no_contact_found` / `no_email`)

**NO-GO (pauzeren) als:**
- `bounce_rate_7d >= 5%`
- herhaalde SMTP/API fouten
- duidelijke kwaliteitsproblemen in copy/relevance

## Pilot volume voorstel

- Dag 1: max 5 verzonden
- Dag 2: max 10 verzonden
- Dag 3-5: max 15 verzonden

Pas opschalen bij GO-criteria.

## Incident/rollback procedure

1. Direct pauzeren:
- Stop handmatige approvals in dashboard.
- Zet eventueel queue stil:
```sql
UPDATE emails SET status='paused', updated_at=datetime('now') WHERE status='queued';
```

2. Veilig terug naar testmodus:
- Zet `TEST_MODE=true` in `.env`.
- Herstart orchestrator.

3. Herstel/diagnose:
```bash
python3 orchestrator.py preflight
python3 monitoring/health_check.py
python3 monitoring/pilot_kpi_report.py
```

## Exit criteria pilot

Pilot is geslaagd wanneer je minimaal 2-5 dagen stabiele run hebt met:
- lage bounce rate
- consistente lead-to-draft flow
- bruikbare reply-kwaliteit
- geen kritieke runtime issues

Daarna kun je beslissen over:
- langere Mode 1 calibratie
- of geleidelijke introductie van auto-send voor alleen Tier 1 top-score
