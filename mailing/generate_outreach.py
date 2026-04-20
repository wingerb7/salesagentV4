"""
SalesAgent V4 — Email Generation Module

Wrapper around Claude API for signal-based email writing.

Owns copy construction and copy-safe degradation for already-routed outreach
context. This module is not the source of truth for company validity or broad
signal validity upstream.

Input: Lead + Signal context
Output: (subject, body, variant) as JSON

Claude generates emails that:
  1. Open with the signal (not the pitch)
  2. Explain relevance to prospect's role
  3. Single CTA: 15-min call
  4. Human tone, no buzzwords
  5. Max 120 words

Forbidden words filter (prevents regeneration):
  synergy, leverage, deep dive, reach out, touch base, etc.
"""

import json
import os
import re
import sys
from typing import Tuple

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from config import (
    ANTHROPIC_API_KEY,
    COUNTRY_EMAIL_LANGUAGE,
    DEFAULT_ICP_SEGMENT,
    EMAIL_MAX_LENGTH_INITIAL,
    FORBIDDEN_EMAIL_WORDS,
    ICP_SEGMENTS,
    TEST_MODE,
)
from app.pipeline_v2.prospecting.normalization import resolve_company_segment
from app.core.database import get_connection
from mailing.signal_copy_helpers import (
    has_signal_mention as shared_has_signal_mention,
    prepare_signal_hook_summary,
    resolve_signal_hook_summary,
    summary_mentions_company as shared_summary_mentions_company,
)

try:
    from anthropic import Anthropic
except ImportError:
    Anthropic = None


EMAIL_MODEL = "claude-sonnet-4-20250514"

SYSTEM_PROMPT = """You are an expert B2B copywriter writing on behalf of Bart at AnalytixPower.

About AnalytixPower:
We help large companies (250+ employees) build and implement data platforms and AI platforms that actually work in production — not just strategy, but hands-on execution and delivery.

Proof point you may use:
"Without the support of Analytix Power, we could not have realized our vision. We lacked the skills, expertise, and capabilities to see it through."
— Head of Advanced Business Analytics, Nationale Nederlanden

Writing rules:
- Write like a sharp human consultant, not like a marketing automation tool.
- Keep the tone professional, calm, concise, and peer-to-peer.
- Do not use hype, buzzwords, or exaggerated claims.
- Never mention another company unless it is explicitly provided as a proof point.
- Never invent news, acquisitions, business events, results, growth figures, priorities, or initiatives.
- Only use company-specific signals if they are clearly about the target company.
- If the outreach reason is vague, weak, or not clearly company-specific, use a general industry/company observation instead of inventing specifics.
- The outreach reason must be referenced naturally in the first or second sentence.
- The email must feel relevant to the contact's role and company.
- Keep it short, concrete, and believable.
"""
MAX_SUBJECT_WORDS = 8
NUMERIC_CLAIM_PATTERNS = (
    r"\b\d+(?:\.\d+)?\s?%",
    r"\b\d+(?:\.\d+)?x\b",
    r"\b(?:increase|decrease|improve|improved|boost|reduce|reduced|cut|save|saved)\b.{0,30}\b\d+",
    r"\b\d+.{0,20}\b(?:faster|slower|better|cheaper|more efficient|lower cost|higher roi)\b",
)
SAFE_GENERIC_SIGNAL_HOOK = (
    "I've been seeing more companies invest in strengthening their data platforms "
    "and execution capabilities."
)
SAFE_GENERIC_SIGNAL_HOOK_NL = (
    "Ik zie steeds meer organisaties investeren in sterkere dataplatformen "
    "en uitvoering tot in productie."
)
GLOBAL_ROLE_MARKERS = (
    "global",
    "group",
    "international",
    "vice president",
    "vp",
    "chief",
)
TECH_ROLE_MARKERS = (
    "cio",
    "cto",
    "chief information officer",
    "chief technology officer",
    "information technology",
    "it",
    "platform",
    "architecture",
    "engineering",
    "infrastructure",
)
DATA_ROLE_MARKERS = (
    "cdo",
    "chief data officer",
    "data",
    "analytics",
    "reporting",
    "business intelligence",
    "bi",
    "finance",
    "fp&a",
    "controller",
    "insight",
)
DUTCH_COMPANY_KEYWORDS = {"ing", "rabobank", "abn", "asml", "kpn", "ahold", "bol", "coolblue"}
DUTCH_NAME_SIGNALS = {"marcel", "jan", "peter", "willem", "jeroen", "stijn", "bart", "bas", "maarten", "sven", "tim"}
SEGMENT_MESSAGING = {
    "mid_market": {
        "problem_frame_en": (
            "Frame the problem around moving from fragmented manual reporting and spreadsheet-heavy work "
            "toward a usable data foundation, clearer prioritization, and a pragmatic first step without "
            "turning it into a heavy transformation programme."
        ),
        "problem_frame_nl": (
            "Frame het probleem rond de stap van versnipperde rapportages en handmatig werk naar een "
            "bruikbare datagrondslag, meer overzicht en een pragmatische eerste stap zonder zwaar programma."
        ),
        "tone_en": "Direct, concrete, pragmatic, less corporate, and quicker toward a practical first step.",
        "tone_nl": "Direct, concreet, pragmatisch, minder corporate en sneller naar een praktische eerste stap.",
        "value_prop_en": (
            "We usually help teams move from fragmented reporting and manual work toward a usable data foundation, "
            "clearer prioritization, a pragmatic first step, and a scalable base without launching a heavy programme."
        ),
        "value_prop_nl": (
            "We helpen teams meestal van versnipperde rapportages en handmatig werk naar een bruikbare "
            "datagrondslag, meer prioritering en een schaalbare eerste stap zonder zwaar programma."
        ),
    },
    "multinational": {
        "problem_frame_en": (
            "Frame the problem around governance across domains, business units, or countries; standardisation "
            "without central bottlenecks; platform operating model; ownership; reliability; and scale."
        ),
        "problem_frame_nl": (
            "Frame het probleem rond governance over domeinen, business units of landen heen; standaardisatie "
            "zonder centrale verstikking; platform-operating-model; eigenaarschap; betrouwbaarheid; en schaal."
        ),
        "tone_en": "More structural and senior, with less quick-fix language and more emphasis on setting the model up well.",
        "tone_nl": "Iets zwaarder en structureler, met minder quick-fix taal en meer nadruk op het model goed inrichten.",
        "value_prop_en": (
            "We usually help enterprise teams put governance, ownership, and platform operating models in place "
            "so delivery stays consistent across domains without central bottlenecks."
        ),
        "value_prop_nl": (
            "We helpen enterprise teams meestal governance, eigenaarschap en platform-operating-modellen neer te zetten "
            "zodat delivery consistent blijft over domeinen heen zonder centrale verstikking."
        ),
    },
}


def _email_domain(email: str) -> str:
    value = (email or "").strip().lower()
    if "@" not in value:
        return ""
    return value.rsplit("@", 1)[-1]


def _has_any_marker(text: str, markers: tuple[str, ...]) -> bool:
    lowered = (text or "").lower()
    for marker in markers:
        candidate = marker.lower()
        if len(candidate) <= 3:
            if re.search(rf"\b{re.escape(candidate)}\b", lowered):
                return True
            continue
        if candidate in lowered:
            return True
    return False


def _is_likely_dutch_contact(lead: dict, company: dict) -> bool:
    """Heuristic override for clearly Dutch companies with likely Dutch contact names."""
    company_name = (company.get("name") or "").strip().lower()
    first_name = (lead.get("first_name") or "").strip().lower()
    last_name = (lead.get("last_name") or "").strip().lower()

    if not company_name:
        return False

    company_matches = _has_any_marker(company_name, tuple(DUTCH_COMPANY_KEYWORDS))
    if not company_matches:
        return False

    if first_name in DUTCH_NAME_SIGNALS:
        return True

    return re.search(r"\b(van|de|den)\b", last_name) is not None


def _summary_mentions_company(signal_summary: str, company_name: str) -> bool:
    return shared_summary_mentions_company(signal_summary, company_name)


def _has_signal_mention(signal_type: str, signal_summary: str, body_text: str) -> bool:
    return shared_has_signal_mention(signal_type, signal_summary, body_text)


def _resolve_language(lead: dict, company: dict) -> str:
    """Choose output language using simple lead+company heuristics."""
    country = (company.get("country") or "").upper()
    email_domain = _email_domain(lead.get("email", ""))
    role = (lead.get("job_title") or "").strip().lower()

    if _is_likely_dutch_contact(lead, company):
        return "Dutch"

    if country == "NL" or email_domain.endswith(".nl"):
        if _has_any_marker(role, GLOBAL_ROLE_MARKERS):
            return "English"
        return "Dutch"

    return COUNTRY_EMAIL_LANGUAGE.get(country, "English")


def _company_segment(company: dict) -> str:
    """Use upstream `icp_segment` when present, then shared fallback resolution."""
    explicit = (company.get("icp_segment") or "").strip().lower()
    if explicit in ICP_SEGMENTS:
        return explicit
    return resolve_company_segment(company, default_segment=DEFAULT_ICP_SEGMENT)


def _segment_messaging(company: dict, language: str) -> tuple[str, dict]:
    segment = _company_segment(company)
    return segment, SEGMENT_MESSAGING.get(segment, SEGMENT_MESSAGING[DEFAULT_ICP_SEGMENT])


def _safe_role_based_hook(lead: dict, company: dict, language: str) -> str:
    """Return a safe observation anchored in the contact's responsibility area."""
    company_name = (company.get("name") or "your team").strip()
    role = (lead.get("job_title") or "").strip().lower()

    if language == "Dutch":
        if _has_any_marker(role, TECH_ROLE_MARKERS):
            return (
                f"Gezien uw rol bij {company_name} vermoed ik dat platformbetrouwbaarheid, "
                "uitvoering over teams heen en delivery tot in productie praktische prioriteiten blijven."
            )
        if _has_any_marker(role, DATA_ROLE_MARKERS):
            return (
                f"Gezien uw rol bij {company_name} vermoed ik dat betrouwbare datagrondslagen, "
                "rapportagebetrouwbaarheid en helder eigenaarschap van businesslogica blijvend belangrijk zijn."
            )
        return (
            f"Gezien uw rol bij {company_name} vermoed ik dat betrouwbare datagrondslagen "
            "en uitvoering tot in productie een terugkerende prioriteit blijven."
        )

    if _has_any_marker(role, TECH_ROLE_MARKERS):
        return (
            f"Given your role at {company_name}, I imagine platform reliability, "
            "execution across teams, and delivery into production remain practical priorities."
        )
    if _has_any_marker(role, DATA_ROLE_MARKERS):
        return (
            f"Given your role at {company_name}, I imagine trusted data foundations, "
            "reporting reliability, and clear ownership of business logic remain ongoing priorities."
        )
    if company_name:
        return (
            f"Given your role at {company_name}, I imagine reliable data foundations "
            "and turning delivery priorities into production work remains an ongoing priority."
        )
    return SAFE_GENERIC_SIGNAL_HOOK


def _opening_from_hook(hook: str) -> str:
    """Normalize a hook into a clean opening sentence for deterministic fallback emails."""
    cleaned = (hook or "").strip()
    if not cleaned:
        return ""
    if cleaned[-1] in ".!?":
        return cleaned
    if re.match(r"^(i|we|given|gezien)\b", cleaned, flags=re.IGNORECASE):
        return f"{cleaned}."
    return f"I noticed {cleaned.rstrip('.') }."


def _signal_hook(signal: dict, company: dict, lead: dict | None = None) -> str:
    """Return the strongest safe hook available for the email opening."""
    language = _resolve_language(lead or {}, company)
    fallback = _safe_role_based_hook(lead or {}, company, language)
    if not fallback:
        fallback = SAFE_GENERIC_SIGNAL_HOOK_NL if language == "Dutch" else SAFE_GENERIC_SIGNAL_HOOK

    return resolve_signal_hook_summary(
        signal_summary=(signal.get("summary") or ""),
        company_name=(company.get("name") or ""),
        fallback_hook=fallback,
        website_summary=(company.get("website_summary") or ""),
        description=(company.get("description") or ""),
    )


def prepare_signal_hook_input(signal: dict, company: dict, lead: dict | None = None) -> str:
    """Prepare hook-ready signal copy without re-deciding upstream validity."""
    language = _resolve_language(lead or {}, company)
    fallback = _safe_role_based_hook(lead or {}, company, language)
    if not fallback:
        fallback = SAFE_GENERIC_SIGNAL_HOOK_NL if language == "Dutch" else SAFE_GENERIC_SIGNAL_HOOK

    return prepare_signal_hook_summary(
        signal_type=(signal.get("type") or ""),
        signal_summary=(signal.get("summary") or ""),
        company_name=(company.get("name") or ""),
        job_title=(lead or {}).get("job_title") or "",
        fallback_hook=fallback,
        website_summary=(company.get("website_summary") or ""),
        description=(company.get("description") or ""),
    )


def _tier_max_words(tier: int) -> int:
    if tier == 1:
        return 120
    if tier in (2, 3):
        return 120
    return EMAIL_MAX_LENGTH_INITIAL


def _fallback_email(lead: dict, signal: dict, company: dict) -> Tuple[str, str]:
    """Deterministic fallback used when Claude cannot be reached."""
    hook = _signal_hook(signal, company, lead)
    company_name = company.get("name", "your team")
    opening = _opening_from_hook(hook)
    segment, segment_messaging = _segment_messaging(company, _resolve_language(lead, company))
    language = _resolve_language(lead, company)
    value_prop = (
        segment_messaging["value_prop_nl"]
        if language == "Dutch"
        else segment_messaging["value_prop_en"]
    )
    if segment == "multinational":
        subject = f"Data governance at {company_name}"
    else:
        subject = f"Data foundations at {company_name}"
    body = (
        f"{opening}\n"
        f"{value_prop}\n\n"
        "Open to a focused 15-minute call next week?"
    )
    return subject, body


def _build_prompt(lead: dict, signal: dict, company: dict, tier: int) -> str:
    """Create Claude prompt with strict JSON output contract."""
    language = _resolve_language(lead, company)
    hook = _signal_hook(signal, company, lead)
    role_anchor = _safe_role_based_hook(lead, company, language)
    segment, segment_messaging = _segment_messaging(company, language)
    segment_problem_frame = (
        segment_messaging["problem_frame_nl"]
        if language == "Dutch"
        else segment_messaging["problem_frame_en"]
    )
    segment_tone = (
        segment_messaging["tone_nl"]
        if language == "Dutch"
        else segment_messaging["tone_en"]
    )
    max_words = _tier_max_words(tier)
    company_name = company.get("name", "").strip()
    contact_name = f"{lead.get('first_name', '')} {lead.get('last_name', '')}".strip()
    contact_role = (lead.get("job_title") or "").strip()
    website_summary = (company.get("website_summary") or company.get("description") or "").strip()[:400]
    signal_type = (signal.get("type") or "").strip()

    return f"""
Write one outbound B2B cold email in {language}.

Input context:
- Company: {company_name}
- Contact: {contact_name}
- Role: {contact_role}
- ICP segment: {segment}
- Industry: {company.get('industry', '')}
- Country: {company.get('country', '')}
- Tier: {tier}
- Signal type: {signal_type}
- Outreach reason: {hook}
- Role-context anchor: {role_anchor}
- Segment problem frame: {segment_problem_frame}
- Segment tone guidance: {segment_tone}
- Website summary: {website_summary}

Critical rules:
1. ONLY use information that is directly about {company_name}.
2. Never mention any other company in the opening observation or outreach reason.
3. Never invent news, acquisitions, growth, business results, digital initiatives, or strategic priorities.
4. If the outreach reason is vague, weak, or not clearly company-specific, do NOT make it more specific. Instead, use a safe observation tied to the contact's responsibility area and likely data/platform context.
5. The outreach reason must be referenced naturally in sentence 1 or 2.
6. Do NOT copy the outreach reason literally if it sounds robotic. Paraphrase it naturally.
7. Start from the observation, not from a generic pitch.
8. Keep it short and businesslike.
9. One clear CTA only: ask for a short 15-minute call.
10. Subject <= {MAX_SUBJECT_WORDS} words.
11. Body <= {max_words} words.
12. Avoid these words: {", ".join(FORBIDDEN_EMAIL_WORDS)}.
13. Do not use markdown.
14. Do not include a sign-off or closing (e.g. "Best,", "Kind regards,", "Bart", etc.). The email signature is added automatically.
15. Never invent statistics, percentages, or performance claims.
16. Do not include a salutation at the start (e.g. "Hi {lead.get('first_name', '')},"). Greeting is added by the sender layer.
17. Maximum 3 short paragraphs. No more.
18. Paragraph 1: one specific and believable observation tied to the contact's responsibility area at the target company.
19. Paragraph 2: one short sentence on what AnalytixPower does — implementation and delivery, not strategy slides.
20. Paragraph 3: CTA only.
21. If using the proof point, reference it in one short clause only, never as a full quote block.
22. If you are not certain the signal is truly company-specific, anchor the opening in the role-context anchor above instead of broad market language.
23. The first paragraph should feel specific to the role's responsibility area, even when the signal itself is generic.
24. Keep the email clearly consistent with the ICP segment guidance above. Do not blur mid-market and multinational problem frames.
25. For mid-market, emphasize pragmatic first steps, clearer prioritization, less manual reporting, and a scalable base without making it sound like a big transformation programme.
26. For multinational, emphasize governance, ownership, consistency across domains/business units/countries, platform operating model, and scale without central bottlenecks.
27. Segment framing should change the actual problem narrative, not just a few words in the opening.

Return only valid JSON:
{{"subject": "...", "body": "..."}}
""".strip()


def _parse_json_response(raw_text: str) -> dict:
    """Parse model output into JSON payload."""
    text = (raw_text or "").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # Try fenced JSON block first.
        fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
        if fenced:
            try:
                return json.loads(fenced.group(1).strip())
            except json.JSONDecodeError:
                pass

        # Try first JSON object candidate.
        for match in re.finditer(r"\{[\s\S]*?\}", text):
            candidate = match.group().strip()
            try:
                payload = json.loads(candidate)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict) and ("subject" in payload or "body" in payload):
                return payload

        # Fallback for slightly malformed output (e.g. extra text after JSON).
        loose_payload: dict = {}
        subject_match = re.search(
            r'"subject"\s*:\s*"((?:\\.|[^"\\])*)"',
            text,
            flags=re.IGNORECASE | re.DOTALL,
        )
        body_match = re.search(
            r'"body"\s*:\s*"((?:\\.|[^"\\])*)"',
            text,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if subject_match:
            loose_payload["subject"] = bytes(subject_match.group(1), "utf-8").decode("unicode_escape").strip()
        if body_match:
            loose_payload["body"] = bytes(body_match.group(1), "utf-8").decode("unicode_escape").strip()
        if loose_payload:
            return loose_payload

        # Fallback for plain text "Subject:" / "Body:" formatting.
        fallback_subject = re.search(r"^\s*subject\s*:\s*(.+)$", text, flags=re.IGNORECASE | re.MULTILINE)
        fallback_body = re.search(r"^\s*body\s*:\s*([\s\S]+)$", text, flags=re.IGNORECASE | re.MULTILINE)
        if fallback_subject or fallback_body:
            return {
                "subject": (fallback_subject.group(1).strip() if fallback_subject else ""),
                "body": (fallback_body.group(1).strip() if fallback_body else ""),
            }

        raise


def generate_email(
    lead: dict, signal: dict, company: dict, tier: int
) -> tuple[str, str]:
    """
    Generate email via Claude API.

    Args:
        lead: Lead data (name, title, company)
        signal: Signal data (type, summary, score)
        company: Company data (size, industry, geo, website)
        tier: Signal tier (1, 2, or 3)

    Returns:
        (subject, body) tuple
    """
    prompt = _build_prompt(lead=lead, signal=signal, company=company, tier=tier)

    if not Anthropic or not ANTHROPIC_API_KEY:
        return _fallback_email(lead, signal, company)

    try:
        client = Anthropic(api_key=ANTHROPIC_API_KEY)
        response = client.messages.create(
            model=EMAIL_MODEL,
            max_tokens=450,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": prompt}],
        )

        raw_text = response.content[0].text if response.content else ""
        payload = _parse_json_response(raw_text)

        subject = (payload.get("subject") or "").strip()
        body = (payload.get("body") or "").strip()
        return subject, body
    except Exception:
        if TEST_MODE:
            return _fallback_email(lead, signal, company)
        raise


def validate_email(subject: str, body: str, lead: dict, signal: dict) -> bool:
    """
    Validate generated email meets copy-level quality standards.

    Checks:
      - Signal mentioned in body
      - Length within limits
      - No forbidden words
      - Opening not repeated from last 20 emails

    Args:
        subject: Email subject
        body: Email body
        lead: Lead data for context
        signal: Signal data for context

    Returns:
        True if passes all checks
    """
    if not subject or not body:
        return False

    # Signal presence (alleen voor Tier 1 — Tier 2/3 hebben geen specifieke event)
    signal_type = (signal.get("type") or "").strip().lower()
    is_tier1 = signal_type not in ("icp_match", "website_observation", "no_signal_fallback")
    if is_tier1:
        if not _has_signal_mention(
            signal_type=signal_type,
            signal_summary=(signal.get("summary") or ""),
            body_text=(body or ""),
        ):
            return False

    # Word limits
    if len(subject.split()) > MAX_SUBJECT_WORDS:
        return False
    if len(body.split()) > EMAIL_MAX_LENGTH_INITIAL:
        return False

    # Forbidden words
    combined = f"{subject} {body}".lower()
    if any(word.lower() in combined for word in FORBIDDEN_EMAIL_WORDS):
        return False

    # No fabricated numeric performance claims.
    if _contains_unverified_numeric_claim(combined):
        return False

    # Opening uniqueness against last 20 emails
    opening = ""
    for line in body.splitlines():
        line = line.strip()
        if line:
            opening = line.lower()
            break

    if opening:
        conn = get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute(
                """
                SELECT body_text
                FROM emails
                WHERE body_text IS NOT NULL
                ORDER BY created_at DESC
                LIMIT 20
                """
            )
            recent_bodies = [row[0] for row in cursor.fetchall()]
        finally:
            conn.close()

        for recent in recent_bodies:
            for line in (recent or "").splitlines():
                line = line.strip()
                if line:
                    if line.lower() == opening:
                        return False
                    break

    return True


def _contains_unverified_numeric_claim(text: str) -> bool:
    """Detect likely made-up performance claims with numeric values."""
    lowered = (text or "").lower()
    if not re.search(r"\d", lowered):
        return False

    # Permit neutral CTA phrasing with 15-minute meetings.
    cleaned = re.sub(r"\b15[-\s]?minute\b", "", lowered)
    for pattern in NUMERIC_CLAIM_PATTERNS:
        if re.search(pattern, cleaned, flags=re.IGNORECASE):
            return True
    return False
