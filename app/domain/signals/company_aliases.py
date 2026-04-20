from __future__ import annotations

import html
import re


COMPANY_ALIAS_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "group",
        "company",
        "companies",
        "holding",
        "holdings",
        "international",
        "services",
        "solutions",
        "systems",
        "technologies",
        "technology",
        "global",
        "full",
        "service",
        "cdmo",
        "se",
        "ag",
        "kg",
        "gmbh",
        "bv",
        "nv",
        "sa",
        "spa",
        "ab",
        "as",
        "oy",
        "oyj",
        "plc",
        "inc",
        "llc",
        "ltd",
        "co",
    }
)
DOMAIN_LABEL_STOPWORDS = frozenset({"www", "com", "net", "org", "co", "io", "ai"})

NON_EU_GEO = frozenset(
    [
        "india",
        "indian",
        "us ",
        "u.s.",
        "united states",
        "american",
        "america",
        "china",
        "chinese",
        "japan",
        "japanese",
        "australia",
        "australian",
        "canada",
        "canadian",
        "brazil",
        "brazilian",
        "mexico",
        "mexican",
        "middle east",
        "saudi",
        "dubai",
        "uae",
        "singapore",
        "south korea",
        "africa",
        "nigeria",
        "kenya",
        "latin america",
        "apac",
        "uk ",
        "u.k.",
        "united kingdom",
        "british",
        "london",
    ]
)

EU_GEO = frozenset(
    [
        "netherlands",
        "dutch",
        "nederland",
        "nl",
        "germany",
        "german",
        "deutschland",
        "de ",
        "austria",
        "austrian",
        "österreich",
        "switzerland",
        "swiss",
        "schweiz",
        "norway",
        "norwegian",
        "norge",
        "denmark",
        "danish",
        "danmark",
        "sweden",
        "swedish",
        "sverige",
        "belgium",
        "belgian",
        "belgie",
        "france",
        "french",
        "frankreich",
        "europe",
        "european",
        "eu ",
    ]
)


def normalize_match_text(value: str) -> str:
    """Normalize free text for stable word-boundary matching."""
    raw_value = html.unescape(value or "")
    without_html = re.sub(r"<[^>]+>", " ", raw_value)
    without_urls = re.sub(r"https?://\S+", " ", without_html, flags=re.IGNORECASE)
    collapsed = re.sub(r"[^a-z0-9]+", " ", without_urls.lower())
    return re.sub(r"\s+", " ", collapsed).strip()


def build_company_aliases(name: str, domain: str) -> tuple[str, ...]:
    """
    Build company aliases for news matching.

    We prefer company-name phrases over loose single tokens because generic RSS
    queries plus weak token matches can bind unrelated headlines to the wrong
    company.
    """
    aliases: set[str] = set()
    normalized_tokens: list[str] = []

    for raw_token in re.findall(r"[A-Za-z0-9]+", name or ""):
        normalized = normalize_match_text(raw_token)
        if not normalized:
            continue

        if raw_token.isupper() and len(normalized) >= 2:
            aliases.add(normalized)
        normalized_tokens.append(normalized)

    core_tokens = list(normalized_tokens)
    while core_tokens and core_tokens[-1] in COMPANY_ALIAS_STOPWORDS:
        core_tokens.pop()

    if core_tokens:
        aliases.add(" ".join(core_tokens))
        if len(core_tokens) == 1 and len(core_tokens[0]) >= 4:
            aliases.add(core_tokens[0])

    if not aliases:
        for raw_label in (domain or "").split("."):
            normalized = normalize_match_text(raw_label)
            if not normalized or normalized in DOMAIN_LABEL_STOPWORDS:
                continue
            if len(normalized) >= 4:
                aliases.add(normalized)

    return tuple(sorted(aliases, key=lambda item: (-len(item), item)))


def article_mentions_company(title: str, summary: str, aliases: tuple[str, ...]) -> bool:
    """Return True when the article text mentions the company by a stable alias."""
    if not aliases:
        return False

    normalized_text = normalize_match_text(f"{title} {summary}")
    if not normalized_text:
        return False

    padded_text = f" {normalized_text} "
    for alias in aliases:
        if not alias:
            continue
        if " " in alias:
            if f" {alias} " in padded_text:
                return True
            continue
        if re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", normalized_text):
            return True
    return False


def article_clearly_mentions_company(title: str, summary: str, aliases: tuple[str, ...]) -> bool:
    """Require a clear company mention in the visible headline or summary text."""
    return article_mentions_company(title, "", aliases) or article_mentions_company("", summary, aliases)


def is_eu_relevant(title: str, summary: str, company_country: str) -> bool:
    """
    Return True if the article is relevant to an EU/NL company.

    Logic:
    1. If a non-EU geo term dominates the title -> reject
    2. If an EU geo term is present in title or summary -> accept
    3. Fall back to the company's own country from the database
    """
    text = (title + " " + summary).lower()
    title_lower = title.lower()
    for term in NON_EU_GEO:
        if term in title_lower:
            return False

    for term in EU_GEO:
        if term in text:
            return True

    country = (company_country or "").upper()
    return country in {"NL", "DE", "AT", "CH", "NO", "DK", "SE", "BE", "FR"}
