"""
SalesAgent V4 — Database Schema & Management
SQLite database for the signal-first outbound sales system.

Core tables:
  - companies: Primary table - ICP-qualified companies under monitoring
  - signals: External signals and generated triggers per company
  - leads: Contact persons at companies
  - emails: Email messages in draft/review/sent states
  - events: Immutable event log (opens, clicks, bounces, etc.)
  - replies: Inbound reply classification & sentiment
  - unsubscribe_log: GDPR opt-out audit trail
  - api_usage: Cost tracking per service

Version: 4.0
Date: 16 March 2026
"""

import sqlite3
import os
import sys
from datetime import datetime
from contextlib import contextmanager

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core.migrations import backfill_company_classification_fields
from app.core.migrations import run_post_schema_migrations
from app.core.schema import initialize_schema
from app.domain.companies.classification import derive_icp_segment as _derive_icp_segment
from app.domain.companies.classification import (
    parse_structured_company_notes as _parse_structured_company_notes,
)
from config import DB_PATH


def init_database():
    """Initialize database with V4 schema."""
    conn = sqlite3.connect(DB_PATH)
    initialize_schema(conn)
    run_post_schema_migrations(conn)

    conn.commit()
    conn.close()
    print(f"✅ Database initialized: {DB_PATH}")


def get_connection():
    """Get database connection."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row  # Return rows as dicts
    return conn


@contextmanager
def db_connection():
    """Context manager for database connections."""
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception as e:
        conn.rollback()
        raise e
    finally:
        conn.close()


def dict_factory(cursor, row):
    """Convert SQL rows to dictionaries."""
    d = {}
    for idx, col in enumerate(cursor.description):
        d[col[0]] = row[idx]
    return d


# ============================================================================
# HELPER FUNCTIONS
# ============================================================================


def add_company(
    domain: str,
    name: str,
    industry: str = None,
    employee_count: int = None,
    country: str = None,
    website: str = None,
    icp_segment: str = None,
    lookalike_score: float = None,
    lookalike_reason: str = None,
    notes: str = None,
) -> int:
    """Add a new company to the universe. Returns company_id."""
    conn = get_connection()
    cursor = conn.cursor()

    normalized_name = (name or "").lower().strip()

    cursor.execute(
        """
        INSERT INTO companies 
        (domain, name, normalized_name, industry, employee_count, country, website,
         icp_segment, lookalike_score, lookalike_reason, notes, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new')
    """,
        (
            domain,
            name,
            normalized_name,
            industry,
            employee_count,
            country,
            website,
            icp_segment,
            lookalike_score,
            lookalike_reason,
            notes,
        ),
    )

    conn.commit()
    company_id = cursor.lastrowid
    conn.close()

    return company_id


def add_signal(
    company_id: int,
    company_domain: str,
    signal_type: str,
    signal_summary: str,
    signal_score: int,
    signal_hash: str,
    signal_source: str = None,
    signal_url: str = None,
    signal_date: str = None,
) -> int:
    """Add a new signal to companies. Returns signal_id."""
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute(
        """
        INSERT INTO signals 
        (company_id, company_domain, signal_type, signal_summary, signal_score, 
         signal_hash, signal_source, signal_url, signal_date, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'new')
    """,
        (
            company_id,
            company_domain,
            signal_type,
            signal_summary,
            signal_score,
            signal_hash,
            signal_source,
            signal_url,
            signal_date,
        ),
    )

    conn.commit()
    signal_id = cursor.lastrowid
    conn.close()

    return signal_id


def add_lead(
    company_id: int,
    company_domain: str,
    first_name: str,
    last_name: str,
    email: str,
    job_title: str,
    signal_id: int = None,
    seniority: str = None,
    linkedin_url: str = None,
    unsubscribe_token: str = None,
) -> int:
    """Add a new lead. Returns lead_id."""
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute(
        """
        INSERT INTO leads
        (company_id, company_domain, first_name, last_name, email, job_title, 
         signal_id, seniority, linkedin_url, unsubscribe_token, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'contact_found')
    """,
        (
            company_id,
            company_domain,
            first_name,
            last_name,
            email,
            job_title,
            signal_id,
            seniority,
            linkedin_url,
            unsubscribe_token,
        ),
    )

    conn.commit()
    lead_id = cursor.lastrowid
    conn.close()

    return lead_id


def update_company_status(company_id: int, status: str):
    """Update company status."""
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute(
        "UPDATE companies SET status = ?, updated_at = ? WHERE id = ?",
        (status, datetime.now().isoformat(), company_id),
    )

    conn.commit()
    conn.close()


def update_lead_status(lead_id: int, status: str):
    """Update lead status."""
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute(
        "UPDATE leads SET status = ?, updated_at = ? WHERE id = ?",
        (status, datetime.now().isoformat(), lead_id),
    )

    conn.commit()
    conn.close()


def get_company_by_domain(domain: str) -> dict:
    """Retrieve company by domain."""
    conn = get_connection()
    conn.row_factory = dict_factory
    cursor = conn.cursor()

    cursor.execute("SELECT * FROM companies WHERE domain = ?", (domain,))
    result = cursor.fetchone()
    conn.close()

    return result


def get_lead_by_email(email: str) -> dict:
    """Retrieve lead by email."""
    conn = get_connection()
    conn.row_factory = dict_factory
    cursor = conn.cursor()

    cursor.execute("SELECT * FROM leads WHERE email = ?", (email,))
    result = cursor.fetchone()
    conn.close()

    return result


if __name__ == "__main__":
    init_database()
