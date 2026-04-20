# SalesAgent V4 — Statusdocument

**Datum:** 14 april 2026  
**Opgesteld door:** Senior Software Architect (AI-analyse)  
**Doel:** Interne statuscheck — eerlijk, grondig, niet voor externe communicatie

---

## Sectie 1 — Projectoverzicht & huidige status

SalesAgent V4 is een B2B outbound sales automation pipeline voor AnalytixPower. Het systeem detecteert externe koopsignalen (vacatures, leiderschapswisselingen, overnames) via Google News RSS, kwalificeert bedrijven op basis van een ICP-definitie, verrijkt pas daarna contactgegevens via Lusha, genereert gepersonaliseerde emails via Claude Sonnet 4, en stuurt ze pas ná menselijke goedkeuring via Slack of het webdashboard.

De pipeline heeft 11 fasen, van prospecting tot dormant scanning. De core flow (signaal → contact → email draft → Slack review) is functioneel en getest. De meest kritische bugs uit de auditrondes van 30 maart 2026 zijn opgelost: signal lifecycle (`new → linked → used`), email compose-flow, unsubscribe-centralisatie, timing parser, statuslabel-harmonisatie, en scheduler-registratie van alle dagelijkse jobs.

**Is het systeem productieklaar?** Nee — het is gereed voor een gecontroleerde pilot (Mode 1, manuele review), maar nog niet voor volledig autonome werking. De volgende zaken staan nog tussen nu en productiestatus:

1. **Reply handling is uitgeschakeld** — `ConversationAgent` is volledig geïmplementeerd maar niet geregistreerd in de scheduler. De lifecycle-loop is niet gesloten.
2. **Dashboard heeft geen authenticatie** — het is bereikbaar op `localhost:8080` zonder wachtwoord, `DASHBOARD_PASSWORD` wordt niet afgedwongen.
3. **APScheduler gebruikt in-memory job store** — jobs gaan verloren bij een crash. Als het proces herstart tussen 00:05 (random window registratie) en de uitvoeringstijd, wordt de dag overgeslagen.
4. **SQLite heeft geen WAL-mode** — bij gelijktijdige writes vanuit meerdere APScheduler workers is lock contention een reëel risico.
5. **Dead-letter queue ontbreekt** — als Claude generatie na 2 retries faalt, blijft de lead hangen in `signal_ready` zonder actieve recovery.

---

## Sectie 2 — Architectuur snapshot

### Pipeline overzicht

| # | Stap | Bestand / Klasse | Input status | Output status | Status |
|---|------|-----------------|--------------|---------------|--------|
| 1 | **Prospecting** (wekelijks ma 06:30) | `app/pipeline_v2/prospecting/flow.py` | — | `companies` (new) + `prospecting_backlog` | ✅ Volledig |
| 2 | **Signal Discovery** (dagelijks 07:00) | `app/workflows/signal_discovery/discovery.py` · `SignalDiscoveryAgent` | `companies` (icp_qualified=1) | `signals` (new) | ✅ Volledig |
| 3 | **Company Gate** (dagelijks 07:00, onderdeel stap 2) | `app/workflows/company_gate/discovery_gate.py` | `signals` (new) | `companies` (qualified) of `signals` (rejected) | ✅ Volledig |
| 4 | **Contact Discovery** (dagelijks 08:00) | `app/workflows/contact_discovery/discovery.py` · `ContactDiscoveryAgent` | `companies` (qualified) | `leads` (contact_found) | ✅ Volledig |
| 5 | **Qualification** (dagelijks 08:45–10:15) | `app/workflows/lead_qualification/qualification.py` · `QualificationAgent` | `leads` (contact_found) | `leads` (signal_ready) of `leads` (dormant) | ✅ Volledig |
| 6 | **Personalization** (dagelijks 08:45–10:15) | `app/agents/personalization_agent.py` · `PersonalizationAgent` | `leads` (signal_ready) | `emails` (draft) | ✅ Volledig |
| 7 | **Orchestration / Review** (dagelijks 08:45–10:15) | `app/agents/orchestration_agent.py` · `OrchestrationAgent` | `emails` (draft) | Slack notificatie + `emails` (pending_review) | ✅ Volledig (Mode 1) |
| 8 | **Sending** (dagelijks 08:45–10:15) | `app/workflows/email_sending/sender.py` | `emails` (approved/queued) | `emails` (sent) + `events` | ✅ Volledig |
| 9 | **Engagement Tracking** (dagelijks 14:00) | `app/agents/signal_agent.py` · `SignalAgent` | `events` (open/click/bounce) | `emails` (draft, follow-up) + leadstatuswijzigingen | ✅ Volledig |
| 10 | **Dormant Scanner** (dagelijks 17:30) | `app/modules/dormant_scanner.py` · `DormantScanner` | `companies`, `leads` | status: paused / archived / contact_found | ✅ Volledig |
| 11 | **Daily Digest** (dagelijks 23:55) | `monitoring/daily_digest.py` | Alle tabellen | Slack bericht | ✅ Volledig |
| — | **Reply Handling** (uitgeschakeld) | `app/agents/conversation_agent.py` · `ConversationAgent` | Gmail IMAP | `replies` + leadstatuswijzigingen | ❌ Geïmplementeerd, niet geregistreerd |

### State machine: Companies

```
new
 └─→ qualified (post-signal gate: land + industrie + medewerkers OK)
      ├─→ paused   (45+ dagen geen contact)
      └─→ archived (handmatig / end-of-life)
```

### State machine: Signals

```
new (gedetecteerd via RSS of fallback)
 ├─→ linked    (gekoppeld aan lead)
 │    ├─→ reserved  (draft wordt aangemaakt, tijdelijke hold van max 24h)
 │    │    ├─→ used      (verzonden in email — eindstatus)
 │    │    │    └─→ expired (max leeftijd bereikt)
 │    │    └─→ released  (draft afgebroken, terug naar linked)
 │    └─→ expired   (te oud zonder gebruik)
 ├─→ rejected  (gate gefaald: land / industrie / limiet)
 └─→ expired   (max leeftijd zonder gebruik)
```

### State machine: Leads

```
contact_found (Lusha discovery)
 ├─→ signal_ready    (gekwalificeerd, score ≥ 70 of Tier 2/3)
 │    ├─→ draft_created    (email wordt gegenereerd)
 │    │    ├─→ pending_review  (wacht op menselijke goedkeuring)
 │    │    │    ├─→ approved
 │    │    │    │    ├─→ emailed / sent  (e-mail verstuurd)
 │    │    │    │    │    ├─→ in_conversation  (geopend, likely interested)
 │    │    │    │    │    │    ├─→ interested       (positieve reply)
 │    │    │    │    │    │    ├─→ not_now          (herplan +90 / +180 dagen)
 │    │    │    │    │    │    ├─→ wrong_person      (herstart contact_found)
 │    │    │    │    │    │    ├─→ closed_no_reply   (7d stilte timeout)
 │    │    │    │    │    │    └─→ unsubscribed      (hard bounce / opt-out)
 │    │    │    │    │    └─→ bounced  (soft bounce, max 2x retry)
 │    │    │    └─→ rejected (human zegt nee)
 │    │    └─→ rejected (quality check gefaald na 2 retries)
 │    ├─→ dormant   (geen signaal, wacht op reactivatie)
 │    └─→ archived
 └─→ dormant / archived / unsubscribed
```

### State machine: Emails

```
draft → pending_review → approved → scheduled → queued → sent
                      └→ rejected
draft → rejected (quality check gefaald)
queued/scheduled → failed → (reset naar draft, retry)
* → cancelled (handmatige override)
* → paused (bounce rate > 5%)
```

---

## Sectie 3 — Sterke kanten

### Signal-first architectuur — kostenimplicatie is structureel geborgd

De pipeline spendeert pas Lusha-credits op het moment dat er een geldig signaal is. Stap 1 (prospecting) vult alleen de `prospecting_backlog`. Stap 4 (contact discovery) draait alleen voor bedrijven die de signal gate zijn doorgekomen. Dit betekent dat bij een droge periode — geen nieuws, geen signalen — er letterlijk nul Lusha-credits worden verbruikt. Dat is een architecturele eigenschap, niet een configuratieoptie. De budget guards in `monitoring/cost_tracker.py` (credits-based, gecheckt vóór elke API-call) versterken dit.

### State machine als single source of truth

`app/domain/state_machine.py` bevat alle geldige statusovergangen als `frozenset`-tabellen. Elke schrijfactie naar `leads.status` of `emails.status` gaat via `set_lead_status()` / `set_email_status()`, die overgangen valideren en weigeren met een `ValueError` als de transitie ongeldig is. Dit voorkomt inconsistente databasestaten bij codewijzigingen.

### Drie-tier triggersysteem

| Tier | Signaaltype | Bron | Score | Fallback trigger |
|------|-------------|------|-------|-----------------|
| 1 | hiring_spike / leadership_change / acquisition / data_vacancy | Google News RSS | 70–95 | Geen |
| 2 | icp_match | Universe, 14+ dagen | 55 | Automatisch na 14 dagen |
| 3 | website_observation | Universe, 30+ dagen | 45 | Automatisch na 30 dagen |

Tier 2/3 zorgen dat bedrijven die in de universe zitten maar geen extern signaal hebben, toch een bescheiden prioriteit krijgen. De pijplijn staat nooit volledig stil.

### Review-gate blokkeert automatisch verzenden bewust

`AUTO_SEND_THRESHOLD = 0` in `config.py:393`. Alle emails gaan naar `pending_review`. `OrchestrationAgent.run_orchestration_pipeline()` in `app/agents/orchestration_agent.py` stuurt altijd een Slack notificatie. Er bestaat geen code path die een email verstuurt zonder dat een mens `approved` heeft gezet, tenzij de drempelwaarde expliciet wordt verhoogd.

### Idempotente jobs

Alle scheduler-jobs zijn geschreven als idempotente queries. `signal_discovery` checkt op `signal_hash` (UNIQUE constraint) voor deduplicatie. `contact_discovery` respecteert `email UNIQUE` en `COMPANY_CONTACT_LIMIT`. De stale reserved signal recovery (`17:20 daily`, `app/domain/signals/recovery.py`) geeft signalen na 24h automatisch vrij als een draft is afgebroken.

### Drie-bug closed loop (audit ronde 30 maart 2026)

De auditfixes sloten drie kritische gaten in de lifecycle:

1. **Signal lifecycle**: Signals die gebruikt werden in emails kregen geen statuswijziging. Nu: `new → linked → reserved → used` met `used_in_email_id` FK.
2. **Email compose**: Tracking pixel, signature en unsubscribe-footer werden bij hersamenstelling overschreven. Nu gecentraliseerd in `mailing/email_sender.py`.
3. **Hard bounce unsubscribe**: Bounces werden gelogd in `events` maar de lead bleef actief. Nu gecentraliseerd via `UnsubscribeHandler` (`app/modules/unsubscribe_handler.py`).

---

## Sectie 4 — Zwakke kanten & technische schuld

### 4a. Architecturele zwaktes

**APScheduler in-memory job store**
`app/core/scheduler.py` gebruikt de standaard in-memory store. Bij een crash of herstart van het proces tussen 00:05 (random outreach window registratie) en de uitvoertijd (08:45–10:15) wordt de dag overgeslagen zonder enige waarschuwing. In productie is dit een stille failure.

**SQLite zonder WAL-mode**
`app/core/database.py` configureert geen `PRAGMA journal_mode=WAL`. APScheduler draait met meerdere workers die gelijktijdig schrijven naar dezelfde database. SQLite's standaard journal mode blokkeert bij gelijktijdige writes. Dit kan leiden tot `database is locked` errors onder normale dagelijkse load, zeker als het dagelijkse send window en de signal discovery tegelijk lopen.

**Twee lead-statussen voor "verzonden" — `emailed` en `sent`**
Beide statussen zijn gedefinieerd in `app/domain/state_machine.py` en bestaan naast elkaar in alle queries. De functie `repair_signal_ready_with_sent_email()` in `app/domain/leads/repair.py:53` is nodig juist omdat dit onderscheid incidenteel tot slipper-leads leidt. Er is geen documentatie over wanneer `emailed` vs. `sent` gebruikt moet worden. Dit is een open ontwerpbeslissing die bij elke nieuwe lead-query opnieuw handmatig moet worden geadresseerd.

**ConversationAgent is volledig geïmplementeerd maar nooit geregistreerd**
`app/agents/conversation_agent.py` bevat Gmail IMAP, reply classificatie (7 buckets), sentiment analyse en lead status updates. Het is gedocumenteerd als "Phase 1: disabled". Maar er is geen expliciete code path die verhindert dat leads in `in_conversation` terechtkomen (via handmatige actions of edge cases) terwijl de agent niet actief is. Die leads kunnen dan dubbel worden aangeschreven.

### 4b. Implementatiegaten

**LinkedIn Jobs stub**
`app/workflows/signal_discovery/discovery.py` bevat een `scan_linkedin_jobs()` methode die letterlijk `return 0` uitvoert. Geen foutmelding, geen TODO-marker, geen comment waarom het een no-op is. Dit is verwarrend voor iedereen die de code leest.

**Dashboard authenticatie niet afgedwongen**
`monitoring/dashboard.py` leest `DASHBOARD_PASSWORD` uit config maar past het nergens toe als sessie-middleware of HTTP Basic Auth. De standaardwaarde is `"dev_default_change_in_prod"`. In productie is het dashboard volledig open.

**Dead-letter queue ontbreekt voor Claude failures**
Als `PersonalizationAgent` na 2 retries geen geldige email genereert, wordt de lead gemarkeerd als `manual_review` in de database. Er is geen actieve queue, geen herpoging na een uur, geen Slack alert. Die leads blijven stil hangen totdat iemand de database inspecteert.

**Bounce DSN detectie is incompleet**
Harde bounces worden gedetecteerd via Gmail IMAP reply parsing (`mailing/email_sender.py`). SMTP 5xx delivery failures die door Gmail zelf worden afgeleverd als DSN-bericht worden niet systematisch geclassificeerd. Als Gmail een bounce stuurt naar de inbox in een niet-herkend formaat, wordt het genegeerd.

**Follow-up sequentie is half-handmatig**
`app/modules/time_based_followup_engine.py` genereert follow-ups op basis van 4d/9d/21d stilte. Maar de maximumlimiet (`BEHAVIOR_CONFIG["max_follow_ups_per_sequence"] = 3`) wordt niet consistent gecontroleerd in alle code paths. `app/agents/signal_agent.py` heeft een aparte check, maar `time_based_followup_engine.py` vertrouwt op de aanroeper.

### 4c. Datakwaliteit & externe afhankelijkheden

**Lusha coverage is niet gevalideerd**
Voor DACH en Nordics (DE, AT, CH, NO, DK, SE) is de Lusha contact coverage onbekend. De pipeline alloceert 40% van de dagelijkse email quota voor DACH + Nordics, maar als Lusha voor die regio's weinig contacten heeft, wordt die quota nooit gevuld. Er is geen diagnostische rapportage over Lusha coverage per regio.

**Google News RSS is fragiel**
`app/integrations/news/google_news_rss.py` parst RSS-feeds voor bedrijfsnamen. De kwaliteit van matches hangt af van bedrijfsalias matching (`app/domain/signals/company_aliases.py`). Bedrijven met generieke namen (bijv. "ING", "Philips") kunnen teveel false positives genereren; kleine/minder bekende bedrijven worden structureel gemist omdat Google News er niet over schrijft. Er is geen precisie/recall meting.

**Website cache heeft geen event-based invalidatie**
`app/domain/companies/website_summary.py` cached website-inhoud met een TTL van 90 dagen. Een bedrijf dat een rebrand, overname of nieuwe CDO-pagina lanceert, zal 90 dagen lang op de oude data worden geclassificeerd. Er is geen trigger voor hervalidatie bij een nieuw signaal.

**Lusha totaalbudget van 1.000 credits is snel op**
Op maximale dagelijkse rate (70 enriches × 6 credits + 30 searches × 1 credit = 450 credits/dag) is het totaalbudget in ruim 2 dagen verbruikt. In de praktijk zijn de caps lager, maar het totaalbudget zou op basis van pilots ook geschaald moeten worden of moeten worden vervangen door een maandelijks limiet.

### 4d. Testbaarheid & observability

**Geen gestructureerde logging (JSON)**
`orchestrator.py` configureert plain text logging naar `logs/orchestrator.log`. In productie is dit moeilijk te doorzoeken. Geen correlatie-IDs (lead_id, signal_id, company_id) worden systematisch in elk log-statement meegenomen.

**Geen gecentraliseerde error aggregatie**
Er is geen Sentry, Datadog, of vergelijkbaar. Als een job dagelijks stil faalt, verschijnt het alleen in het log-bestand. De daily digest rapporteert aantallen maar niet specifieke errors of gefailde leads.

**SQLite is moeilijk te inspecteren in productie**
Er zijn CLI-commando's beschikbaar (`python orchestrator.py status`), maar er is geen query-interface voor ad-hoc debugging. Het Flask-dashboard toont beperkte data. Directe SQLite-toegang vereist een shell.

**Tests dekken de kritieke pad niet end-to-end**
De 15+ testbestanden dekken individuele componenten goed (state machine, signal recovery, contact discovery). Maar er is geen geautomatiseerde end-to-end test die de volledige flow van signaal tot verzonden email valideert met echte API-responses (eventueel met gecachte fixtures).

### 4e. Open beslissingen

| Beslissing | Status | Impact |
|-----------|--------|--------|
| `emailed` vs. `sent` lead status: zijn dit synoniemen of semantisch verschillend? | ⚠️ Open | Alle queries die op lead-status filteren moeten beide afvangen |
| Wanneer wordt `ConversationAgent` geregistreerd? | ⚠️ Open | Blokkeert het sluiten van de reply-lifecycle loop |
| `AUTO_SEND_THRESHOLD` verhogen naar 85+ na pilot-kalibratie: wanneer? | ⚠️ Open | Bepaalt wanneer Mode 2 actief wordt |
| Dashboard authenticatie: sessie-middleware of HTTP Basic Auth? | ⚠️ Open | Beveiligingsrisico in productie |
| APScheduler persistente job store: SQLAlchemy of Redis? | ⚠️ Open | Blokkeert betrouwbare productie-werking |
| Lusha totaalbudget: verander naar maandelijks limiet in plaats van project-totaal? | ⚠️ Open | Huidige instelling is te laag voor een serieuze pilot |

---

## Sectie 5 — Wat mag weg

| Bestand / Component | Reden |
|---------------------|-------|
| `app/pipeline/` (hele map, V1 pipeline) | Vervangen door `app/pipeline_v2/` en `app/workflows/`. Controleer of er nog imports zijn. |
| `app/workflows/signal_discovery/discovery.py` → `scan_linkedin_jobs()` | Returns `0`, geen implementatie, geen waarde. Verwijder de methode of markeer expliciet als `NotImplemented`. |
| `monitoring/dashboard.py` → `DASHBOARD_PASSWORD` referentie | Dode configuratie; het wachtwoord wordt nergens afgedwongen. Verwijder de referentie totdat auth geïmplementeerd is, of implementeer het. |
| `api_usage` tabel in SQLite | Legacy kostenregistratie, vervangen door `resource_usage`. Wordt nog beschreven in `monitoring/cost_tracker.py` als compatibiliteitspad, maar voegt geen waarde toe voor actieve enforcement. |
| `app/domain/reply/classifier.py`, `app/domain/reply/processor.py`, `app/domain/reply/router.py` | Niet aangeroepen zolang `ConversationAgent` uitgeschakeld is. Niet verwijderen — wél expliciet markeren als Phase 2, zodat ze niet per ongeluk worden gebruikt. |
| `SALESAGENT_V4_CLEANUP_PLAN.md` | Grotendeels afgerond (items zijn geïmplementeerd). Kan gearchiveerd of verwijderd worden, of vervangen door dit document. |
| `mailing/generate_outreach.py` (overlap met `app/agents/personalization_agent.py`) | Beide bevatten email-generatielogica. `mailing/generate_outreach.py` lijkt een oudere wrapper. Controleer of het nog rechtstreeks wordt aangeroepen buiten `PersonalizationAgent`. |
| Debug / diagnostics outputs in `app/pipeline_v2/prospecting/diagnostics.py` | CSV-exports voor debug. In productie onnodig. Overweeg te beperken tot `--debug` flag. |

---

## Sectie 6 — Wat het sterker maakt (korte termijn, 2–4 weken)

### P1 — Kritiek voor betrouwbare werking

**1. APScheduler persistente job store**
- **Wat:** Migreer van in-memory naar SQLAlchemy persistent store (`jobstores` config in `app/core/scheduler.py`).
- **Waarom:** Jobs gaan nu verloren bij crash/herstart. Het dagelijkse outreach-window kan volledig worden gemist.
- **Raakt:** `app/core/scheduler.py`, `requirements.txt` (toevoegen: `sqlalchemy`)
- **Complexiteit:** Klein

**2. SQLite WAL-mode activeren**
- **Wat:** Voeg `PRAGMA journal_mode=WAL` toe in `app/core/database.py` na elke `connect()`.
- **Waarom:** Voorkomt `database is locked` errors bij gelijktijdige APScheduler worker writes.
- **Raakt:** `app/core/database.py` (~1 regel)
- **Complexiteit:** Klein

**3. Dashboard authenticatie afdwingen**
- **Wat:** Implementeer Flask session middleware of HTTP Basic Auth op alle routes in `monitoring/dashboard.py`. Gebruik `DASHBOARD_PASSWORD` uit `config.py`.
- **Waarom:** Productiedashboard is nu volledig open. Iedereen met netwerktoegang kan emails goedkeuren/afwijzen en prospectdata inzien.
- **Raakt:** `monitoring/dashboard.py`
- **Complexiteit:** Klein

### P2 — Significante kwaliteitsverbetering

**4. `emailed` / `sent` status unificatie**
- **Wat:** Bepaal of `sent` een alias is van `emailed` of een semantisch ander eindpunt (bijv. SMTP-bevestiging vs. review-goedkeuring). Verwijder de dubbelheid uit `app/domain/state_machine.py`. Update alle queries die `IN ('emailed', 'sent')` bevatten.
- **Waarom:** Elke nieuwe feature die lead-status gebruikt moet dit handmatig omzeilen. `repair_signal_ready_with_sent_email()` in `app/domain/leads/repair.py:53` is een directe symptoom.
- **Raakt:** `app/domain/state_machine.py`, `app/workflows/signal_actions/trigger_runner.py`, `app/modules/behavior_triggers.py`, `app/modules/dormant_scanner.py`, `app/modules/time_based_followup_engine.py`
- **Complexiteit:** Middel

**5. Dead-letter queue voor Claude generatiefouten**
- **Wat:** Als `PersonalizationAgent` na 2 retries faalt, voeg de lead toe aan een retry queue (bijv. een aparte DB-kolom `generation_retry_after`) en stuur een Slack alert. Herpoging de volgende dag.
- **Waarom:** Nu verdwijnen gefailde leads stil. Zonder dit verlies je pipeline-volume onzichtbaar.
- **Raakt:** `app/agents/personalization_agent.py`, `app/domain/email/review_notifier.py`
- **Complexiteit:** Klein–Middel

**6. Slack alert bij kritieke job-fouten**
- **Wat:** Voeg een centrale exception handler toe aan alle scheduler-jobs die bij een onverwachte fout een Slack alert stuurt (via `app/domain/alerts/signal_alerts.py`).
- **Waarom:** Nu verschijnen fouten alleen in het log. In productie zie je ze pas als je actief zoekt.
- **Raakt:** `app/core/scheduler.py`, `app/domain/alerts/signal_alerts.py`
- **Complexiteit:** Klein

**7. `ConversationAgent` activeren (reply handling sluiten)**
- **Wat:** Registreer `ConversationAgent.run()` als dagelijkse job in `app/core/scheduler.py` (bijv. 14:30).
- **Waarom:** De reply-lifecycle loop is nu open. Leads in `in_conversation` worden niet verwerkt.
- **Raakt:** `app/core/scheduler.py`, `app/agents/conversation_agent.py`
- **Complexiteit:** Klein (de code staat er al)

### P3 — Observability & datakwaliteit

**8. Lusha coverage rapportage per regio**
- **Wat:** Voeg aan de daily digest toe: hoeveel contact-enriches zijn geslaagd vs. gefaald per land.
- **Waarom:** 40% van de quota gaat naar DACH/Nordics. Als Lusha daar weinig coverage heeft, is dat budget onzichtbaar verloren.
- **Raakt:** `monitoring/daily_digest.py`, `monitoring/cost_tracker.py`
- **Complexiteit:** Klein

**9. Gestructureerde logging met correlatie-IDs**
- **Wat:** Voeg `lead_id`, `signal_id`, `company_id` toe als structurele context in log-statements op de kritieke pipeline-paden.
- **Waarom:** Nu is debugging een kwestie van grep-en door vrije tekst. Met correlatie-IDs kun je een lead door de pipeline traceren.
- **Raakt:** `app/agents/personalization_agent.py`, `app/workflows/contact_discovery/discovery.py`, `app/workflows/email_sending/sender.py`
- **Complexiteit:** Middel

---

## Sectie 7 — Functionaliteit voor later (backlog)

### LinkedIn Sales Navigator als signaal (Tier 0)

- **Wat het toevoegt:** Directe, betrouwbare detectie van vacatures en leiderschapswijzigingen zonder de beperking van Google News RSS coverage.
- **Waarom nu niet:** Vereist LinkedIn API-toegang (duur, restrictief) of scraping (ToS-risico). Google News RSS volstaat voor pilot.
- **Afhankelijkheden:** LinkedIn Partner API of scraping-dienst; signaaldeduplicatie aanpassen voor nieuwe source.

### A/B testing op email-varianten

- **Wat het toevoegt:** Datagedreven inzicht in welke promptstrategieën hogere reply rates opleveren.
- **Waarom nu niet:** Vereist voldoende volume (minimaal 100+ verzonden emails per variant) voor statistische significantie. Pilot-volume is te laag.
- **Afhankelijkheden:** Template versioning in `app/domain/email/prompt_builder.py`; reply-rate koppeling aan variant-ID.

### Automatische follow-up sequentie (Mode 2)

- **Wat het toevoegt:** Follow-ups worden automatisch verzonden zonder handmatige goedkeuring, na vooraf gedefinieerde vertraging.
- **Waarom nu niet:** Vereist vertrouwen in emailkwaliteit op basis van pilotdata. Nu is handmatige review bewust de standaard.
- **Afhankelijkheden:** `AUTO_SEND_THRESHOLD` verhogen; pilot KPI's tonen acceptabele bounce/reply ratio.

### CRM-integratie (HubSpot / Pipedrive)

- **Wat het toevoegt:** Leads die `interested` worden, worden automatisch aangemaakt als deal in CRM. Verkoper hoeft niet handmatig data over te typen.
- **Waarom nu niet:** Vereist definitie van wat een "gekwalificeerde lead" is voor AnalytixPower's verkoopproces. Nog niet gevalideerd in pilot.
- **Afhankelijkheden:** `HUBSPOT_API_KEY` is al aanwezig in config; integratie-laag ontbreekt.

### Web dashboard als volwaardig review-interface

- **Wat het toevoegt:** Rijkere review-interface dan Slack: filteren op score/tier/land, inline bewerken van emailtekst voor verzending, pipelinefunnel visualisatie.
- **Waarom nu niet:** Slack-gebaseerde review volstaat voor pilot. Dashboard bestaat maar is minimaal. Dashboard eerst stabiliseren en beveiligen (zie Sectie 6, punt 3).
- **Afhankelijkheden:** Dashboard authenticatie (P1), Flask frontend uitbreiding.

### Reply intent classificatie verbeteren

- **Wat het toevoegt:** Betere onderscheiding tussen "niet nu" met koopintentie vs. definitieve afwijzing; extractie van tijdsindicaties ("bel me in Q3") voor automatisch herplannen.
- **Waarom nu niet:** `ConversationAgent` is nog niet eens actief. Eerst de basisclassificatie (7 buckets) in productie draaien en valideren.
- **Afhankelijkheden:** `ConversationAgent` geactiveerd (zie Sectie 6, punt 7).

### Multi-sender warmup rotatie

- **Wat het toevoegt:** Meerdere verzendadressen roteren om hogere dagelijkse volumes mogelijk te maken zonder deliverability-risico.
- **Waarom nu niet:** Huidige warmup-schema (5→15→30→50 emails/dag) is voldoende voor pilot. Multi-sender verhoogt operationele complexiteit significant.
- **Afhankelijkheden:** `app/domain/email/send_scheduler.py` uitbreiden; meerdere Gmail app passwords beheren.

### Signaalscoring op relevantie

- **Wat het toevoegt:** Niet alle Google News hits zijn even sterk. Een Klein Artikel over één vacature is anders dan een persbericht over een overname. NLP-gebaseerde relevantiescore bovenop de huidige tier-score.
- **Waarom nu niet:** Vereist trainingdata (welke signals leidden tot replies?). Eerst volume opbouwen.
- **Afhankelijkheden:** Reply data van `ConversationAgent`; minimaal 200+ verzonden emails als baseline.

### Multi-language gaps adresseren

- **Wat het toevoegt:** Emails voor DE/AT/CH worden nu in het Engels verstuurd (`config.py:COUNTRY_EMAIL_LANGUAGE`). Voor DACH-markt is Duits mogelijk effectiever.
- **Waarom nu niet:** Prompts zijn op Engels en Nederlands geoptimaliseerd. Duits vereist aparte prompt-validatie en kwaliteitscontrole.
- **Afhankelijkheden:** `app/domain/email/prompt_builder.py`; `app/agents/personalization_agent.py` kwaliteitsvalidator voor Duits.

---

## Sectie 8 — Risico's

| # | Risico | Kans | Impact | Mitigatie |
|---|--------|------|--------|-----------|
| **1** | **Deliverability-probleem door te vroege schaling** — Als de warmup niet correct wordt gevolgd of bounce rate boven 5% stijgt, kan het verzenddomein op een blacklist terechtkomen. Gmail SMTP-reputatie is moeilijk te herstellen. | Middel | Hoog | Circuit breaker bij bounce rate > 5% bestaat (`app/domain/email/bounce_monitor.py`). Warmup-schema is geconfigureerd. Risico zit in handmatige override van limieten of een slechte Lusha-batch met ongeldige emails. Actie: bewaken via daily digest, nooit handmatig limieten verhogen zonder analyse. |
| **2** | **Lusha credit budget uitgeput zonder bereikt doel** — Het totaalbudget van 1.000 credits is bij maximale dagelijkse rate in ~2 dagen op. Als de pipeline onbedoeld op volle snelheid draait (bijv. na het deblokkeren van een backlog), is het budget snel uitgeput. | Middel | Middel | Budget enforcement is aanwezig maar is project-totaal, niet maandelijks. Actie: verander `LUSHA_CREDITS_TOTAL` naar een maandelijks rollend window, of voeg een harde dagelijkse totaallimiet toe als tweede vangnet. |
| **3** | **Silent job failure** — APScheduler job crashes na 00:05 maar vóór de dagelijkse run zorgen ervoor dat de dag wordt overgeslagen zonder enige melding. Dit kan dagen onopgemerkt blijven. | Middel | Middel | APScheduler persistent store (Sectie 6, punt 1) + Slack alert bij job failure (Sectie 6, punt 6). Tot die tijd: daily digest toont 0 emails als proxy-signaal. |
| **4** | **Dashboard is onbeveiligd in productie** — Iedereen met toegang tot de server of via port forwarding kan emails goedkeuren, afwijzen, of prospectdata inzien. | Laag (afhankelijk van deployment) | Hoog | Authenticatie implementeren vóór productie-deployment (Sectie 6, punt 3). Tot die tijd: uitsluitend lokaal draaien. |
| **5** | **Google News RSS false positives vervuilen de pipeline** — Bedrijven met generieke namen (ING, Philips, ABN AMRO) kunnen ten onrechte matchen op irrelevante nieuwsartikelen. De kwaliteit van signalen is nooit gemeten. | Middel | Middel | Review-gate (stap 3, `discovery_gate.py`) en de menselijke review in Mode 1 vormen een vangnet. Maar als false positives systematisch zijn, is de review-last te hoog. Actie: voeg een signal confidence score toe in de daily digest zodat false positive rate meetbaar wordt. |

---

## Sectie 9 — Kostenprofiel

### Huidige kosten (lage-volume pilot, Mode 1)

| Component | Aanname | Kosten/dag | Kosten/maand (22 werkdagen) |
|-----------|---------|-----------|---------------------------|
| **Lusha — contact enrichment** | 5 enriches/dag × 6 credits × €0,20 | €6,00 | €132 |
| **Lusha — contact search** | 5 searches/dag × 1 credit × €0,20 | €1,00 | €22 |
| **Lusha — company prospecting** | Wekelijks, ~5 searches × 1 credit × €0,20 | €0,20 | €4 |
| **Claude Sonnet 4 — emailgeneratie** | 5 emails/dag × ~€0,005 | €0,025 | €0,55 |
| **Claude Sonnet 4 — follow-ups** | 2 follow-ups/dag × ~€0,005 | €0,01 | €0,22 |
| **Gmail SMTP** | Gratis | — | — |
| **Google News RSS** | Gratis | — | — |
| **Slack webhooks** | Gratis | — | — |
| **Totaal (pilot volume)** | | **~€7,25/dag** | **~€160/maand** |

### Schaling

| Scenario | Volume | Geschatte kosten/maand |
|---------|--------|----------------------|
| Huidig (pilot) | 5 emails/dag, 5 enriches/dag | ~€160 |
| 2× volume | 10 emails/dag, 10 enriches/dag | ~€320 |
| 5× volume | 25 emails/dag, 25 enriches/dag | ~€800 |
| Max dagelijkse cap | 50 emails/dag, 70 enriches/dag | ~€2.500+ |

**Belangrijk:** Op maximale dagelijkse cap (70 enriches × 6 credits = 420 credits/dag + 30 prospecting = 450 credits/dag) is het totale Lusha-budget van 1.000 credits in ~2 dagen uitgeput. Het totaalbudget is geconfigureerd als project-budget, niet als maandelijks budget. Dit moet worden aangepast vóór de pilot op serieuze schaal draait.

**Claude-kosten zijn verwaarloosbaar** — bij zelfs 50 emails/dag zijn de Claude-kosten minder dan €0,50/dag. De bottleneck en kostendriver is volledig Lusha.

---

## Sectie 10 — Aanbeveling: wat te doen als volgende stap

**Aanbeveling: Sluit de drie openstaande infrastructuurissues vóór je de pilot opschaalt.**

Op dit moment is het systeem gereed voor een gecontroleerde pilot met 5–10 emails per dag. Maar er zijn drie infrastructuurissues die bij opschaling stille failures zullen veroorzaken:

1. **APScheduler in-memory store** — bij een crash wordt de dag overgeslagen. In productie zie je dit pas als de daily digest een dag 0 emails rapporteert. Oplossing: ~1 uur werk (`app/core/scheduler.py` + `requirements.txt`).
2. **SQLite zonder WAL** — bij hogere dagelijkse volumes gaan gelijktijdige writes botsen. Oplossing: 1 regel code (`app/core/database.py`).
3. **Dashboard zonder auth** — moet worden opgelost vóór de machine buiten localhost draait. Oplossing: ~2–3 uur werk.

Daarna: **activeer `ConversationAgent`**. De reply-lifecycle loop is het meest waardevolle deel van de pipeline dat momenteel volledig inactief is. Alle code staat er al. Registreer de job in `app/core/scheduler.py`, valideer in een testweek dat reply classificaties kloppen, en de pipeline is dan volledig gesloten van signaal tot reply-afhandeling.

Pas daarna heeft het zin om na te denken over opschaling, A/B testing, of CRM-integratie. De infrastructuur moet first stable zijn.

---

*Gegenereerd op basis van volledige statische code-analyse van het SalesAgent V4 project (april 2026).*
