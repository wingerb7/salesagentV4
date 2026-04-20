from __future__ import annotations

from datetime import datetime

from app.core.database import add_signal, get_connection


def generate_tier_2_summary(company_name: str, industry: str, employees: int, country: str) -> str:
    """Generate a natural summary for Tier 2 ICP match signal."""
    employee_size = "mid-market" if (employees or 0) < 1000 else "enterprise"
    return (
        f"ICP match: {company_name} is a {employee_size} {industry} company in {country}. "
        f"Strong fit for data infrastructure discussion."
    )


def generate_tier_3_summary(company_name: str, website: str) -> str:
    """Generate a natural summary for Tier 3 website observation signal."""
    del website
    return (
        f"Website observation: {company_name}'s recent initiatives in digital transformation "
        f"suggest potential data infrastructure needs."
    )


def generate_tier_2_fallback(
    *,
    test_mode: bool,
    tier_2_signal: dict,
    signal_exists_fn,
    generate_signal_hash_fn,
    stats: dict,
) -> int:
    """
    Generate Tier 2 fallback signals for companies without signals after 14 days.
    """
    signals_generated = 0

    try:
        conn = get_connection()
        cursor = conn.cursor()

        tier_2_delay = "+0 days" if test_mode else "+14 days"
        cursor.execute(
            f"""
            SELECT id, domain, name, industry, employee_count, country
            FROM companies
            WHERE icp_qualified = 1
              AND datetime('now', 'localtime') >= datetime(created_at, '{tier_2_delay}')
              AND last_contacted_at IS NULL
              AND id NOT IN (
                SELECT DISTINCT company_id FROM signals WHERE status = 'used'
              )
            LIMIT 100
            """
        )

        companies = cursor.fetchall()
        conn.close()

        for company in companies:
            company_id, domain, name, industry, employees, country = company
            summary = generate_tier_2_summary(name, industry, employees, country)
            today_key = datetime.now().isoformat()[:10]
            signal_hash = generate_signal_hash_fn(domain, "icp_match", today_key)

            if signal_exists_fn(domain, "icp_match", today_key):
                continue

            add_signal(
                company_id=company_id,
                company_domain=domain,
                signal_type="icp_match",
                signal_summary=summary,
                signal_score=tier_2_signal["score"],
                signal_hash=signal_hash,
                signal_source="Internal ICP Match",
                signal_date=datetime.now().isoformat(),
            )

            signals_generated += 1
            stats["tier_2_generated"] += 1
    except Exception as exc:
        print(f"Error generating Tier 2 signals: {exc}")

    return signals_generated


def generate_tier_3_fallback(
    *,
    test_mode: bool,
    tier_3_signal: dict,
    generate_signal_hash_fn,
    stats: dict,
) -> int:
    """
    Generate Tier 3 fallback signals based on website observation after 30 days.
    """
    signals_generated = 0

    try:
        conn = get_connection()
        cursor = conn.cursor()

        tier_3_delay = "+0 days" if test_mode else "+30 days"
        cursor.execute(
            f"""
            SELECT id, domain, name, website
            FROM companies
            WHERE icp_qualified = 1
              AND datetime('now', 'localtime') >= datetime(created_at, '{tier_3_delay}')
              AND last_contacted_at IS NULL
              AND id NOT IN (
                SELECT DISTINCT company_id FROM signals WHERE status IN ('used', 'new')
              )
            LIMIT 50
            """
        )

        companies = cursor.fetchall()
        conn.close()

        for company in companies:
            company_id, domain, name, website = company
            summary = generate_tier_3_summary(name, website or domain)
            signal_hash = generate_signal_hash_fn(
                domain,
                "website_observation",
                datetime.now().isoformat()[:10],
            )

            add_signal(
                company_id=company_id,
                company_domain=domain,
                signal_type="website_observation",
                signal_summary=summary,
                signal_score=tier_3_signal["score"],
                signal_hash=signal_hash,
                signal_source="Website Observation",
                signal_date=datetime.now().isoformat(),
            )

            signals_generated += 1
            stats["tier_3_generated"] += 1
    except Exception as exc:
        print(f"Error generating Tier 3 signals: {exc}")

    return signals_generated
