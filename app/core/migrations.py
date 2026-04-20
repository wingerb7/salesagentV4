from __future__ import annotations

import sqlite3
from datetime import datetime

from app.domain.companies.classification import (
    derive_icp_segment,
    parse_structured_company_notes,
)


def apply_compatibility_migrations(conn: sqlite3.Connection):
    """Apply inline ALTER TABLE compatibility migrations."""
    cursor = conn.cursor()

    try:
        cursor.execute("ALTER TABLE signals ADD COLUMN meta TEXT")
    except Exception:
        pass

    for column_def in [
        "ALTER TABLE companies ADD COLUMN icp_segment TEXT",
        "ALTER TABLE companies ADD COLUMN lookalike_score REAL",
        "ALTER TABLE companies ADD COLUMN lookalike_reason TEXT",
        "ALTER TABLE companies ADD COLUMN website_summary TEXT",
        "ALTER TABLE companies ADD COLUMN website_scraped_at TEXT",
    ]:
        try:
            cursor.execute(column_def)
        except Exception:
            pass

    for column_def in [
        "ALTER TABLE prospecting_query_variant_stats ADD COLUMN page_history_json TEXT NOT NULL DEFAULT '{}'",
        "ALTER TABLE prospecting_query_variant_stats ADD COLUMN bucket_history_json TEXT NOT NULL DEFAULT '{}'",
    ]:
        try:
            cursor.execute(column_def)
        except Exception:
            pass

    try:
        cursor.execute("ALTER TABLE replies ADD COLUMN message_id TEXT")
    except Exception:
        pass


def backfill_company_classification_fields(conn: sqlite3.Connection) -> int:
    """
    Backfill dedicated company classification columns from legacy notes or employee bands.

    Returns the number of company rows updated.
    """
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT id, employee_count, notes, icp_segment, lookalike_score, lookalike_reason
        FROM companies
        """
    )
    rows = cursor.fetchall()
    updates = 0

    for row in rows:
        company_id, employee_count, notes, icp_segment, lookalike_score, lookalike_reason = row
        parsed = parse_structured_company_notes(notes or "")

        next_segment = icp_segment or parsed["icp_segment"] or derive_icp_segment(employee_count)
        next_score = lookalike_score if lookalike_score is not None else parsed["lookalike_score"]
        next_reason = lookalike_reason or parsed["lookalike_reason"]
        next_notes = parsed["clean_notes"] if parsed["clean_notes"] != (notes or "").strip() else notes

        if (
            next_segment == icp_segment
            and next_score == lookalike_score
            and next_reason == lookalike_reason
            and next_notes == notes
        ):
            continue

        cursor.execute(
            """
            UPDATE companies
            SET icp_segment = ?,
                lookalike_score = ?,
                lookalike_reason = ?,
                notes = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                next_segment,
                next_score,
                next_reason,
                next_notes,
                datetime.now().isoformat(),
                company_id,
            ),
        )
        updates += 1

    return updates


def run_post_schema_migrations(conn: sqlite3.Connection):
    """Run compatibility migrations and idempotent backfills after schema creation."""
    apply_compatibility_migrations(conn)
    backfill_company_classification_fields(conn)
