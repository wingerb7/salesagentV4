from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from unittest import mock

import app.core.database as db_module
import config
from app.core.schema import initialize_schema
from scripts import prospecting_cursor_admin as cursor_admin


def _init_test_db(path: str) -> None:
    original_config_db_path = config.DB_PATH
    original_module_db_path = db_module.DB_PATH
    config.DB_PATH = path
    db_module.DB_PATH = path
    try:
        conn = sqlite3.connect(path)
        initialize_schema(conn)
        conn.commit()
        conn.close()
    finally:
        config.DB_PATH = original_config_db_path
        db_module.DB_PATH = original_module_db_path


class TestProspectingCursorAdmin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="prospecting_cursor_admin_")
        cls.db_path = os.path.join(cls._tmpdir.name, "test.db")
        _init_test_db(cls.db_path)

    @classmethod
    def tearDownClass(cls):
        cls._tmpdir.cleanup()

    def setUp(self):
        self._db_patcher = mock.patch.object(db_module, "DB_PATH", self.db_path)
        self._config_patcher = mock.patch.object(config, "DB_PATH", self.db_path)
        self._db_patcher.start()
        self._config_patcher.start()
        conn = sqlite3.connect(self.db_path)
        conn.execute("DELETE FROM prospecting_page_cursor")
        conn.commit()
        conn.close()

    def tearDown(self):
        self._config_patcher.stop()
        self._db_patcher.stop()

    def test_list_and_reset_cursor_rows(self):
        cursor_admin.reset_cursor(self.db_path, "financial_infrastructure", page=2)
        cursor_admin.reset_cursor(self.db_path, "ecommerce_operations", page=4)

        rows = cursor_admin.list_cursors(self.db_path)
        self.assertEqual([row["query_variant"] for row in rows], ["ecommerce_operations", "financial_infrastructure"])
        self.assertEqual([row["last_page"] for row in rows], [3, 1])

        cursor_admin.reset_cursor(self.db_path, "financial_infrastructure", page=0)
        rows = cursor_admin.list_cursors(self.db_path, "financial_infrastructure")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["last_page"], -1)

    def test_reset_all_cursors_updates_every_row(self):
        cursor_admin.reset_cursor(self.db_path, "financial_infrastructure", page=2)
        cursor_admin.reset_cursor(self.db_path, "ecommerce_operations", page=4)

        updated = cursor_admin.reset_all_cursors(self.db_path, page=1)
        self.assertEqual(updated, 2)

        rows = cursor_admin.list_cursors(self.db_path)
        self.assertEqual([row["last_page"] for row in rows], [0, 0])

    def test_main_list_and_reset_commands(self):
        cursor_admin.reset_cursor(self.db_path, "financial_infrastructure", page=2)

        with mock.patch("builtins.print") as print_mock:
            exit_code = cursor_admin.main(["--db-path", self.db_path, "list"])
        self.assertEqual(exit_code, 0)
        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn("financial_infrastructure", printed)
        self.assertIn("last_page", printed)

        with mock.patch("builtins.print") as print_mock:
            exit_code = cursor_admin.main(
                ["--db-path", self.db_path, "reset", "--query-variant", "financial_infrastructure"]
            )
        self.assertEqual(exit_code, 0)
        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn("Reset financial_infrastructure to page 0.", printed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
