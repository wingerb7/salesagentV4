from __future__ import annotations

from datetime import datetime, timedelta
from typing import Dict

import requests
from bs4 import BeautifulSoup

from app.core.database import get_connection


def update_company_website_data(company_id: int, website_summary: str):
    """Store scraped website summary and timestamp on the company record."""
    conn = get_connection()
    cursor = conn.cursor()

    now = datetime.now().isoformat()
    cursor.execute(
        """
        UPDATE companies
        SET website_summary = ?, website_scraped_at = ?, updated_at = ?
        WHERE id = ?
        """,
        (website_summary, now, now, company_id),
    )

    conn.commit()
    conn.close()


def scrape_company_website(
    company_id: int,
    website: str,
    *,
    cache_days: int = 90,
    update_company_website_data_fn=update_company_website_data,
    requests_module=requests,
    beautifulsoup_cls=BeautifulSoup,
) -> Dict:
    """
    Scrape company homepage with requests + BeautifulSoup.

    Extracts: <title>, meta description, and all h1/h2 texts.
    Cache: skips scraping if website_summary is present and website_scraped_at
    is newer than `cache_days`.
    """
    if not website:
        return {}

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT website_summary, website_scraped_at FROM companies WHERE id = ?",
        (company_id,),
    )
    row = cursor.fetchone()
    conn.close()

    if row:
        cached_summary, scraped_at = row[0], row[1]
        if cached_summary and scraped_at:
            try:
                scraped_dt = datetime.fromisoformat(scraped_at)
                if datetime.now() - scraped_dt < timedelta(days=cache_days):
                    return {}
            except ValueError:
                pass

    if not website.startswith(("http://", "https://")):
        website = f"https://{website}"

    try:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (compatible; SalesAgentBot/4.0; "
                "+https://salesagent.internal)"
            )
        }
        response = requests_module.get(website, headers=headers, timeout=15)
        response.raise_for_status()

        soup = beautifulsoup_cls(response.text, "html.parser")
        title = soup.title.string.strip() if soup.title and soup.title.string else ""

        meta_desc_tag = soup.find("meta", attrs={"name": "description"})
        meta_desc = meta_desc_tag.get("content", "").strip() if meta_desc_tag else ""

        headings = [
            tag.get_text(strip=True)
            for tag in soup.find_all(["h1", "h2"])
            if tag.get_text(strip=True)
        ]
        headings_text = " | ".join(headings[:10])

        summary_parts = filter(None, [title, meta_desc, headings_text])
        website_summary = " — ".join(summary_parts)[:500]

        update_company_website_data_fn(company_id, website_summary)
        return {"title": title, "meta_description": meta_desc, "headings": headings}
    except Exception as exc:
        print(f"Website scraping failed for company {company_id} ({website}): {exc}")
        return {}
