# SalesAgent V4 — Signal Discovery Engine
**Versie:** 4.0 | **Datum:** 16 maart 2026 | **Status:** Definitieve architectuur

> Dit is de ground-up herwrite. V2 en V3 zijn tussenstation geweest.
> V4 is hoe het systeem altijd had moeten werken.

---

## Inhoudsopgave

1. [De kern van V4](#1-de-kern-van-v4)
2. [Architectuurshift — wat er fundamenteel verandert](#2-architectuurshift--wat-er-fundamenteel-verandert)
3. [ICP definitie](#3-icp-definitie)
4. [De 4-staps pipeline](#4-de-4-staps-pipeline)
5. [De agents](#5-de-agents)
7. [Company & lead lifecycle](#7-company--lead-lifecycle)
8. [Email sequentie & review modes](#8-email-sequentie--review-modes)
9. [Deliverability & compliance](#9-deliverability--compliance)
10. [Database schema](#10-database-schema)
11. [Dagelijks job schema](#11-dagelijks-job-schema)
12. [Kosten & limieten](#12-kosten--limieten)
13. [Tech stack & projectstructuur](#13-tech-stack--projectstructuur)
14. [Bouwvolgorde](#14-bouwvolgorde)
15. [Verwachte resultaten](#15-verwachte-resultaten)
15. [Dashboard & database toegang](#15-dashboard--database-toegang)
16. [Open vragen](#17-open-vragen)

---

## 1. De kern van V4

**Eén zin:** het systeem start bij het signaal, niet bij de persoon.

V2 en V3 begonnen met Lusha — pull een lijst mensen, zoek daarna signalen.
V4 draait dit volledig om:

```
Signaal ontdekt
    → Bedrijf voldoet aan ICP?
        → Ja: zoek de juiste persoon op (Lusha on-demand)
            → Schrijf email op basis van het signaal
                → Verstuur
```

**Waarom dit beter is:**

In V3 betaal je Lusha credits voor elke lead die binnenkomt, ook als er nooit
een signaal komt. Bij 20 leads/dag en een signaal rate van 30% betaal je voor
70% leads die nooit een email krijgen.

In V4 betaal je alleen Lusha credits als er al een signaal is én het bedrijf
door de ICP filter is gekomen. Geen signaal = geen kosten. De relevantie is
gegarandeerd vóórdat er geld uitgegeven wordt.

**Schatting kostenbesparing:** 60–70% minder Lusha kosten bij hetzelfde
aantal verzonden emails.

---

## 2. Architectuurshift — wat er fundamenteel verandert

| Aspect | V3 (persoon-eerst) | V4 (signaal-eerst) |
|--------|-------------------|-------------------|
| Startpunt | Lusha pull → persoon | Signal Discovery → bedrijf |
| Lusha rol | Stap 1 (altijd) | Stap 3 (alleen bij signaal + ICP match) |
| Primaire DB tabel | `leads` | `companies` |
| Signaal is | Bijzaak (achteraf gezocht) | Hoofdzaak (trigger van alles) |
| Kosten structuur | Vast per dag | Variabel, alleen bij match |
| Relevantie garantie | Geen | Ingebouwd — geen signaal = geen actie |
| Company geheugen | Aanvullend | Centraal — alles hangt aan company |
| Lusha kosten/maand | ~€22 (altijd) | ~€6–10 (alleen bij match) |

---

## 3. ICP definitie

### Geografie & verdeling (dagelijkse email quota)
| Regio | Landen | Aandeel |
|-------|--------|---------|
| NL | Nederland | 60% |
| Nordics | Norway, Denmark, Sweden | 25% |
| DACH | Germany, Austria, Switzerland | 15% |

### Bedrijfsprofiel (ICP filter — poortwachter)
- **Minimaal 250 medewerkers**
- **Industries:** Manufacturing · Retail/E-commerce · Healthcare · Financial Services
- **Geo:** NL · DE · AT · CH · NO · DK · SE
- **Uitsluitingen:** overheid, non-profit, startups <5 jaar oud
- **Company contact limit:** max 2 contactpersonen per bedrijf per 30 dagen

### Doelpersonen (Contact Discovery — wie zoeken we op per bedrijf)
- Chief Data Officer (CDO)
- Head of Analytics / Head of Data
- VP Strategy / VP Operations
- Chief Technology Officer (CTO)
- Chief Operating Officer (COO)
- Head of Operations / Director of Operations

Prioriteit: C-level eerst, VP/Head daarna. Als geen C-level gevonden: VP niveau.

### ICP score gewichten (na contact gevonden)
| Factor | Gewicht | Toelichting |
|--------|---------|-------------|
| Bedrijfsgrootte | 25% | 250–500=70, 500–2000=85, 2000+=100 |
| Industry fit | 25% | Exacte match=100, adjacent=60, rest=0 |
| Signaal relevantie | 25% | Funding=100, hiring spike=80, data vacature=70 |
| Geo prioriteit | 15% | NL=100, Nordics=80, DACH=60 |
| Timing decay | 10% | `100 × e^(-0.05 × dagen_oud)` |

**Actiedrempel:** priority_score ≥ 70 → email draften

---

## 4. De 4-staps pipeline

```
┌──────────────────────────────────────────────────────────────┐
│                                                              │
│   STAP 0           STAP 1           STAP 2      STAP 3      STAP 4  │
│                                                              │
│   Universe    →   Signal      →   Company  →   Contact  →  Outreach │
│   Builder         Discovery       Detection    Discovery             │
│                                                              │
│   Eenmalig +      Crunchbase      ICP filter   Lusha                │
│   periodiek       Google News     250+ mensen  on-demand            │
│                   RSS · Jobs      geo          juiste titel         │
│                                                              │
│   GRATIS/         GRATIS          GRATIS       BETAALD      BETAALD │
│   laag            altijd          altijd       alleen bij   alleen  │
│                                                match        bij hit  │
└──────────────────────────────────────────────────────────────┘
```

**Stap 0 is de fundatie.** Zonder een gevulde company universe heeft Signal
Discovery niets om te scannen. Prospecting v2 vult de `companies` tabel
met gekwalificeerde bedrijven op basis van seeds + wekelijkse prospecting.

**De kostenlijn:** stap 1 en 2 kosten niets. Je betaalt pas bij stap 3
(Lusha credit) en stap 4 (Claude call) — en alleen als stap 2 geslaagd is.

---

## 5. De agents

### 5.0 Universe Builder
**Doel:** de `companies` tabel vullen met ICP-gekwalificeerde bedrijven
die het systeem vervolgens continu monitort op signalen.

> **Waarom dit stap 0 is:** Signal Discovery heeft een input-lijst nodig.
> Zonder gevulde company universe scant het systeem in het luchtledige.
> Dit is de enige stap die handmatig geseedd kan worden.

**Twee modi:**

**Modus A — Bulk import (eenmalig bij opstart)**
Vul de companies tabel met een grote initiële lijst. Bronnen:
- Handmatige CSV van bekende ICP bedrijven (snelst, gratis)
- Crunchbase bulk export op industry + geo + size filters
- LinkedIn Company Search export (via Sales Navigator of Apify)
- Dealroom.co voor tech/scale-up bedrijven in Europa
- OpenCorporates voor bedrijfsregistraties per land

**Modus B — Doorlopende aanvulling (wekelijks)**
Nieuwe bedrijven die voldoen aan ICP worden automatisch toegevoegd
wanneer ze voor het eerst in een signaal voorkomen en door Company
Detection komen. Geen aparte agent nodig — dit gebeurt al in stap 2.

**ICP filter bij import:**
```python
# Minimale vereisten voor opname in universe
industry    in ICP_INDUSTRIES
country     in ICP_COUNTRIES
employees   >= ICP_MIN_EMPLOYEES
status      not in ['government', 'non-profit']
```

**Universe grootte:**

| Fase | Minimum | Reden |
|------|---------|-------|
| MVP | 1.500 bedrijven | ~3–8 signalen/dag bij normale hit rate |
| Target | 5.000 bedrijven | Stabiele pipeline, geo-diversiteit |

Bij 500 bedrijven krijg je gemiddeld 1–2 signalen per week — te weinig
voor een consistente pipeline. 1.500 is het minimum voor dagelijkse flow.

**Praktische aanpak voor MVP:**
1. Maak een seed CSV met voorbeeldbedrijven
   (bedrijfsnaam, domein, beschrijving, industry, land, grootte)
2. Run `python orchestrator.py run prospecting`
3. Prospecting v2 gebruikt de seeds om nieuwe bedrijven te zoeken en te kwalificeren
4. Resultaat: gevulde companies tabel, klaar voor Signal Discovery

**Signal clustering (fase 2 feature):**
Zodra meerdere bedrijven hetzelfde signaaltype tonen in dezelfde periode,
genereert het systeem een cluster-observatie die in emails gebruikt kan
worden als sterkere haak:

```
Cluster gedetecteerd: 4 retailers in NL huren data engineers
→ Email haak: "We zien dat meerdere Nederlandse retailers hun
   analytics team uitbreiden na hun platform-transitie."
```

---

### 5.1 Signal Discovery Agent
**Doel:** continu scannen op bedrijfssignalen én fallback-signalen genereren
voor bedrijven die te lang zonder trigger in de universe zitten.

> **Kernprincipe:** een bedrijf dat sterk ICP-fit is maar geen extern signaal
> heeft, wordt niet vergeten. Het krijgt een intern gegenereerd fallback-signaal
> na een vaste wachttijd. Zo blijft het pipeline-volume voorspelbaar.

---

#### Tier-systeem — drie niveaus van trigger

**Tier 1 — Hard signaal (extern, hoogste prioriteit)**
Altijd sturen als gevonden. Signaal is de haak.

| # | Signaal | Bron | Score | Max ouderdom |
|---|---------|------|-------|--------------|
| 1 | Funding ronde (Series A/B/C, IPO, acquisitie) | Crunchbase · Google News RSS | 100 | 90 dagen |
| 2 | Hiring spike (>20% meer vacatures) | LinkedIn Jobs · Indeed | 80 | 60 dagen |
| 3 | Data/Analytics/AI vacature gepubliceerd | LinkedIn Jobs · bedrijfswebsite | 70 | 30 dagen |
| 4 | Leadership change (nieuwe CDO/CTO/COO) | Google News RSS · Crunchbase | 90 | 60 dagen |
| 5 | Bedrijfsovername of fusie | Google News RSS · Crunchbase | 95 | 90 dagen |

**Tier 2 — ICP-haak (intern, fallback na 14 dagen)**
Geen extern signaal gevonden. Email gebaseerd op industrie + grootte + functie.
Geen externe API nodig — puur gegenereerd vanuit wat al in `companies` staat.

```
Trigger:        company.days_in_universe >= 14
                AND company.last_contacted_at IS NULL
                AND geen actief Tier 1 signaal
Signal type:    icp_match
Signal score:   55
Bron:           intern gegenereerd
Summary:        Claude genereert op basis van industry + employee_count + country
Voorbeeld:      "Als retailer met 600+ medewerkers is data-infrastructuur
                 op jouw schaal doorgaans een strategische uitdaging."
```

**Tier 3 — Website-haak (intern, fallback na 30 dagen)**
Nog steeds geen signaal. Email gebaseerd op bedrijfswebsite content.
Firecrawl al uitgevoerd bij Company Detection — geen extra API kosten.

```
Trigger:        company.days_in_universe >= 30
                AND company.last_contacted_at IS NULL
                AND geen actief Tier 1 of Tier 2 signaal gebruikt
Signal type:    website_observation
Signal score:   45
Bron:           gecachte website_summary uit companies tabel
Summary:        Claude genereert op basis van website_summary
Voorbeeld:      "Ik zag dat jullie recent een nieuwe checkout-ervaring hebben
                 gelanceerd — interessant moment om data-gedreven te optimaliseren."
```

**Pauzeer na 45 dagen:**
Bedrijf blijft in universe voor signaalmonitoring. Geen emails meer
totdat een nieuw Tier 1 signaal gevonden wordt.

---

#### Tier score mapping

| Tier | Signal score | Priority score bereik | Review mode |
|------|-------------|----------------------|-------------|
| Tier 1 — hard signaal | 70–100 | 70–100 | Mode 1 of Mode 2 |
| Tier 2 — ICP-haak | 55 | 50–65 | Altijd Mode 1 |
| Tier 3 — website-haak | 45 | 40–55 | Altijd Mode 1 |

Tier 2 en 3 komen nooit in auto-send. Jij beslist altijd of de fallback
haak sterk genoeg is om te versturen.

---

**LinkedIn beleid — hard:**
- Vacatures via officiële Jobs API: **ja**
- Profielen scrapen: **nee** — gebruik Proxycurl als LinkedIn data nodig is
- Posts scrapen: **nee**
- Nooit eigen account gebruiken voor automatisering

**Event-first feed architectuur (niet company-by-company):**

> **Kritieke optimalisatie:** scan NIET per bedrijf (5000 companies × API calls).
> Haal in plaats daarvan de event feed op en check of het bedrijf in je universe zit.
> Dit scheelt factor 100 in API calls.

```
VERKEERD (duur):
  for company in companies:         # 5000× per dag
      check_crunchbase(company)     # 5000 API calls

CORRECT (goedkoop):
  events = fetch_funding_feed()     # 1 API call → lijst van recente events
  for event in events:
      if event.domain in universe:  # lookup in eigen DB — gratis
          save_signal(event)
```

Bronnen werken als feeds:
- Crunchbase: `/v4/searches/organizations` met date filter → één call per dag
- Google News RSS: één feed per zoekterm, meerdere termen parallel
- Job APIs: zoek op functietitel + regio → één call per signaaltype per dag

**Caching & deduplicatie:**
- Elk signaal krijgt een `signal_hash` (bedrijfsdomein + type + datum)
- Zelfde signaal nooit twee keer verwerken
- Tier 2/3 fallback: één keer aanmaken per drempel, niet herhalen

**Output:** nieuw record in `signals` tabel met `company_domain` + alle metadata
---

### 5.2 Company Detection Agent
**Doel:** voor elk nieuw signaal bepalen of het bedrijf de moeite waard is.
Dit is de ICP poortwachter — hier wordt beslist of we Lusha gaan aanroepen.

**ICP check volgorde (goedkoopste check eerst):**
1. Is `company_domain` al bekend in `companies` tabel? → gebruik cached data
2. Geo check: land in ['NL','DE','AT','CH','NO','DK','SE']? → anders SKIP
3. Industry check: matcht de industry? → anders SKIP
4. Size check: ≥250 medewerkers? → anders SKIP
5. Contact limit check: < 2 contacten de afgelopen 30 dagen? → anders SKIP
6. Pas dan: sla company op of update in `companies` tabel

**Company data bronnen (voor bedrijfsinfo):**
- Eigen `companies` tabel (gecached)
- Crunchbase (grootte, industry, geo)
- Website scrape via Firecrawl (value prop, beschrijving)

**Output:**
- ICP match → `company.status = qualified` → door naar stap 3
- Geen match → `company.status = not_qualified` → signaal archiveren

---

### 5.3 Contact Discovery Agent
**Doel:** voor elk gekwalificeerd bedrijf de beste contactpersoon vinden
via Lusha. Dit is het enige moment dat Lusha credits worden gebruikt.

**Lusha zoekvolgorde (prioriteit hoogste functie):**
1. Zoek op `company_domain` + titel "Chief Data Officer" of "CDO"
2. Als niet gevonden: "Head of Analytics" of "Head of Data"
3. Als niet gevonden: "CTO" of "Chief Technology Officer"
4. Als niet gevonden: "COO" of "VP Strategy" of "VP Operations"
5. Als niets gevonden na 3 pogingen: company naar `no_contact_found`

**Deduplicatie:**
- Check email bestaat al in `leads` tabel → skip (geen nieuwe credit)
- Check `normalized_company` voor naam varianten (ASML vs ASML N.V.)
- Check company contact limit (max 2 actieve leads per bedrijf)

**Output:** nieuw record in `leads` tabel, gekoppeld aan `companies` via
`company_id` foreign key. Status: `contact_found`.

---

### 5.4 Qualification Agent
**Doel:** priority_score berekenen per lead + signaal combinatie,
en bepalen welke review mode van toepassing is.

```python
import math

timing_score   = round(100 * math.exp(-0.05 * dagen_oud))
priority_score = round(
    icp_score    * 0.50 +
    signal_score * 0.35 +
    timing_score * 0.15
)

# Timing decay referentie:
# Dag 0: 100  |  Dag 7: 70  |  Dag 14: 50
# Dag 30: 22  |  Dag 60:  5  |  Dag 90:  1
```

**Beslissing op basis van tier + score:**

| Conditie | Actie | Mode |
|----------|-------|------|
| Tier 1 + score ≥ 85 | signal_ready | Mode 2 (auto-send) |
| Tier 1 + score 70–84 | signal_ready | Mode 1 (Slack review) |
| Tier 1 + score < 70 | dormant | — geen email — |
| Tier 2 (icp_match) | signal_ready | Altijd Mode 1 |
| Tier 3 (website_observation) | signal_ready | Altijd Mode 1 |
| Geen signaal, geen tier | dormant | Wacht op volgende check |

> Tier 2 en 3 omzeilen de score-drempel maar niet de review.
> Ze komen altijd in Slack voor handmatige beoordeling.

---

### 5.5 Personalization Agent
**Doel:** email schrijven die begint bij het signaal, niet bij ons aanbod.

**Prompt — varieert per tier:**

*Tier 1 (hard signaal):*
```
Context:
- Prospect: {voornaam} {achternaam}, {functie} bij {bedrijf}
- Signaal: {signal_type} — {signal_summary}
- Bedrijf context: {website_summary} (max 2 zinnen)
- Company geheugen: {last_contacted_at} · {last_email_subject}
- Verboden openingszinnen: {laatste_20_gebruikte_openingen}

Schrijf een email die:
1. Opent met het signaal als concrete haak (1 zin — noem het signaal expliciet)
2. Legt de relevantie voor hun situatie uit (2–3 zinnen)
3. Één CTA: 15 minuten gesprek inplannen
4. Toon: direct, menselijk, geen buzzwords
5. Max 120 woorden · onderwerp max 8 woorden

Output als JSON: {"subject": "...", "body": "..."}
```

*Tier 2 (ICP-haak — geen extern signaal):*
```
Context:
- Prospect: {voornaam} {achternaam}, {functie} bij {bedrijf}
- Industrie: {industry} · Grootte: {employee_count} medewerkers · Land: {country}
- Company geheugen: {last_contacted_at} · {last_email_subject}
- Verboden openingszinnen: {laatste_20_gebruikte_openingen}

Schrijf een email die:
1. Opent met een observatie over hun sector/schaal (geen extern nieuws — intern redeneren)
2. Legt uit waarom dit relevant is voor hun functie (2–3 zinnen)
3. Één CTA: 15 minuten gesprek
4. Toon: direct, menselijk — GEEN "ik wilde even contact opnemen"
5. Max 100 woorden · onderwerp max 8 woorden

Output als JSON: {"subject": "...", "body": "..."}
```

*Tier 3 (website-haak — geen extern signaal):*
```
Context:
- Prospect: {voornaam} {achternaam}, {functie} bij {bedrijf}
- Website observatie: {website_summary}
- Company geheugen: {last_contacted_at} · {last_email_subject}
- Verboden openingszinnen: {laatste_20_gebruikte_openingen}

Schrijf een email die:
1. Opent met iets concreets van hun website (product, feature, initiatief)
2. Koppelt dat aan de uitdaging die wij oplossen (2 zinnen)
3. Één CTA: 15 minuten gesprek
4. Toon: direct, nieuwsgierig, geen aannames
5. Max 100 woorden · onderwerp max 8 woorden

Output als JSON: {"subject": "...", "body": "..."}
```

**Verboden in alle tiers:** synergy, leverage, deep dive, reach out, touch base,
game-changer, innovative, seamless, holistic, scalable

**Automatische kwaliteitscheck (voor Slack of verzending):**
- Signaal aanwezig in body? → anders herschrijven (max 2 pogingen)
- > 120 woorden? → inkorten
- Opening al eerder gebruikt? → nieuw genereren
- Verboden woord aanwezig? → weigeren
- Naam prospect aanwezig? → anders weigeren
- Subject > 8 woorden? → inkorten

---

### 5.6 Orchestration Agent
**Doel:** bepalen welke emails vandaag verstuurd worden, wanneer en aan wie.

**Twee review modes:**

| Mode | Trigger | Werking |
|------|---------|---------|
| Mode 1 — Review | Score 70–84, altijd in beginfase | Draft → Slack → jij approve → send |
| Mode 2 — Auto-send | Score ≥ 85, na 4–6 weken kalibratie | Draft → quality check → direct send |

`AUTO_SEND_THRESHOLD = 0` in config (0 = altijd review). Zet op 85 na kalibratie.

**Dagelijkse beslissing:**
1. Check `bounce_rate_today > 0.05` → pauzeer alles + Slack alert
2. Bereken dagelijkse limiet via warmup schema
3. Bereken geo-quota (NL 60% / Nordics 25% / DACH 15%)
4. Check company contact limit per bedrijf
5. Sorteer `signal_ready` leads op `priority_score` (hoog → laag)
6. Wijs random verzendtijdstip toe: 08:45–10:15 lokale tijd prospect
7. Voorkeursdagen: dinsdag t/m donderdag

---

### 5.7 Signal Agent (behavior tracking)
**Doel:** email engagement monitoren en follow-up triggers aanmaken.

| Trigger | Sterkte | Conditie | Actie |
|---------|---------|----------|-------|
| Link click | Sterk | Click op tracked link | Follow-up zelfde dag |
| Reply | Sterk | Inkomende reply gedetecteerd | Conversation Agent direct |
| 3× open | Zwak | 3× open zonder reply | Follow-up dag 3 — alleen als geen betere trigger |
| Stilte | Neutraal | 7 dagen geen activiteit | Breakup email |
| Hard bounce | Kritiek | SMTP 5xx response | Lead → unsubscribed · direct |
| Soft bounce | Kritiek | SMTP 4xx, 2× | Lead → archived |
| Bounce alarm | Kritiek | >5% bounce rate | Verzending pauzeren + Slack alert |

> **Open tracking caveat:** Gmail en Outlook blokkeren regelmatig image loading,
> waardoor open rates onbetrouwbaar zijn. Gebruik opens alleen als zwak signaal
> ter bevestiging — nooit als enige trigger. Clicks en replies zijn betrouwbaar.

**Skip altijd:** leads met status `in_conversation` of `unsubscribed`

**Nieuw in V4:** als een bedrijf een nieuw signaal krijgt terwijl een lead
bij dat bedrijf dormant is → heractiveer met nieuw signaal als haak,
reset follow-up teller.

---

### 5.8 Conversation Agent
**Doel:** inkomende replies classificeren, sentiment bepalen, acties uitvoeren.

| Klasse | Sentiment | Hercheck | Slack alert |
|--------|-----------|---------|-------------|
| interested | — | — | Direct, met context |
| not_now | positief | 90 dagen | Nee |
| not_now | neutraal | 180 dagen | Nee |
| out_of_office | — | Terugkomstdatum | Nee |
| wrong_person | — | Vraag doorverwijzing | Nee |
| unsubscribe | — | Nooit | Nee |
| referral | — | Nieuwe lead aanmaken | Ja |
| other | — | Handmatige review | Ja |

**Outbound threading:**
- Scan Gmail Sent folder op mails van `EMAIL_SENDER_ADDRESS` naar leads
- Als gevonden → lead status = `in_conversation` → alle triggers gepauzeerd
- Status terug naar `replied` zodra prospect antwoordt

**Slack alert bij `interested`:**
```
Nieuwe interesse — Jan Smit @ ASML
Functie:   Chief Data Officer
Signaal:   Series B €40M (8 dagen oud)
Score:     87/100
Reply:     "Interessant, kunnen we bellen?"
Geheugen:  Eerste contact — geen eerdere interactie

[Plan meeting]  [Bekijk LinkedIn]  [Archiveer]
```

---

## 6. State machine — de kern van het systeem

> **Architectuurprincipe:** het systeem is geen verzameling agents die elkaar
> aanroepen. Het is één state machine. `company.status` en `lead.status`
> bepalen alles. Elke job kijkt alleen naar de juiste statussen en handelt.
> Geen agent hoeft te weten wat een andere agent heeft gedaan.

```
COMPANY STATES:
                                          ┌─────────────────┐
                    ┌──── not_qualified ──→│  nooit emails   │
                    │                     └─────────────────┘
new ──→ [ICP check]─┤
                    │                     ┌──────────────────────┐
                    └──── qualified ──────→│  signal monitoring   │
                                          │  + tier fallback     │
                                          └──────────┬───────────┘
                                                     │ signal gevonden
                                                     ▼
                                               no_contact ──→ retry 30d
                                               active      ──→ lead flow
                                               paused      ──→ wacht op T1
                                               archived    ──→ nooit meer

LEAD STATES:
contact_found ──→ signal_ready ──→ pending_review ──→ approved ──→ sent
                                                                      │
                              ┌───────────────────────────────────────┘
                              │
                    ┌─────────┴──────────┐
                    │                    │
               in_conversation        replied
                    │                    │
               [triggers paused]    [conversation agent]
                                         │
                          ┌──────────────┼──────────────┐
                          │              │              │
                      not_now      unsubscribed      interested
                          │              │              │
                    [hercheck]     [archived +     [Slack alert]
                                   audit log]
```

**Waarom state machine in plaats van agents:**
- Elke job is idempotent — twee keer draaien geeft hetzelfde resultaat
- Eenvoudig debuggen — je ziet aan de status precies waar een lead zit
- Geen race conditions — status update is atomisch in SQLite
- Makkelijk uitbreiden — nieuwe status toevoegen is een migratie van 1 regel

**Elke job in één zin:**
- `signal_discovery.py` → zet nieuwe signalen op `status = new`
- `company_detection.py` → zet companies op `qualified` of `not_qualified`
- `contact_discovery.py` → maakt leads aan met `status = contact_found`
- `qualification_agent.py` → zet leads op `signal_ready`
- `personalization_agent.py` → zet emails op `pending_review` of queued
- `send_scheduler.py` → zet emails op `sent`
- `behavior_triggers.py` → maakt follow-up emails aan
- `conversation_agent.py` → update lead status op basis van reply
- `dormant_scanner.py` → update `next_scan_at` en pauzeert inactieve companies

---

## 7. Company & lead lifecycle

### Company lifecycle
```
Signal ontdekt (nieuw bedrijfsdomein)
    │
    ▼
Company Detection — ICP check
    ├── Niet gekwalificeerd → company.status = not_qualified
    │                         signaal gearchiveerd
    │                         bedrijf blijft in DB voor toekomstige check
    │
    └── Gekwalificeerd → company.status = qualified
                          │
                          ▼
                   Contact Discovery (Lusha)
                          │
                   ├── Geen contact gevonden → company.status = no_contact
                   │                           hercheck in 30 dagen
                   │
                   └── Contact gevonden → lead aangemaakt
                                          └── zie Lead lifecycle
```

### Lead lifecycle
```
Lead aangemaakt (contact_found)
    │
    ▼
Qualification Agent → priority_score
    │
    ├── < 70 → dormant
    │           │
    │           └── Nieuw signaal bij bedrijf → heractiveer
    │
    └── ≥ 70 → signal_ready
                │
                ▼
        Personalization Agent
        email schrijven + quality check
                │
    ┌───────────┴───────────┐
    │                        │
Mode 1 (Slack review)   Mode 2 (auto-send)
    │                        │
    └───────────┬────────────┘
                │
              SENT
                │
        Signal Agent tracking
                │
    ┌───────────┼───────────┐
    │           │           │
 3x open    link click   7d stilte
    │           │           │
 FU dag 3   FU dag 0   Breakup mail
                                │
                    Conversation Agent (17:00)
                                │
            ┌───────────────────┼──────────┐
            │                   │          │
       interested             not_now  unsubscribe
            │                   │          │
      Slack + geheugen       Dormant    Archived
                           sentiment-     + audit log
                           based delay
```

### Lead statussen
```
contact_found    → Lusha heeft contactpersoon gevonden
signal_ready     → signaal gevonden, priority_score ≥ 70
pending_review   → draft in Slack, wacht op goedkeuring (mode 1)
approved         → goedgekeurd, ingepland voor verzending
sent             → email verstuurd, tracking actief
in_conversation  → actief gesprek (outbound of inbound reply)
replied          → prospect heeft geantwoord
not_now          → heractiveer op sentiment-based datum
dormant          → score < 70, of geen signaal meer actief
unsubscribed     → opt-out, nooit meer benaderen
archived         → 6 mnd inactief of handmatig
```

---

## 8. Email sequentie & review modes

### Initiële email (stap 1)
- Trigger: signaal + priority_score ≥ 70
- Max 120 woorden
- Verzending: random window 08:45–10:15, dinsdag t/m donderdag voorkeur
- Opening: uniek, niet herhaald uit laatste 20 emails

### Follow-up 1 (stap 2)
- Trigger: gedragsgebaseerd — 3× open of link click
- Max 80 woorden
- Verwijst naar het specifieke signaal uit stap 1

### Follow-up 2 / Breakup (stap 3)
- Trigger: 7 dagen totale stilte na stap 1 of 2
- Max 60 woorden
- Toon: vriendelijk afsluiten, deur open laten
- Na verzending: status = `not_now` · hercheck op sentiment

**Maximum: 3 emails per cyclus. Daarna altijd rust.**

### Review modes
| Mode | Wanneer actief | Config waarde |
|------|----------------|---------------|
| Mode 1 — Review | Altijd in beginfase · score 70–84 | `AUTO_SEND_THRESHOLD = 0` |
| Mode 2 — Auto-send | Score ≥ 85, na 4–6 weken kalibratie | `AUTO_SEND_THRESHOLD = 85` |

---

## 9. Deliverability & compliance

### Warmup schema
| Periode | Max emails/dag |
|---------|----------------|
| Week 1 | 5 |
| Week 2 | 15 |
| Week 3 | 30 |
| Week 4+ | 50 |

### Bounce protection
```python
if emails_sent_today > 0:
    bounce_rate = bounces_today / emails_sent_today
    if bounce_rate > 0.05:
        pause_all_sending()
        slack_alert("⚠️ Bounce rate >5% — verzending gepauzeerd")
```

### Technische vereisten (checklist voor live gang)
- [ ] SPF record ingesteld op verzenddomein
- [ ] DKIM signing actief
- [ ] DMARC policy (minimaal p=quarantine)
- [ ] Eigen Gmail Workspace (geen gedeeld IP)
- [ ] Unsubscribe link in elke email (GDPR artikel 17)
- [ ] Hard bounce → direct `unsubscribed`
- [ ] Soft bounce → max 2× retry, dan `archived`
- [ ] Random send window geactiveerd (08:45–10:15, niet altijd 09:00)

### GDPR compliance
- Unsubscribe token per lead (UUID, gegenereerd bij aanmaken)
- Opt-out verwerking automatisch binnen minuten via status update
- Audit log: wie, wanneer, via welke methode uitgeschreven
- Geen persoonsgegevens in logs of Slack (alleen naam + bedrijfsnaam)
- Rechtsgrondslag: legitimate interest (B2B outreach)
- Unsubscribe endpoint: Vercel serverless function op eigen domein

### Deduplicatie
- Lead: check op email adres
- Bedrijf: check op `normalized_company`
  (lowercase, strip B.V./N.V./GmbH/Ltd/Inc/Holding/Group)
- Company contact limit: max 2 actieve leads per bedrijf per 30 dagen

---

## 10. Database schema

> **Kernprincipe van V4:** `companies` is de primaire tabel.
> Alles hangt aan het bedrijf. Leads zijn contactpersonen bij een bedrijf.
> Signalen zijn aan bedrijven gekoppeld, niet aan leads.

### Tabel: companies *(primaire tabel — nieuw in V4)*
```sql
id                    INTEGER PRIMARY KEY
domain                TEXT UNIQUE NOT NULL    -- primaire sleutel in de wereld
name                  TEXT NOT NULL
normalized_name       TEXT                    -- lowercase, gestript
industry              TEXT
employee_count        INTEGER
country               TEXT
hq_city               TEXT
founded_year          INTEGER
website               TEXT
linkedin_url          TEXT                    -- voor toekomstige enrichment + outreach
description           TEXT                    -- gecachte website summary

-- ICP kwalificatie
icp_qualified         INTEGER DEFAULT 0       -- 0/1
icp_score             INTEGER                 -- 1–100
icp_checked_at        TEXT

-- Status
status                TEXT DEFAULT 'new'
-- new | qualified | not_qualified | no_contact | active | dormant | archived

-- Signal tracking
last_signal_type      TEXT
last_signal_at        TEXT
signal_count          INTEGER DEFAULT 0

-- Contact memory (killer feature)
last_contacted_at     TEXT
last_email_subject    TEXT
total_contacts_sent   INTEGER DEFAULT 0
last_replied_at       TEXT
notes                 TEXT                    -- handmatige notities

-- Scan schema
next_scan_at          TEXT                    -- wanneer opnieuw scannen
scan_count            INTEGER DEFAULT 0
days_in_universe      INTEGER DEFAULT 0       -- dagen sinds eerste signaal of toevoeging
tier2_sent_at         TEXT                    -- wanneer Tier 2 fallback verstuurd
tier3_sent_at         TEXT                    -- wanneer Tier 3 fallback verstuurd

-- Meta
created_at            TEXT DEFAULT (datetime('now'))
updated_at            TEXT DEFAULT (datetime('now'))
```

### Tabel: signals *(gekoppeld aan company, niet aan lead)*
```sql
id                    INTEGER PRIMARY KEY
company_id            INTEGER NOT NULL REFERENCES companies(id)
company_domain        TEXT NOT NULL

signal_type           TEXT NOT NULL
-- funding | hiring_spike | data_vacancy | leadership_change | acquisition | news
-- icp_match | website_observation   ← Tier 2/3 intern gegenereerd

signal_summary        TEXT NOT NULL           -- 1–2 zinnen, gebruikt in email
signal_source         TEXT                    -- crunchbase | google_rss | job_api
signal_url            TEXT
signal_date           TEXT                    -- datum van het event zelf
detected_at           TEXT DEFAULT (datetime('now'))

signal_score          INTEGER                 -- Tier 1: 70–100 · Tier 2: 55 · Tier 3: 45
signal_hash           TEXT UNIQUE NOT NULL    -- dedup: domain + type + date

status                TEXT DEFAULT 'new'
-- new | qualified | used | expired | archived

used_in_email_id      INTEGER                 -- welke email gebruikte dit signaal
```

### Tabel: leads *(contactpersonen — gekoppeld aan company)*
```sql
id                    INTEGER PRIMARY KEY
company_id            INTEGER NOT NULL REFERENCES companies(id)
company_domain        TEXT NOT NULL           -- denormalized voor snelheid

-- Identiteit
first_name            TEXT NOT NULL
last_name             TEXT NOT NULL
email                 TEXT NOT NULL UNIQUE
linkedin_url          TEXT

-- Functie
job_title             TEXT NOT NULL
seniority             TEXT                    -- c_level | vp | director | manager

-- Scoring
priority_score        INTEGER                 -- gecombineerde score 1–100
signal_id             INTEGER REFERENCES signals(id)  -- het signaal dat deze lead activeerde

-- Lifecycle
status                TEXT DEFAULT 'contact_found'
-- contact_found | signal_ready | pending_review | approved | sent |
-- in_conversation | replied | not_now | dormant | unsubscribed | archived

-- GDPR
unsubscribe_token     TEXT UNIQUE             -- UUID

-- Dedup
lusha_id              TEXT UNIQUE
duplicate_flag        INTEGER DEFAULT 0

-- Timestamps
found_via_lusha_at    TEXT
updated_at            TEXT DEFAULT (datetime('now'))
```

### Tabel: emails
```sql
id                    INTEGER PRIMARY KEY
lead_id               INTEGER NOT NULL REFERENCES leads(id)
company_id            INTEGER NOT NULL REFERENCES companies(id)
signal_id             INTEGER REFERENCES signals(id)

subject               TEXT NOT NULL
body_text             TEXT NOT NULL
sequence_step         INTEGER NOT NULL DEFAULT 1   -- 1 | 2 | 3
trigger_type          TEXT
-- initial | opens_3x | link_click | no_activity_7d

-- Review
slack_ts              TEXT                    -- Slack message timestamp
review_status         TEXT DEFAULT 'pending'
-- pending | approved | auto_sent | edited | skipped

-- Verzending
status                TEXT DEFAULT 'draft'
-- draft | queued | sent | failed | bounced

scheduled_at          TEXT
sent_at               TEXT
message_id            TEXT UNIQUE             -- SMTP Message-ID
tracking_pixel        TEXT UNIQUE             -- UUID voor open tracking

created_at            TEXT DEFAULT (datetime('now'))
updated_at            TEXT DEFAULT (datetime('now'))
```

### Tabel: events *(immutable — nooit updaten, alleen appenden)*
```sql
id                    INTEGER PRIMARY KEY
email_id              INTEGER NOT NULL REFERENCES emails(id)
lead_id               INTEGER NOT NULL REFERENCES leads(id)
company_id            INTEGER NOT NULL REFERENCES companies(id)

event_type            TEXT NOT NULL
-- open | click | reply | bounce | unsubscribe

occurred_at           TEXT DEFAULT (datetime('now'))
meta                  TEXT                    -- JSON: url, user_agent, etc.
```

### Tabel: replies
```sql
id                    INTEGER PRIMARY KEY
lead_id               INTEGER NOT NULL REFERENCES leads(id)
company_id            INTEGER NOT NULL REFERENCES companies(id)
email_id              INTEGER REFERENCES emails(id)

raw_body              TEXT NOT NULL
classification        TEXT NOT NULL
-- interested | not_now | out_of_office | wrong_person | unsubscribe | referral | other

sentiment             TEXT                    -- positive | neutral | negative
confidence            REAL                    -- 0.0–1.0

slack_alerted         INTEGER DEFAULT 0
received_at           TEXT DEFAULT (datetime('now'))
```

### Tabel: unsubscribe_log
```sql
id                    INTEGER PRIMARY KEY
lead_id               INTEGER NOT NULL REFERENCES leads(id)
company_id            INTEGER NOT NULL REFERENCES companies(id)
token                 TEXT NOT NULL
method                TEXT NOT NULL           -- link | reply | manual
unsubscribed_at       TEXT DEFAULT (datetime('now'))
```

### Tabel: api_usage *(kostenbeheer)*
```sql
id                    INTEGER PRIMARY KEY
service               TEXT NOT NULL
-- lusha | anthropic | crunchbase | google_rss | job_api | firecrawl

calls_today           INTEGER DEFAULT 0
cost_today_eur        REAL DEFAULT 0.0
date                  TEXT NOT NULL           -- YYYY-MM-DD
```

### Indexen
```sql
CREATE INDEX idx_companies_status      ON companies(status);
CREATE INDEX idx_companies_next_scan   ON companies(next_scan_at);
CREATE INDEX idx_companies_domain      ON companies(domain);
CREATE INDEX idx_signals_company       ON signals(company_id);
CREATE INDEX idx_signals_hash          ON signals(signal_hash);
CREATE INDEX idx_signals_status        ON signals(status);
CREATE INDEX idx_leads_company         ON leads(company_id);
CREATE INDEX idx_leads_status          ON leads(status);
CREATE INDEX idx_emails_lead           ON emails(lead_id);
CREATE INDEX idx_emails_status         ON emails(status);
CREATE INDEX idx_emails_scheduled      ON emails(scheduled_at);
CREATE INDEX idx_events_lead           ON events(lead_id);
CREATE INDEX idx_events_type           ON events(event_type);
```

---

## 11. Dagelijks job schema

```
07:00  signal_discovery.py
       └─ Tier 1: Scan Crunchbase voor funding events (afgelopen 7 dagen)
       └─ Tier 1: Scan Google News RSS voor bedrijfsnieuws
       └─ Tier 1: Scan LinkedIn Jobs / Indeed voor hiring spikes + data vacatures
       └─ Dedup op signal_hash — sla alleen nieuwe signalen op
       └─ Tier 2: check companies waar days_in_universe >= 14
                  AND last_contacted_at IS NULL AND tier2_sent_at IS NULL
                  → genereer icp_match signaal via Claude (industry + size + country)
       └─ Tier 3: check companies waar days_in_universe >= 30
                  AND last_contacted_at IS NULL AND tier3_sent_at IS NULL
                  → genereer website_observation signaal via Claude (website_summary)
       └─ Pauzeer: companies waar days_in_universe >= 45 AND last_contacted_at IS NULL
                  → company.status = 'paused' · geen nieuwe signalen aanmaken
       └─ Output: nieuwe rijen in signals tabel (status = 'new')

07:30  company_detection.py
       └─ Haal signals op met status = 'new'
       └─ Per signaal: check of company al in DB zit
       └─ ICP check: geo · industry · grootte · contact limit
       └─ ICP pass → company.status = 'qualified' · signal.status = 'qualified'
       └─ ICP fail → company.status = 'not_qualified' · signal.status = 'archived'
       └─ Verrijk company data via Crunchbase + Firecrawl (indien niet gecached)

08:00  contact_discovery.py
       └─ Haal qualified signals op (signal.status = 'qualified')
       └─ Per company: check contact limit (max 2 actief per 30 dagen)
       └─ Lusha lookup: zoek contactpersoon op doeltitel (prioriteit volgorde)
       └─ Contact gevonden → lead aanmaken in leads tabel
       └─ Geen contact → company.status = 'no_contact' · retry in 30 dagen
       └─ Dedup: email check · normalized_company check

08:30  qualification_agent.py
       └─ Bereken priority_score voor nieuwe leads (Tier 1: score-drempel actief)
       └─ Exponentiële timing decay op signaal ouderdom
       └─ Tier 1 ≥ 85 → signal_ready (mode 2 — auto-send)
       └─ Tier 1 70–84 → signal_ready (mode 1 — Slack review)
       └─ Tier 1 < 70 → dormant
       └─ Tier 2 (icp_match) → altijd signal_ready mode 1
       └─ Tier 3 (website_observation) → altijd signal_ready mode 1

09:00  personalization_agent.py
       └─ Haal signal_ready leads op
       └─ Raadpleeg companies tabel voor geheugen (last_contacted_at etc.)
       └─ Raadpleeg laatste 20 openingszinnen uit emails tabel
       └─ Genereer email via Claude API
       └─ Quality check (signaal, lengte, buzzwords, naam, opening uniek)
       └─ Mode 1 → Slack Block Kit voor review
       └─ Mode 2 → direct naar send queue

09:00– Slack review (jij) — mode 1 leads
10:00  └─ [Approve] → status: approved · ingepland
       └─ [Edit] → tekst aanpassen → opnieuw posten
       └─ [Skip] → status: dormant

10:00  send_scheduler.py
       └─ Check bounce_rate_today > 5% → pauzeer + alert
       └─ Bereken dagelijkse limiet (warmup schema)
       └─ Bereken geo-quota per regio
       └─ Check company contact limit
       └─ Random verzendtijdstip 08:45–10:15 lokale tijd
       └─ Verzend via Gmail SMTP
       └─ Update companies tabel (last_contacted_at · last_email_subject)
       └─ Update api_usage tabel

14:00  behavior_triggers.py
       └─ Skip: in_conversation · unsubscribed
       └─ Check 3× opens zonder reply → follow-up dag 3
       └─ Check link click → follow-up zelfde dag
       └─ Check 7 dagen stilte → breakup email
       └─ Genereer follow-up via Personalization Agent

17:00  conversation_agent.py
       └─ Gmail IMAP inbox scan
       └─ Gmail Sent folder scan (outbound threading)
       └─ Classificeer replies via Claude API
       └─ Sentiment analyse
       └─ Update lead status + companies geheugen
       └─ not_now positief → hercheck 90 dagen
       └─ not_now neutraal → hercheck 180 dagen
       └─ Slack alert: interested · referral · other

17:30  dormant_scanner.py
       └─ Update next_scan_at voor companies in monitoring
       └─ Archiveer companies zonder signaal na 6 maanden
       └─ Rapporteer pipeline status

23:55  daily_digest.py → Slack #digest
       ┌──────────────────────────────────────────────┐
       │ SalesAgent V4 — 16 maart 2026                │
       │                                              │
       │ Signalen & bedrijven                         │
       │   Signalen gevonden:         18              │
       │   Bedrijven gekwalificeerd:   8              │
       │   Contacten gevonden (Lusha): 7              │
       │   Emails verstuurd:           6              │
       │     NL: 4  |  NO: 1  |  DE: 1               │
       │   Auto-sent (mode 2):         2              │
       │   Via review (mode 1):        4              │
       │                                              │
       │ Engagement                                   │
       │   Opens vandaag:             11              │
       │   Clicks:                     1              │
       │   Replies:                    1 (interested) │
       │                                              │
       │ Kosten vandaag                               │
       │   Lusha (7 credits):         €0.35           │
       │   Claude (14 calls):         €0.14           │
       │   Overig:                    €0.05           │
       │   Totaal:                    €0.54           │
       │                                              │
       │ Pipeline gezondheid                          │
       │   Bedrijven gemonitord:     312              │
       │   Dormant leads:             89              │
       │   Bounce rate:             0.8% ✓           │
       │   Errors:                    0              │
       └──────────────────────────────────────────────┘
```

---

## 12. Kosten & limieten

### Maandelijkse schatting — V4 vs V3 vergelijking

| Service | V3 (persoon-eerst) | V4 (signaal-eerst) | Besparing |
|---------|-------------------|-------------------|-----------|
| Lusha | ~€22 (440 credits) | ~€7 (140 credits) | **68%** |
| Claude | ~€9 | ~€6 | 33% |
| Crunchbase | €0–15 | €0–15 | — |
| Google News RSS | €0 | €0 | — |
| LinkedIn Jobs API | €0–5 | €0–5 | — |
| Gmail | €0 | €0 | — |
| **Totaal** | **~€31–51** | **~€13–33** | **~55%** |

> De besparing op Lusha ontstaat doordat je in V4 alleen een credit gebruikt
> als een bedrijf al een signaal heeft én door de ICP check is gekomen.
> In V3 verbruikte je credits voor iedereen in de Lusha pull,
> ook als ze nooit een email kregen.

### Hard caps in config.py
```python
# Budget
DAILY_BUDGET_EUR          = 3.00   # stop pipeline als dagbudget overschreden

# API limieten
LUSHA_DAILY_CAP           = 15     # max credits per dag (V4: lager dan V3)
ANTHROPIC_DAILY_CAP       = 40
FIRECRAWL_MONTHLY_CAP     = 500    # gratis tier

# Pipeline logica
COMPANY_CONTACT_LIMIT     = 2      # max actieve leads per bedrijf per 30 dagen
AUTO_SEND_THRESHOLD       = 0      # 0 = altijd review, 85 = auto-send aan
BOUNCE_RATE_THRESHOLD     = 0.05   # 5% → pauzeer verzending

# Timing
PIPELINE_START_DATE       = '2026-03-16'
WARMUP_SCHEDULE           = {1: 5, 2: 15, 3: 30, 4: 50}
SEND_WINDOW_START         = '08:45'
SEND_WINDOW_END           = '10:15'

# Geo
GEO_DISTRIBUTION          = {
    'NL': 0.60,
    'NO': 0.083, 'DK': 0.083, 'SE': 0.083,
    'DE': 0.05,  'AT': 0.05,  'CH': 0.05
}

# ICP
ICP_MIN_EMPLOYEES         = 250
ICP_COUNTRIES             = ['NL', 'DE', 'AT', 'CH', 'NO', 'DK', 'SE']
ICP_INDUSTRIES            = ['manufacturing', 'retail', 'healthcare',
                             'financial_services']
ICP_TITLES                = ['CDO', 'Chief Data Officer', 'Head of Analytics',
                             'Head of Data', 'CTO', 'COO', 'VP Strategy',
                             'VP Operations', 'Head of Operations']
```

---

## 13. Tech stack & projectstructuur

### Dependencies
```
Python 3.11+
APScheduler           # retry logic, persistent jobs, cron syntax
python-dotenv         # .env loading
pytz                  # timezone conversies
anthropic             # Claude Sonnet 4 — alle agents
smtplib               # Gmail SMTP (verzenden)
imaplib               # Gmail IMAP (inbox + sent folder lezen)
email                 # MIME message opbouw
requests              # HTTP: Crunchbase · job APIs
feedparser            # Google News RSS parsing
beautifulsoup4        # HTML parsing
firecrawl             # website content extraction
slack_sdk             # Slack Block Kit
datasette             # read-only browser UI op SQLite database
flask                 # web dashboard (monitoring/dashboard.py)
```

### Projectstructuur
```
salesagent/
├── config.py                        # alle settings + caps
├── orchestrator.py                  # entry point + APScheduler
│
├── app/
│   ├── core/
│   │   ├── database.py              # schema + SQLite verbinding
│   │   └── scheduler.py            # APScheduler configuratie
│   │
│   ├── pipeline/                    # ACTIEVE LEGACY STAPPEN
│   │   ├── signal_discovery.py      # Stap 1: signalen vinden (T1/T2/T3)
│   │   ├── company_detection.py     # Stap 2: ICP check
│   │   ├── contact_discovery.py     # Stap 3: Lusha lookup
│   │   └── qualification_agent.py  # Stap 4: priority_score + tier routing
│   │
│   ├── pipeline_v2/
│   │   └── prospecting/
│   │       └── flow.py             # Stap 0: company universe bouwen
│   │
│   ├── agents/                      # INTELLIGENCE LAAG
│   │   ├── personalization_agent.py # email schrijven op signaal
│   │   ├── orchestration_agent.py   # mode 1/2, quota, timing
│   │   ├── signal_agent.py          # behavior tracking
│   │   └── conversation_agent.py   # replies + sentiment
│   │
│   └── modules/                     # OPERATIONELE LAAG
│       ├── behavior_triggers.py     # follow-up logica
│       ├── dormant_scanner.py       # hercheck schema
│       └── unsubscribe_handler.py   # GDPR opt-out
│
├── mailing/
│   ├── email_sender.py              # Gmail SMTP + bounce handling
│   ├── generate_outreach.py         # Claude API wrapper
│   └── tracking_utils.py           # pixel + link tracking
│
├── monitoring/
│   ├── daily_digest.py              # Slack dagrapport
│   ├── cost_tracker.py              # api_usage bijhouden
│   ├── health_check.py             # pipeline status alerts
│   └── dashboard.py                # web dashboard (Flask, lokaal poort 5000)
│
├── data/
│   └── salesagent_v4.db
├── logs/
├── .env
├── requirements.txt
└── test_pipeline.py
```

---

## 14. Bouwvolgorde

### Fase 0 — Fundament *(week 1)*
Database schema + basis infrastructure

- [ ] V4 database schema aanmaken (companies + signals + leads + alle tabellen)
- [ ] APScheduler configuratie (vervangt schedule)
- [ ] config.py met alle V4 settings
- [ ] normalized_company utility functie
- [ ] api_usage tabel + cost_tracker.py
- [ ] prospecting_v2 flow — company universe bouwen vanuit seeds + search
- [ ] Initiële company universe vullen via prospecting v2
- [ ] test_pipeline.py basis (schema validatie, import checks)

### Fase 1 — De 4-staps pipeline *(week 2–3)*
Dit is de kern van V4. Bouw in volgorde.

- [ ] signal_discovery.py — Tier 1 (Crunchbase + Google News RSS + job APIs)
- [ ] company_detection.py (ICP filter + Firecrawl enrichment)
- [ ] contact_discovery.py (Lusha lookup op company_domain + functietitel)
- [ ] qualification_agent.py (priority_score + tier routing)
- [ ] days_in_universe tracker in companies tabel (dagelijks ophogen)
- [ ] signal_discovery.py — Tier 2 fallback (icp_match generator)
- [ ] signal_discovery.py — Tier 3 fallback (website_observation generator)
- [ ] Pauzeer logica (45 dagen zonder contact → company.status = paused)
- [ ] End-to-end test: Tier 1 signaal → bedrijf → contact → score
- [ ] End-to-end test: Tier 2 fallback na 14 dagen → Slack review

### Fase 2 — Email laag *(week 4)*

- [ ] personalization_agent.py (signaal-gebaseerde email + quality check)
- [ ] orchestration_agent.py (mode 1 + mode 2, geo-quota, company limit)
- [ ] email_sender.py (Gmail SMTP + warmup schema + bounce handling)
- [ ] tracking_utils.py (pixel + link tracking)
- [ ] generate_outreach.py (Claude API wrapper met buzzword filter)
- [ ] Slack Block Kit review flow (mode 1)
- [ ] Random send window (08:45–10:15)

### Fase 3 — Engagement & replies *(week 5)*

- [ ] behavior_triggers.py (3x open · link click · 7d stilte)
- [ ] conversation_agent.py (Gmail IMAP + classificatie + sentiment)
- [ ] Outbound threading (Sent folder scan)
- [ ] GDPR unsubscribe handler (Vercel endpoint + audit log)
- [ ] dormant_scanner.py (hercheck schema per company)

### Fase 4 — Monitoring & compliance *(week 6)*

- [ ] daily_digest.py (Slack dagrapport)
- [ ] health_check.py (bounce alarm + API cap alerts)
- [ ] Bounce rate protection (>5% → pauzeer)
- [ ] dashboard.py (Flask web dashboard — pipeline · kosten · gezondheid)
- [ ] Datasette setup (`pip install datasette · datasette salesagent_v4.db`)
- [ ] Datasette queries documenteren (standaard filters per tabel)
- [ ] test_pipeline.py volledig (alle agents gemockt)
- [ ] SPF + DKIM + DMARC validatie checklist

### Fase 5 — Kalibratie & optimalisatie *(week 7+)*

- [ ] Eerste 2 weken live draaien in mode 1 (alles review)
- [ ] Score kalibratie op basis van reply data
- [ ] Auto-send mode activeren (AUTO_SEND_THRESHOLD = 85)
- [ ] A/B testing email varianten
- [ ] Fase 2 signalen toevoegen (leadership change · overname)
- [ ] PostgreSQL migratie als actieve companies > 5.000

---

## 15. Verwachte resultaten

```
Volume:    5–10 emails per dag
Methode:   signaalgedreven, niet bulk

Reply rate benchmarks (realistisch):
  Spray email       → 0.5–1%
  Goede targeting   → 2–4%
  Signaalgedreven   → 3–6%   ← conservatieve schatting V4

Met dit systeem (7 emails/dag × 3–6%):
  → 0.2–0.4 relevante replies per dag
  → ~6–10 kwalitatieve replies per maand

Kosten per reply (schatting):
  Totale maandkosten ~€20 ÷ 8 replies = €2.50 per reply

Tier impact op reply rate (verwachting):
  Tier 1 (hard signaal)    → 5–8%
  Tier 2 (ICP-haak)        → 2–3%
  Tier 3 (website-haak)    → 1–2%

Voor enterprise B2B sales: 6–10 kwalitatieve replies per maand
bij dit volume is een uitstekend resultaat.

Dat is het resultaat van signaal-eerst architectuur.
Precisie, niet volume.

Strategische waarde die opbouwt over tijd:
  Na 3 maanden:   duizenden signalen + reply data per signaaltype
  Na 6 maanden:   proprietary inzicht — welke signalen converteren per industrie
  Na 12 maanden:  private signal database die je systeem automatisch beter maakt
```

---

## 15. Dashboard & database toegang

### Web dashboard — `monitoring/dashboard.py`
Flask app die lokaal draait op poort 5000. Geen externe hosting nodig.
Start met: `python monitoring/dashboard.py`

**Wat het toont:**

| Sectie | Inhoud |
|--------|--------|
| Pipeline vandaag | Bedrijven in review · verstuurd · overgeslagen · scores |
| Signalen | Tier 1/2/3 verdeling · nieuwste signalen per bedrijf |
| Kosten | Per service · dagbudget verbruik · maandoverzicht |
| Gezondheid | Bounce rate · laatste job tijdstip · errors · pending review count |
| Replies | Recente replies met classificatie en sentiment |

**Toegang beveiligen (optioneel):**
```python
# In dashboard.py — voeg toe als je het exposed host
from functools import wraps
from flask import request, Response

def require_auth(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        auth = request.authorization
        if not auth or auth.password != os.getenv('DASHBOARD_PASSWORD'):
            return Response('Unauthorized', 401,
                {'WWW-Authenticate': 'Basic realm="SalesAgent"'})
        return f(*args, **kwargs)
    return decorated
```

---

### Datasette — volledige database in je browser

Datasette geeft je een read-only browser interface op de volledige SQLite
database. Geen code schrijven, geen SQL kennis vereist voor basis gebruik.

**Starten:**
```bash
pip install datasette
datasette salesagent_v4.db --open
# → opent http://localhost:8001 in je browser
```

**Handige standaard queries — kopieer deze in Datasette:**

*Waarom heeft bedrijf X nooit een email gekregen?*
```sql
SELECT domain, name, status, icp_qualified, days_in_universe,
       last_signal_at, tier2_sent_at, tier3_sent_at
FROM companies
WHERE domain = 'bedrijf.nl'
```

*Welke signalen converteren het best?*
```sql
SELECT s.signal_type,
       COUNT(DISTINCT e.id) as emails_sent,
       COUNT(DISTINCT r.id) as replies,
       ROUND(COUNT(DISTINCT r.id) * 100.0 / COUNT(DISTINCT e.id), 1) as reply_rate
FROM signals s
JOIN emails e ON e.signal_id = s.id
LEFT JOIN replies r ON r.email_id = e.id
WHERE e.status = 'sent'
GROUP BY s.signal_type
ORDER BY reply_rate DESC
```

*Alle leads die pending review zijn:*
```sql
SELECT l.first_name, l.last_name, l.job_title,
       c.name as company, l.priority_score,
       e.subject, e.created_at
FROM leads l
JOIN companies c ON c.id = l.company_id
JOIN emails e ON e.lead_id = l.id
WHERE e.review_status = 'pending'
ORDER BY l.priority_score DESC
```

*Kosten deze maand per service:*
```sql
SELECT service,
       SUM(calls_today) as total_calls,
       ROUND(SUM(cost_today_eur), 2) as total_eur
FROM api_usage
WHERE date >= date('now', 'start of month')
GROUP BY service
ORDER BY total_eur DESC
```

*Bedrijven al lang in universe zonder contact:*
```sql
SELECT name, domain, country, industry, employee_count,
       days_in_universe, status
FROM companies
WHERE last_contacted_at IS NULL
  AND days_in_universe > 30
  AND status = 'qualified'
ORDER BY days_in_universe DESC
LIMIT 20
```

---

## 17. Open vragen

| # | Vraag | Advies | Beslis voor |
|---|-------|--------|-------------|
| 1 | Crunchbase: gratis tier of betaald? | Gratis tier = 200 calls/mnd, voldoende voor MVP | Fase 1 |
| 2 | LinkedIn Jobs: officiële API of job scraper? | Officiële API indien beschikbaar, anders Apify | Fase 1 |
| 3 | Unsubscribe endpoint: Vercel of eigen VPS? | Vercel serverless — nul overhead, gratis | Fase 3 |
| 4 | Slack kanalen: één of drie? | Drie: #review · #alerts · #digest | Fase 2 |
| 5 | Auto-send: na hoeveel weken activeren? | Na 4–6 weken live + score kalibratie | Fase 5 |
| 6 | PostgreSQL: wanneer migreren? | Bij >5k actieve companies in monitoring | Fase 5 |
| 7 | Proxycurl: toevoegen voor LinkedIn contact data? | Alleen als Lusha te weinig matches geeft | Fase 5 |
| 8 | Tweede verzendkanaal (LinkedIn DM)? | Evalueer na bewezen email resultaten | Na Fase 5 |

---

*Dit document is de single source of truth voor SalesAgent V4.*
*Geef dit mee aan Claude Code bij elke nieuwe bouwsessie als context.*
*Update versienummer + datum bij elke architectuurbeslissing.*

**Versie:** 4.6 | **Laatste update:** 16 maart 2026
