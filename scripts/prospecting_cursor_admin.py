#!/usr/bin/env python3
"""
prospecting_cursor_admin.py - Inspect and reset prospecting page cursors.

Usage:
  python3 scripts/prospecting_cursor_admin.py list
  python3 scripts/prospecting_cursor_admin.py list --query-variant financial_infrastructure
  python3 scripts/prospecting_cursor_admin.py reset --query-variant financial_infrastructure
  python3 scripts/prospecting_cursor_admin.py reset --query-variant financial_infrastructure --page 3
  python3 scripts/prospecting_cursor_admin.py reset-all
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from typing import Iterable

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from config import DB_PATH


def connect(db_path: str | None = None) -> sqlite3.Connection:
    path = db_path or DB_PATH
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def list_cursors(db_path: str | None = None, query_variant: str | None = None) -> list[sqlite3.Row]:
    conn = connect(db_path)
    cur = conn.cursor()
    if query_variant:
        cur.execute(
            """SELECT query_variant, last_page, updated_at
               FROM prospecting_page_cursor
               WHERE query_variant = ?
               ORDER BY query_variant""",
            (query_variant,),
        )
    else:
        cur.execute(
            """SELECT query_variant, last_page, updated_at
               FROM prospecting_page_cursor
               ORDER BY query_variant"""
        )
    rows = cur.fetchall()
    conn.close()
    return rows


def reset_cursor(db_path: str | None, query_variant: str, page: int = 0) -> None:
    conn = connect(db_path)
    conn.execute(
        """
        INSERT INTO prospecting_page_cursor (query_variant, last_page, updated_at)
        VALUES (?, ?, datetime('now'))
        ON CONFLICT(query_variant) DO UPDATE SET
            last_page = excluded.last_page,
            updated_at = excluded.updated_at
        """,
        (query_variant, int(page) - 1),
    )
    conn.commit()
    conn.close()


def reset_all_cursors(db_path: str | None, page: int = 0) -> int:
    conn = connect(db_path)
    cur = conn.cursor()
    cur.execute(
        """UPDATE prospecting_page_cursor
           SET last_page = ?,
               updated_at = datetime('now')""",
        (int(page) - 1,),
    )
    updated = cur.rowcount
    conn.commit()
    conn.close()
    return updated


def _print_rows(rows: Iterable[sqlite3.Row]) -> None:
    rows = list(rows)
    if not rows:
        print("No prospecting cursors found.")
        return
    print("query_variant\tlast_page\tupdated_at")
    for row in rows:
        print(f"{row['query_variant']}\t{row['last_page']}\t{row['updated_at']}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Inspect or reset prospecting page cursors.")
    parser.add_argument(
        "--db-path",
        default=DB_PATH,
        help="SQLite database path (defaults to config.DB_PATH).",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    list_parser = subparsers.add_parser("list", help="Show the stored cursor rows.")
    list_parser.add_argument(
        "--query-variant",
        default="",
        help="Optional query_variant filter.",
    )

    reset_parser = subparsers.add_parser("reset", help="Reset a single query_variant cursor.")
    reset_parser.add_argument("--query-variant", required=True, help="Cursor key to reset.")
    reset_parser.add_argument(
        "--page",
        type=int,
        default=0,
        help="Page to fetch on the next run (defaults to 0).",
    )

    reset_all_parser = subparsers.add_parser("reset-all", help="Reset all cursor rows to a page.")
    reset_all_parser.add_argument(
        "--page",
        type=int,
        default=0,
        help="Page to fetch on the next run for every cursor row (defaults to 0).",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "list":
        _print_rows(list_cursors(args.db_path, args.query_variant.strip() or None))
        return 0

    if args.command == "reset":
        reset_cursor(args.db_path, args.query_variant.strip(), page=args.page)
        print(f"Reset {args.query_variant.strip()} to page {args.page}.")
        return 0

    if args.command == "reset-all":
        updated = reset_all_cursors(args.db_path, page=args.page)
        print(f"Reset {updated} cursor row(s) to page {args.page}.")
        return 0

    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
