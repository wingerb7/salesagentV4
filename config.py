"""
SalesAgent V4 — Configuration
All centralized settings for the signal-first sales automation system

This is the single source of truth for all V4 constants, API keys, ICP definitions,
scoring weights, budget caps, and operational limits.

Version: 4.0
Date: 16 March 2026
"""

import os
from datetime import date, datetime
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _as_bool(value: str, default: bool = False) -> bool:
    """Parse environment boolean values safely."""
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}

# ============================================================================
# DATABASE
# ============================================================================
DB_PATH = os.path.join(BASE_DIR, "data", "salesagent_v4.db")

# ============================================================================
# MODE & ENVIRONMENT
# ============================================================================
TEST_MODE = _as_bool(os.getenv("TEST_MODE"), False)
TEST_RECIPIENT_EMAIL = (os.getenv("TEST_RECIPIENT_EMAIL") or "").strip()  # All emails go here when TEST_MODE=True
SCHEDULER_TIMEZONE = os.getenv("SCHEDULER_TIMEZONE", "Europe/Amsterdam")
PIPELINE_START_DATE = "2026-03-16"

# ============================================================================
# API KEYS & AUTHENTICATION
# ============================================================================
# LLM
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
ANTHROPIC_MODEL = "claude-sonnet-4-20250514"

# Lead enrichment & signals
LUSHA_API_KEY = os.getenv("LUSHA_API_KEY")

# Outreach
EMAIL_SENDER_ADDRESS = os.getenv("EMAIL_SENDER_ADDRESS")
EMAIL_SENDER_PASSWORD = os.getenv("EMAIL_SENDER_PASSWORD")

# CRM & Integrations
HUBSPOT_API_KEY = os.getenv("HUBSPOT_API_KEY")

# Notifications
SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL")

# Dashboard security
DASHBOARD_PASSWORD = os.getenv("DASHBOARD_PASSWORD", "dev_default_change_in_prod")

# ============================================================================
# BUDGET & COST LIMITS
# ============================================================================
DAILY_BUDGET_EUR = 12.50  # Legacy EUR compatibility only; credits/caps are active in RESOURCE_MODEL=credits
MONTHLY_BUDGET_EUR = 100.00
RESOURCE_MODEL = os.getenv("RESOURCE_MODEL", "credits").strip().lower()

# Credits / caps model
LUSHA_CREDITS_ENFORCED = _as_bool(os.getenv("LUSHA_CREDITS_ENFORCED"), True)
LUSHA_CREDITS_TOTAL = int(os.getenv("LUSHA_CREDITS_TOTAL", "1000"))
PROSPECTING_MAX_SEARCH_CALLS_PER_RUN = int(os.getenv("PROSPECTING_MAX_SEARCH_CALLS_PER_RUN", "20"))
TARGET_DAILY_EMAILS = int(os.getenv("TARGET_DAILY_EMAILS", "20"))
LUSHA_DAILY_PROSPECTING_CAP = int(os.getenv("LUSHA_DAILY_PROSPECTING_CAP", "30"))
LUSHA_DAILY_CONTACT_CAP = int(os.getenv("LUSHA_DAILY_CONTACT_CAP", "70"))
LUSHA_DAILY_CREDIT_CAP = int(os.getenv("LUSHA_DAILY_CREDIT_CAP", str(LUSHA_DAILY_PROSPECTING_CAP)))
LUSHA_COMPANY_SEARCH_CREDIT_COST = int(os.getenv("LUSHA_COMPANY_SEARCH_CREDIT_COST", "1"))
LUSHA_COMPANY_ENRICH_CREDIT_COST = int(os.getenv("LUSHA_COMPANY_ENRICH_CREDIT_COST", "1"))
LUSHA_CONTACT_SEARCH_CREDIT_COST = int(os.getenv("LUSHA_CONTACT_SEARCH_CREDIT_COST", "1"))
LUSHA_CONTACT_ENRICH_CREDIT_COST = int(os.getenv("LUSHA_CONTACT_ENRICH_CREDIT_COST", "6"))

LLM_CAP_ENFORCED = _as_bool(os.getenv("LLM_CAP_ENFORCED"), True)
LLM_DAILY_GENERATION_CAP = int(os.getenv("LLM_DAILY_GENERATION_CAP", "25"))
LLM_DAILY_PERSONALIZATION_CAP = int(os.getenv("LLM_DAILY_PERSONALIZATION_CAP", "25"))
LLM_DAILY_QUALITY_CAP = int(os.getenv("LLM_DAILY_QUALITY_CAP", "0"))

# Budget per dienst per dag (EUR) — voorkomt dat één dienst alles opeet
# Lusha: ~€0.20/credit → 10 credits = €2.00
# Claude: ~€0.002/call → 40 calls = €0.08 (goedkoop, hoge cap is fine)
DAILY_BUDGET_LUSHA_EUR = 10.00    # Max €2/dag aan Lusha credits
DAILY_BUDGET_CLAUDE_EUR = 1.50   # Max €1.50/dag aan Claude API calls

# API call caps per dag
LUSHA_DAILY_CAP = int(
    os.getenv(
        "LUSHA_DAILY_CAP",
        str(LUSHA_DAILY_PROSPECTING_CAP + LUSHA_DAILY_CONTACT_CAP),
    )
)
LUSHA_WEEKLY_PROSPECT_CAP = 200   # Max universe leads per week (gratis search)
ANTHROPIC_DAILY_CAP = 25

# ============================================================================
# EMAIL LANGUAGE SETTINGS
# ============================================================================

# Language to use per country (ISO 639-1 code)
# English is the safe default for DACH/Nordics where English is widely spoken professionally
COUNTRY_EMAIL_LANGUAGE = {
    "NL": "Dutch",
    "DE": "English",   # German companies often prefer English in B2B outreach
    "AT": "English",
    "CH": "English",
    "NO": "English",
    "DK": "English",
    "SE": "English",
}

# ============================================================================
# ICP DEFINITION & FILTERING
# ============================================================================

# Geographic scope
OUTREACH_MODE = "NL_ONLY"  # NL_ONLY | EU | ALL
OUTREACH_COUNTRY_MAP = {
    "NL_ONLY": ("NL",),
    "EU": ("NL", "DE", "AT", "CH", "NO", "DK", "SE"),
    "ALL": None,
}


def get_active_countries():
    countries = OUTREACH_COUNTRY_MAP.get(OUTREACH_MODE)
    return countries


ICP_ALLOWED_COUNTRIES = ["NL", "DE", "AT", "CH", "NO", "DK", "SE"]
ICP_COUNTRIES = ICP_ALLOWED_COUNTRIES  # Backward-compatible alias for existing pipeline modules

# Geographic distribution (quota allocation)
GEO_DISTRIBUTION = {
    "NL": 0.60,
    "NO": 0.083,
    "DK": 0.083,
    "SE": 0.083,
    "DE": 0.05,
    "AT": 0.05,
    "CH": 0.05,
}

# Company profile filters
ICP_ALLOWED_INDUSTRIES = [
    "manufacturing",
    "retail/e-commerce",
    "healthcare",
    "financial_services",
    "insurance",
    "logistics",
    "transportation",
    "consumer_goods",
    "wholesale",
    "energy",
    "utilities",
    "technology",
    "software",
    "telecommunications",
    "media",
    "pharmaceuticals",
    "life_sciences",
]
ICP_INDUSTRIES = ICP_ALLOWED_INDUSTRIES  # Backward-compatible alias for existing pipeline modules

ICP_SEGMENTS = {
    "mid_market": {
        "share": 0.65,
        "employee_min": 250,
        "employee_max": 2000,
        "label": "Mid-market",
    },
    "multinational": {
        "share": 0.35,
        "employee_min": 2000,
        "employee_max": None,
        "label": "Multinational / Enterprise",
    },
}
DEFAULT_ICP_SEGMENT = "mid_market"
ICP_MIN_EMPLOYEES = min(segment["employee_min"] for segment in ICP_SEGMENTS.values())

# Target personas (sorted by priority)
ICP_TARGET_TITLES = [
    "Chief Data Officer",
    "CDO",
    "Head of Analytics",
    "Head of Data",
    "Chief Technology Officer",
    "CTO",
    "Chief Operating Officer",
    "COO",
    "VP Strategy",
    "VP Operations",
    "Director of Operations",
    "Head of Operations",
]

# Company contact limit
COMPANY_CONTACT_LIMIT = 2  # Max active leads per company per 30 days

# Contact discovery queue scope
CONTACT_DISCOVERY_SCOPE = os.getenv("CONTACT_DISCOVERY_SCOPE", "current_run_first").strip().lower()
CONTACT_DISCOVERY_MAX_COMPANIES_PER_RUN = int(os.getenv("CONTACT_DISCOVERY_MAX_COMPANIES_PER_RUN", "10"))

# ============================================================================
# LOOKALIKE / SEED PROFILE
# ============================================================================

LOOKALIKE_ENABLED = True
LOOKALIKE_SCORE_THRESHOLD = 0.35
LOOKALIKE_SCORE_THRESHOLD_MULTINATIONAL = 0.25
PROSPECTING_ENRICH_SHORTLIST_SIZE = 20
PROSPECTING_MIN_ACCEPTED_BEFORE_ENRICH_TOPUP = 3
PROSPECTING_ADAPTIVE_ENRICH_MAX_EXTRA = 3
PROSPECTING_ADAPTIVE_ENRICH_ENABLED = True

# Backward-compatible aliases
PROSPECTING_ADAPTIVE_ENRICH_MIN_ACCEPTED = PROSPECTING_MIN_ACCEPTED_BEFORE_ENRICH_TOPUP
PROSPECTING_ADAPTIVE_ENRICH_EXTRA_BATCH = PROSPECTING_ADAPTIVE_ENRICH_MAX_EXTRA

LOOKALIKE_SCORE_WEIGHTS = {
    "employee_similarity": 0.35,
    "keyword_similarity": 0.45,
    "description_relevance": 0.20,
}

PROSPECTING_STRONG_ICP_OVERRIDE_TERMS = [
    "bank",
    "banking",
    "insurance",
    "insurer",
    "pension fund",
    "utility",
    "utilities",
    "telecom",
    "telecommunications",
    "manufacturer",
    "manufacturing",
    "retail chain",
    "retailer",
]

SEED_PROFILE_MAX_KEYWORDS = 25
SEED_PROFILE_MIN_KEYWORD_FREQUENCY = 3
SEED_PROFILE_STOPWORDS = {
    "leading",
    "global",
    "company",
    "solutions",
    "provider",
    "services",
    "innovative",
    "platform",
}

# ============================================================================
# PROSPECTING EXCLUSIONS
# ============================================================================

PROSPECTING_SERVICE_FIRM_EXCLUSION_KEYWORDS = [
    "consulting",
    "consultancy",
    "consulting company",
    "advisory firm",
    "audit firm",
    "technology consulting",
    "process consulting",
    "organizational consulting",
    "systems integration",
    "system integrator",
    "implementation partner",
    "custom software development",
    "it services company",
    "professional services firm",
]

PROSPECTING_SERVICE_FIRM_SOFT_CONSULTING_TERMS = [
    "advisory",
    "audit",
    "it audit",
    "risk management",
    "consultant",
    "consultants",
]

PROSPECTING_SERVICE_FIRM_CLIENT_DELIVERY_PHRASES = [
    "we support companies",
    "we advise and support",
    "our clients",
    "support our clients",
    "together with our customers",
    "supports its customers",
    "develop solutions for customers",
    "add value to your business",
    "experience in the industry",
]

PROSPECTING_SERVICE_FIRM_DELIVERY_TERMS = [
    "assignments",
    "managed services",
    "software development",
    "platform engineering",
    "implementation services",
]

PROSPECTING_END_CLIENT_OVERRIDE_TERMS = [
    "bank",
    "banking",
    "insurance",
    "insurer",
    "pension fund",
    "utility",
    "utilities",
    "telecom",
    "telecommunications",
    "manufacturer",
    "manufacturing",
    "steel",
    "retail chain",
    "retailer",
    "supermarket",
    "grocery",
    "wholesale",
    "logistics",
    "supply chain",
    "pharmaceutical",
    "pharma",
    "production sites",
    "factories",
    "plants",
]

# ============================================================================
# ICP SCORING
# ============================================================================

# Scoring weights (sum = 1.0)
ICP_SCORE_WEIGHTS = {
    "company_size": 0.25,
    "industry_match": 0.25,
    "signal_relevance": 0.25,
    "geo_priority": 0.15,
    "timing_decay": 0.10,
}

# Signal tier scores
SIGNAL_TIER_SCORES = {
    "tier_1_hiring_spike": 80,
    "tier_1_data_vacancy": 70,
    "tier_1_leadership_change": 90,
    "tier_1_acquisition": 95,
    "tier_2_icp_match": 55,
    "tier_3_website_observation": 45,
}

# Action threshold (priority_score)
PRIORITY_SCORE_THRESHOLD = 70

# Company size score mapping (0-25 points)
COMPANY_SIZE_SCORE_MAP = {
    "250-500": 15,
    "500-2000": 20,
    "2000+": 25,
}

# Geo priority score mapping (0-15 points)
GEO_PRIORITY_SCORE_MAP = {
    "NL": 15,
    "NO": 12,
    "DK": 12,
    "SE": 12,
    "DE": 10,
    "AT": 10,
    "CH": 10,
}

# ============================================================================
# REVIEW MODES & AUTO-SEND
# ============================================================================

# Mode 1 = Manual Slack review
# Mode 2 = Automatic send
# Set to 0 to always review; set to 85+ for auto-send after calibration
AUTO_SEND_THRESHOLD = 0

# ============================================================================
# SIGNAL DETECTION
# ============================================================================

# Tier 1 signal max age (days after which signal expires)
SIGNAL_MAX_AGE_FUNDING = 90
SIGNAL_MAX_AGE_HIRING = 60
SIGNAL_MAX_AGE_VACANCY = 30
SIGNAL_MAX_AGE_LEADERSHIP = 60
SIGNAL_MAX_AGE_ACQUISITION = 90

# Tier 2/3 fallback thresholds
TIER_2_FALLBACK_AFTER_DAYS = 14  # Trigger icp_match signal
TIER_3_FALLBACK_AFTER_DAYS = 30  # Trigger website_observation signal
PAUSE_EMPTY_COMPANY_AFTER_DAYS = 45  # Pause if no contact made

# ============================================================================
# EMAIL SENDING & TIMING
# ============================================================================

# Warmup schedule (week -> daily email limit)
WARMUP_SCHEDULE = {
    1: 5,
    2: 15,
    3: 30,
    4: 50,  # Steady state
}

# Preferred send timing
SEND_WINDOW_START = "08:45"
SEND_WINDOW_END = "10:15"
PREFERRED_SEND_DAYS = [1, 2, 3]  # 0=Mon, 1=Tue, 2=Wed, 3=Thu, 4=Fri

# Email sequencing
EMAIL_MAX_LENGTH_INITIAL = 120  # words
EMAIL_MAX_LENGTH_FOLLOWUP_1 = 80
EMAIL_MAX_LENGTH_FOLLOWUP_2 = 60

# Reply detection
REPLY_CHECK_HOUR = 17  # 17:00 daily check

# Phase 1 launch send ramp-up
PHASE1_LAUNCH_DATE = os.getenv("PHASE1_LAUNCH_DATE", PIPELINE_START_DATE)


def get_daily_send_limit(target_date: date | None = None) -> int:
    """Return the current warmup daily send cap based on pipeline week."""
    check_date = target_date or date.today()
    try:
        launch_date = datetime.fromisoformat(PIPELINE_START_DATE).date()
    except ValueError:
        return WARMUP_SCHEDULE.get(4, 50)

    week_number = ((check_date - launch_date).days // 7) + 1
    week_number = max(1, min(week_number, max(WARMUP_SCHEDULE)))
    return WARMUP_SCHEDULE.get(week_number, WARMUP_SCHEDULE.get(max(WARMUP_SCHEDULE), 50))

# ============================================================================
# BEHAVIOR TRIGGERS
# ============================================================================

BEHAVIOR_CONFIG = {
    "opens_threshold": 3,  # 3 opens triggers follow-up
    "opens_follow_up_delay_days": 3,  # Day 3
    "click_follow_up_delay_days": 0,  # Same day
    "silence_threshold_days": 7,  # 7 days no activity = breakup email
    "time_based_follow_up_delays_days": {
        "silence_4d": 4,
        "silence_9d": 9,
        "silence_21d": 21,
    },
    "max_follow_ups_per_sequence": 3,  # Max 3 emails per cycle
}

# ============================================================================
# REPLY CLASSIFICATION & SENTIMENT
# ============================================================================

REPLY_CLASSIFICATIONS = [
    "interested",
    "not_now",
    "out_of_office",
    "wrong_person",
    "unsubscribe",
    "referral",
    "other",
]

# Hercheck delays based on sentiment
HERCHECK_DELAY_NOT_NOW_POSITIVE = 90  # days
HERCHECK_DELAY_NOT_NOW_NEUTRAL = 180  # days

# ============================================================================
# DELIVERABILITY & COMPLIANCE
# ============================================================================

# Bounce protection
BOUNCE_RATE_THRESHOLD = 0.05  # 5% — pause sending if exceeded

# Hard bounce: immediate unsubscribe
# Soft bounce: retry up to SOFT_BOUNCE_RETRY_LIMIT times, then archive
SOFT_BOUNCE_RETRY_LIMIT = 2

# GDPR
UNSUBSCRIBE_PROCESSING_MINUTES = 5  # Max time to process opt-out

# ============================================================================
# LUSHA API
# ============================================================================

LUSHA_BASE_URL = "https://api.lusha.co/api/v2"

# ============================================================================
# SLACK NOTIFICATIONS
# ============================================================================

# Which classifications trigger Slack alerts
SLACK_ALERT_CLASSIFICATIONS = ["interested", "referral", "other"]

# ============================================================================
# LOGGING & DATA
# ============================================================================

DATA_DIR = os.path.join(BASE_DIR, "data")
LOGS_DIR = os.path.join(BASE_DIR, "logs")

# Create directories if they don't exist
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(LOGS_DIR, exist_ok=True)

# ============================================================================
# FORBIDDEN WORDS IN EMAIL GENERATION
# ============================================================================

FORBIDDEN_EMAIL_WORDS = [
    "synergy",
    "leverage",
    "deep dive",
    "reach out",
    "touch base",
    "game-changer",
    "innovative",
    "seamless",
    "holistic",
    "scalable",
    "paradigm shift",
    "best practices",
    "going forward",
]

# ============================================================================
# STARTUP CHECKS
# ============================================================================

print("=" * 70)
print("⚙️  SALESAGENT V4 CONFIG LOADED")
print(f"Mode: {'🧪 TEST' if TEST_MODE else '🚀 PRODUCTION'}")
print(f"Database: {DB_PATH}")
print(f"Resource model: {RESOURCE_MODEL}")
print(
    "Legacy EUR budget compatibility: "
    f"daily=€{DAILY_BUDGET_EUR}, lusha=€{DAILY_BUDGET_LUSHA_EUR}, claude=€{DAILY_BUDGET_CLAUDE_EUR}"
)
print(
    f"Lusha credits: total={LUSHA_CREDITS_TOTAL}, daily_cap={LUSHA_DAILY_CREDIT_CAP}, "
    f"company_search={LUSHA_COMPANY_SEARCH_CREDIT_COST}, company_enrich={LUSHA_COMPANY_ENRICH_CREDIT_COST}, "
    f"contact_search={LUSHA_CONTACT_SEARCH_CREDIT_COST}, contact_enrich={LUSHA_CONTACT_ENRICH_CREDIT_COST}"
)
print(
    f"LLM caps: generation={LLM_DAILY_GENERATION_CAP}, personalization={LLM_DAILY_PERSONALIZATION_CAP}, "
    f"quality={LLM_DAILY_QUALITY_CAP}"
)
print(f"ICP threshold score: ≥{PRIORITY_SCORE_THRESHOLD}")
print(f"Outreach mode: {OUTREACH_MODE} active_countries={get_active_countries()}")
print(f"Allowed countries: {', '.join(ICP_ALLOWED_COUNTRIES)}")
print(f"Allowed industries: {', '.join(ICP_ALLOWED_INDUSTRIES)}")
print(f"Min employees: {ICP_MIN_EMPLOYEES}")
print(
    "ICP segments: "
    + ", ".join(
        f"{segment['label']}={int(segment['share'] * 100)}%"
        for segment in ICP_SEGMENTS.values()
    )
)
print(
    f"Lookalike: {'enabled' if LOOKALIKE_ENABLED else 'disabled'} "
    f"(threshold={LOOKALIKE_SCORE_THRESHOLD:.2f}, multinational={LOOKALIKE_SCORE_THRESHOLD_MULTINATIONAL:.2f})"
)
print(f"Auto-send threshold: {AUTO_SEND_THRESHOLD} (0=always review)")
if TEST_MODE:
    print(f"Test recipient override: {TEST_RECIPIENT_EMAIL or 'NOT SET'}")
print("=" * 70)
