from __future__ import annotations

from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.parse import quote


GOOGLE_NEWS_QUERY_SETS = [
    {
        "keywords": [
            "nieuwe CTO benoemd",
            "nieuwe CDO benoemd",
            "nieuwe Chief Data Officer",
            "new CTO appointed Netherlands",
            "new CDO appointed Netherlands",
            "new Chief Data Officer DACH",
            "new CTO appointed Nordic",
            "CTO ernannt Deutschland",
            "CDO ernannt",
        ],
        "signal_type": "leadership_change",
        "gl": "NL",
        "hl": "nl",
        "ceid": "NL:nl",
    },
    {
        "keywords": [
            "new CTO appointed Germany",
            "new CDO appointed Sweden",
            "new Chief appointed Norway",
            "new Chief appointed Denmark",
            "appointed Chief Data Officer Europe",
        ],
        "signal_type": "leadership_change",
        "gl": "DE",
        "hl": "de",
        "ceid": "DE:de",
    },
    {
        "keywords": [
            "overname Nederland",
            "fusie Nederland",
            "overgenomen Nederland",
            "acquisition Netherlands manufacturing",
            "acquisition Netherlands retail",
            "acquisition Netherlands healthcare",
        ],
        "signal_type": "acquisition_merge",
        "gl": "NL",
        "hl": "nl",
        "ceid": "NL:nl",
    },
    {
        "keywords": [
            "Übernahme Deutschland",
            "Fusion Deutschland",
            "acquisition Germany manufacturing",
            "acquisition Sweden Norway Denmark",
            "acquired DACH healthcare",
            "merger Nordic financial",
        ],
        "signal_type": "acquisition_merge",
        "gl": "DE",
        "hl": "de",
        "ceid": "DE:de",
    },
]


def build_feed_url(keyword: str, hl: str, gl: str, ceid: str) -> str:
    return f"https://news.google.com/rss/search?q={quote(keyword)}&hl={hl}&gl={gl}&ceid={ceid}"


def parse_signal_datetime(value):
    """Parse supported signal date formats from RSS/feed data and stored rows."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            dt = parsedate_to_datetime(raw)
    else:
        return None

    if dt.tzinfo is not None:
        return dt.astimezone().replace(tzinfo=None)
    return dt


def tier_1_age_days(published: str, *, now: datetime | None = None) -> int | None:
    """Return article age in whole days when the feed date is parseable."""
    signal_datetime = parse_signal_datetime(published)
    if signal_datetime is None:
        return None
    reference_now = now or datetime.now()
    return (reference_now - signal_datetime).days


def is_recent_tier_1_article(
    signal_type: str,
    published: str,
    *,
    tier_1_signals: dict[str, dict],
) -> tuple[bool, int | None]:
    """
    Enforce Tier 1 freshness using the configured `max_age_days`.

    Articles with missing/unparseable dates remain allowed so valid feed items
    are not silently discarded only because the timestamp is unusable.
    """
    age_days = tier_1_age_days(published)
    if age_days is None:
        return True, None
    max_age_days = tier_1_signals[signal_type]["max_age_days"]
    return age_days <= max_age_days, age_days


def iter_google_news_entries(feedparser_module, *, query_sets=None, limit_per_keyword: int = 30):
    """Yield RSS search entries across the configured Google News query sets."""
    active_query_sets = query_sets or GOOGLE_NEWS_QUERY_SETS
    for query_set in active_query_sets:
        signal_type = query_set["signal_type"]
        gl = query_set["gl"]
        hl = query_set["hl"]
        ceid = query_set["ceid"]

        for keyword in query_set["keywords"]:
            feed_url = build_feed_url(keyword, hl=hl, gl=gl, ceid=ceid)
            feed = feedparser_module.parse(feed_url)
            for entry in feed.entries[:limit_per_keyword]:
                yield {
                    "signal_type": signal_type,
                    "keyword": keyword,
                    "feed_url": feed_url,
                    "entry": entry,
                }
