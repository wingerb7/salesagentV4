import os
import sqlite3
import tempfile
import unittest

from app.core.migrations import backfill_company_classification_fields
from app.domain.companies.classification import (
    derive_icp_segment,
    parse_structured_company_notes,
)


class TestDatabaseRefactor(unittest.TestCase):
    def test_parse_structured_company_notes_extracts_metadata_and_cleans_notes(self):
        parsed = parse_structured_company_notes(
            "icp_segment=multinational; lookalike_score=91.5; seed_keywords=data mesh, ai | priority account"
        )

        self.assertEqual(parsed["icp_segment"], "multinational")
        self.assertEqual(parsed["lookalike_score"], 91.5)
        self.assertEqual(parsed["lookalike_reason"], "Matched seed keywords: data mesh, ai")
        self.assertEqual(parsed["clean_notes"], "priority account")

    def test_derive_icp_segment_uses_employee_bands(self):
        self.assertIsNone(derive_icp_segment(None))
        self.assertIsNone(derive_icp_segment(100))
        self.assertEqual(derive_icp_segment(500), "mid_market")
        self.assertEqual(derive_icp_segment(5000), "multinational")

    def test_backfill_company_classification_fields_updates_legacy_rows(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "classification.sqlite")
            conn = sqlite3.connect(db_path)
            cursor = conn.cursor()
            cursor.execute(
                """
                CREATE TABLE companies (
                    id INTEGER PRIMARY KEY,
                    employee_count INTEGER,
                    notes TEXT,
                    icp_segment TEXT,
                    lookalike_score REAL,
                    lookalike_reason TEXT,
                    updated_at TEXT
                )
                """
            )
            cursor.execute(
                """
                INSERT INTO companies
                (id, employee_count, notes, icp_segment, lookalike_score, lookalike_reason, updated_at)
                VALUES
                (1, 1200, 'icp_segment=multinational; lookalike_score=88; seed_keywords=ai platform | keep me', NULL, NULL, NULL, '2026-01-01T00:00:00')
                """
            )
            conn.commit()

            updated = backfill_company_classification_fields(conn)
            conn.commit()

            self.assertEqual(updated, 1)
            cursor.execute(
                """
                SELECT icp_segment, lookalike_score, lookalike_reason, notes
                FROM companies
                WHERE id = 1
                """
            )
            icp_segment, lookalike_score, lookalike_reason, notes = cursor.fetchone()
            conn.close()

            self.assertEqual(icp_segment, "multinational")
            self.assertEqual(lookalike_score, 88.0)
            self.assertEqual(lookalike_reason, "Matched seed keywords: ai platform")
            self.assertEqual(notes, "keep me")


if __name__ == "__main__":
    unittest.main(verbosity=2)
