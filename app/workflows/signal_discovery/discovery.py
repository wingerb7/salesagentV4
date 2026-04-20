from __future__ import annotations

import hashlib
import os
from typing import Optional

import feedparser

from config import DB_PATH, TEST_MODE
from app.core.database import add_signal, get_connection
from app.domain.signals import company_aliases, fallback_generation, link_remediation
from app.integrations.news import google_news_rss


class SignalDiscoveryWorkflow:
    """Workflow shell for signal discovery orchestration."""

    def __init__(
        self,
        *,
        db_path: str,
        test_mode: bool,
        tier_1_signals: dict[str, dict],
        tier_2_signal: dict,
        tier_3_signal: dict,
        stale_link_statuses: set[str],
        feedparser_module,
        debug_tier_1: bool = False,
    ):
        self.db_path = db_path
        self.test_mode = bool(test_mode)
        self.tier_1_signals = dict(tier_1_signals)
        self.tier_2_signal = dict(tier_2_signal)
        self.tier_3_signal = dict(tier_3_signal)
        self.stale_link_statuses = set(stale_link_statuses)
        self.feedparser_module = feedparser_module
        self.debug_tier_1 = bool(debug_tier_1)
        self.stats = {
            "tier_1_detected": 0,
            "tier_2_generated": 0,
            "tier_3_generated": 0,
            "duplicates_skipped": 0,
            "stale_tier_1_skipped": 0,
            "signals_stored": 0,
        }
        self.universe_companies = self._load_universe_companies()
        self.universe_domains = {company["domain"] for company in self.universe_companies}

    def _load_universe_companies(self) -> list[dict]:
        """Load ICP-qualified companies with precomputed aliases for news matching."""
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT id, domain, name, country
            FROM companies
            WHERE icp_qualified = 1
            """
        )
        companies = []
        for row in cursor.fetchall():
            company_id, domain, name, country = row
            companies.append(
                {
                    "id": company_id,
                    "domain": domain,
                    "name": name,
                    "country": country or "",
                    "aliases": company_aliases.build_company_aliases(name or "", domain or ""),
                }
            )
        conn.close()
        return companies

    def _generate_signal_hash(self, domain: str, signal_type: str, date: str) -> str:
        """Generate unique hash for deduplication."""
        hash_input = f"{domain}|{signal_type}|{date[:10]}"
        return hashlib.md5(hash_input.encode()).hexdigest()

    def _signal_exists(self, company_domain: str, signal_type: str, signal_date: str) -> bool:
        """Check if signal already exists (deduplication via signal_hash)."""
        signal_hash = self._generate_signal_hash(company_domain, signal_type, signal_date)
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM signals WHERE signal_hash = ?", (signal_hash,))
        result = cursor.fetchone()
        conn.close()
        return result is not None

    def _find_existing_signal(self, company_domain: str, signal_type: str, signal_date: str) -> dict | None:
        """Return the existing signal row for the dedupe hash, if present."""
        signal_hash = self._generate_signal_hash(company_domain, signal_type, signal_date)
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT id, signal_date, detected_at, status, signal_hash
            FROM signals
            WHERE signal_hash = ?
            LIMIT 1
            """,
            (signal_hash,),
        )
        row = cursor.fetchone()
        conn.close()
        if not row:
            return None
        return {
            "id": row[0],
            "signal_date": row[1],
            "detected_at": row[2],
            "status": row[3],
            "signal_hash": row[4],
        }

    def _debug_tier_1_decision(self, decision: str, **fields):
        """Emit compact Tier 1 inspection output when explicitly enabled."""
        if not self.debug_tier_1:
            return
        parts = [f"decision={decision}"]
        for key, value in fields.items():
            if value in (None, ""):
                continue
            text = str(value).replace("\n", " ").strip()
            if len(text) > 180:
                text = text[:177] + "..."
            parts.append(f"{key}={text}")
        print("  [tier1-debug] " + " | ".join(parts))

    def inspect_lead_signal_link(self, lead_id: int) -> dict | None:
        return link_remediation.inspect_lead_signal_link(lead_id)

    def inspect_stale_tier_1_signal_relinks(self, limit: int = 100) -> list[dict]:
        return link_remediation.inspect_stale_tier_1_signal_relinks(
            limit=limit,
            stale_link_statuses=self.stale_link_statuses,
            tier_1_signals=self.tier_1_signals,
        )

    def remediate_stale_tier_1_signal_relinks(self, limit: int = 100) -> list[dict]:
        return link_remediation.remediate_stale_tier_1_signal_relinks(
            limit=limit,
            stale_link_statuses=self.stale_link_statuses,
            tier_1_signals=self.tier_1_signals,
        )

    def scan_tier_1_signals(self) -> int:
        """
        Scan for Tier 1 signals (external, highest priority).
        """
        count = 0
        count += self.scan_linkedin_jobs()
        count += self.scan_google_news()
        return count

    def scan_linkedin_jobs(self) -> int:
        """
        Compatibility no-op: LinkedIn Jobs ingestion is not implemented.
        """
        return 0

    def scan_google_news(self) -> int:
        """
        Scan Google News RSS for leadership changes and M&A/acquisition signals.
        """
        signals_found = 0

        try:
            for item in google_news_rss.iter_google_news_entries(self.feedparser_module):
                signal_type = item["signal_type"]
                entry = item["entry"]
                title = entry.get("title", "").lower()
                summary = entry.get("summary", "").lower()
                link = entry.get("link", "")
                published = entry.get("published", "")
                parsed_signal_date = google_news_rss.parse_signal_datetime(published)
                article_is_recent, age_days = google_news_rss.is_recent_tier_1_article(
                    signal_type,
                    published,
                    tier_1_signals=self.tier_1_signals,
                )

                matched_company = None
                for company in self.universe_companies:
                    if company_aliases.article_clearly_mentions_company(title, summary, company["aliases"]):
                        matched_company = company
                        break

                if not matched_company:
                    continue

                matched_domain = matched_company["domain"]
                company_country = matched_company["country"]

                if not company_aliases.is_eu_relevant(title, summary, company_country):
                    continue

                if not article_is_recent:
                    self.stats["stale_tier_1_skipped"] += 1
                    self._debug_tier_1_decision(
                        "skip_stale_article",
                        company=matched_domain,
                        signal_type=signal_type,
                        article_title=entry.get("title", "")[:120],
                        article_url=link,
                        source_article_date=published,
                        parsed_signal_date=parsed_signal_date.isoformat() if parsed_signal_date else "",
                        age_days=age_days,
                        max_age_days=self.tier_1_signals[signal_type]["max_age_days"],
                    )
                    continue

                existing_signal = self._find_existing_signal(matched_domain, signal_type, published)
                if existing_signal:
                    self.stats["duplicates_skipped"] += 1
                    self._debug_tier_1_decision(
                        "reuse_existing_signal",
                        company=matched_domain,
                        signal_type=signal_type,
                        article_title=entry.get("title", "")[:120],
                        article_url=link,
                        source_article_date=published,
                        parsed_signal_date=parsed_signal_date.isoformat() if parsed_signal_date else "",
                        age_days=age_days,
                        existing_signal_id=existing_signal["id"],
                        existing_signal_date=existing_signal["signal_date"],
                        existing_detected_at=existing_signal["detected_at"],
                    )
                    continue

                company_id = matched_company["id"]
                signal_hash = self._generate_signal_hash(matched_domain, signal_type, published)
                signal_id = add_signal(
                    company_id=company_id,
                    company_domain=matched_domain,
                    signal_type=signal_type,
                    signal_summary=entry.get("title", "")[:200],
                    signal_score=self.tier_1_signals[signal_type]["score"],
                    signal_hash=signal_hash,
                    signal_source="Google News",
                    signal_url=link,
                    signal_date=published,
                )

                signals_found += 1
                self.stats["tier_1_detected"] += 1
                self.stats["signals_stored"] += 1
                self._debug_tier_1_decision(
                    "insert_signal",
                    company=matched_domain,
                    signal_type=signal_type,
                    article_title=entry.get("title", "")[:120],
                    article_url=link,
                    source_article_date=published,
                    parsed_signal_date=parsed_signal_date.isoformat() if parsed_signal_date else "",
                    age_days=age_days,
                    signal_id=signal_id,
                    stored_signal_date=published,
                )
        except Exception as exc:
            print(f"Error scanning Google News: {exc}")

        return signals_found

    def generate_tier_2_fallback(self) -> int:
        return fallback_generation.generate_tier_2_fallback(
            test_mode=self.test_mode,
            tier_2_signal=self.tier_2_signal,
            signal_exists_fn=self._signal_exists,
            generate_signal_hash_fn=self._generate_signal_hash,
            stats=self.stats,
        )

    def generate_tier_3_fallback(self) -> int:
        return fallback_generation.generate_tier_3_fallback(
            test_mode=self.test_mode,
            tier_3_signal=self.tier_3_signal,
            generate_signal_hash_fn=self._generate_signal_hash,
            stats=self.stats,
        )

    def run_discovery_pipeline(self):
        """
        Run the full signal discovery pipeline.
        """
        print("\n🚀 Starting Signal Discovery pipeline...")
        print(f"📊 Universe size: {len(self.universe_companies)} ICP-qualified companies\n")

        print("🔍 Scanning Tier 1 signals (external sources)...")
        tier_1_count = self.scan_tier_1_signals()

        print("📌 Generating Tier 2 signals (ICP match fallback at 14 days)...")
        tier_2_count = self.generate_tier_2_fallback()

        print("🌐 Generating Tier 3 signals (website observation at 30 days)...")
        tier_3_count = self.generate_tier_3_fallback()

        print("\n📊 Signal Discovery Statistics:")
        print(f"  ✓ Tier 1 (external): {self.stats['tier_1_detected']}")
        print(f"  ✓ Tier 2 (ICP fallback): {self.stats['tier_2_generated']}")
        print(f"  ✓ Tier 3 (website fallback): {self.stats['tier_3_generated']}")
        print(f"  ✓ Duplicates skipped: {self.stats['duplicates_skipped']}")
        print(f"  ✓ Stale Tier 1 skipped: {self.stats['stale_tier_1_skipped']}")
        print("\n✅ Signal Discovery pipeline complete!\n")

        return tier_1_count + tier_2_count + tier_3_count


class SignalDiscoveryAgent(SignalDiscoveryWorkflow):
    """Configured runtime owner for signal discovery."""

    _STALE_LINK_REMEDIATION_STATUSES = frozenset({"contact_found", "dormant"})

    TIER_1_SIGNALS = {
        "hiring_spike": {"score": 80, "max_age_days": 60},
        "data_analytics_vacancy": {"score": 70, "max_age_days": 30},
        "leadership_change": {"score": 90, "max_age_days": 60},
        "acquisition_merge": {"score": 95, "max_age_days": 90},
    }

    TIER_2_SIGNAL = {
        "signal_type": "icp_match",
        "score": 55,
        "description": "ICP match fallback after 14 days",
    }

    TIER_3_SIGNAL = {
        "signal_type": "website_observation",
        "score": 45,
        "description": "Website observation fallback after 30 days",
    }

    def __init__(self):
        super().__init__(
            db_path=DB_PATH,
            test_mode=TEST_MODE,
            tier_1_signals=self.TIER_1_SIGNALS,
            tier_2_signal=self.TIER_2_SIGNAL,
            tier_3_signal=self.TIER_3_SIGNAL,
            stale_link_statuses=self._STALE_LINK_REMEDIATION_STATUSES,
            feedparser_module=feedparser,
            debug_tier_1=os.getenv("SIGNAL_DISCOVERY_DEBUG", "").strip().lower()
            in {"1", "true", "yes", "on"},
        )

    @classmethod
    def _normalize_match_text(cls, value: str) -> str:
        return company_aliases.normalize_match_text(value)

    @classmethod
    def _build_company_aliases(cls, name: str, domain: str) -> tuple[str, ...]:
        return company_aliases.build_company_aliases(name, domain)

    @classmethod
    def _article_clearly_mentions_company(
        cls,
        title: str,
        summary: str,
        aliases: tuple[str, ...],
    ) -> bool:
        return company_aliases.article_clearly_mentions_company(title, summary, aliases)

    @classmethod
    def _article_mentions_company(cls, title: str, summary: str, aliases: tuple[str, ...]) -> bool:
        return company_aliases.article_mentions_company(title, summary, aliases)


if __name__ == "__main__":
    SignalDiscoveryAgent().run_discovery_pipeline()
