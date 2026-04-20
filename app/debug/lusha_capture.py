"""
Opt-in debug capture helpers for manual Lusha troubleshooting.

This module is not part of the normal runtime path. It keeps a very small
one-shot file-capture surface for tests or explicit manual debugging.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any

_DEFAULT_OUTPUT_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "../../data")
)
_SUCCESS_FILENAME = "lusha_search_success_sample.json"
_FAILURE_FILENAME = "lusha_search_failure_context.json"
_COMPANY_EMPTY_FILENAME = "lusha_company_search_empty_sample.json"
_COMPANY_ENRICH_SUCCESS_FILENAME = "lusha_company_enrich_success_sample.json"

_success_captured = False
_failure_captured = False
_company_empty_captured = False
_company_enrich_success_captured = False
_output_dir = _DEFAULT_OUTPUT_DIR


def reset_debug_capture_state(output_dir: str | None = None):
    """Reset one-shot capture flags. Useful for tests."""
    global _success_captured, _failure_captured, _company_empty_captured
    global _company_enrich_success_captured
    global _output_dir
    _success_captured = False
    _failure_captured = False
    _company_empty_captured = False
    _company_enrich_success_captured = False
    _output_dir = output_dir or _DEFAULT_OUTPUT_DIR


def _capture_path(filename: str) -> str:
    os.makedirs(_output_dir, exist_ok=True)
    return os.path.join(_output_dir, filename)


def _write_json(path: str, payload: dict[str, Any]):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)


def summarize_response_shape(response_json: Any) -> dict[str, Any]:
    """Return a compact summary of top-level and first-result key shapes."""
    if not isinstance(response_json, dict):
        return {
            "response_type": type(response_json).__name__,
            "top_level_keys": [],
            "result_count": 0,
            "first_result_keys": [],
            "first_company_keys": [],
        }

    result_container = ""
    result_items: list[Any] = []
    for key in ("companies", "data", "contacts", "results"):
        value = response_json.get(key)
        if isinstance(value, list):
            result_container = key
            result_items = value
            break

    first_result = result_items[0] if result_items and isinstance(result_items[0], dict) else {}
    first_company = first_result.get("company") if isinstance(first_result, dict) else {}

    return {
        "response_type": "dict",
        "top_level_keys": sorted(response_json.keys()),
        "result_container": result_container,
        "result_count": len(result_items),
        "first_result_keys": sorted(first_result.keys()) if isinstance(first_result, dict) else [],
        "first_company_keys": sorted(first_company.keys()) if isinstance(first_company, dict) else [],
    }


def format_shape_summary(shape_summary: dict[str, Any]) -> str:
    """Format a compact single-line response-shape summary for logs."""
    top_keys = ",".join(shape_summary.get("top_level_keys", [])[:6]) or "n/a"
    first_keys = ",".join(shape_summary.get("first_result_keys", [])[:8]) or "n/a"
    nested_keys = ",".join(shape_summary.get("first_company_keys", [])[:8]) or "n/a"
    return (
        f"container={shape_summary.get('result_container') or 'n/a'} "
        f"count={shape_summary.get('result_count', 0)} "
        f"top_keys={top_keys} "
        f"first_keys={first_keys} "
        f"nested_company_keys={nested_keys}"
    )


def capture_search_success_sample(
    *,
    payload: dict[str, Any],
    page: int,
    response_json: Any,
    source: str,
) -> bool:
    """Persist exactly one successful search sample per process."""
    global _success_captured
    if _success_captured:
        return False

    path = _capture_path(_SUCCESS_FILENAME)
    shape_summary = summarize_response_shape(response_json)
    _write_json(
        path,
        {
            "timestamp": datetime.now().isoformat(),
            "source": source,
            "page": page,
            "request_payload": payload,
            "shape_summary": shape_summary,
            "response_json": response_json,
        },
    )
    _success_captured = True
    print(
        "  🧪 Wrote Lusha success sample: "
        f"{path} | results={shape_summary.get('result_count', 0)} "
        f"| top_keys={', '.join(shape_summary.get('top_level_keys', [])) or 'n/a'}"
    )
    return True


def capture_search_failure_context(
    *,
    payload: dict[str, Any],
    page: int,
    http_status: int | str,
    response_text: str,
    source: str,
    response_json: Any = None,
) -> bool:
    """Persist exactly one failing search context per process."""
    global _failure_captured
    if _failure_captured:
        return False

    path = _capture_path(_FAILURE_FILENAME)
    document: dict[str, Any] = {
        "timestamp": datetime.now().isoformat(),
        "source": source,
        "page": page,
        "http_status": http_status,
        "request_payload": payload,
        "response_text": (response_text or "")[:12000],
    }
    if response_json is not None:
        document["shape_summary"] = summarize_response_shape(response_json)
        document["response_json"] = response_json

    _write_json(path, document)
    _failure_captured = True
    print(
        "  🧪 Wrote Lusha failure context: "
        f"{path} | status={http_status} | source={source}"
    )
    return True


def capture_company_search_empty_sample(
    *,
    endpoint: str,
    payload: dict[str, Any],
    page: int,
    response_json: Any,
    source: str,
) -> bool:
    """Persist exactly one empty-result company-search response sample per process."""
    global _company_empty_captured
    if _company_empty_captured:
        return False

    shape_summary = summarize_response_shape(response_json)
    path = _capture_path(_COMPANY_EMPTY_FILENAME)
    _write_json(
        path,
        {
            "timestamp": datetime.now().isoformat(),
            "endpoint": endpoint,
            "source": source,
            "page": page,
            "request_payload": payload,
            "shape_summary": shape_summary,
            "response_json": response_json,
        },
    )
    _company_empty_captured = True
    print(f"  🧪 Wrote company-search empty sample: {path} | {format_shape_summary(shape_summary)}")
    return True


def capture_company_enrich_success_sample(
    *,
    endpoint: str,
    payload: dict[str, Any],
    response_json: Any,
    source: str,
) -> bool:
    """Persist exactly one successful company-enrich response sample per process."""
    global _company_enrich_success_captured
    if _company_enrich_success_captured:
        return False

    shape_summary = summarize_response_shape(response_json)
    path = _capture_path(_COMPANY_ENRICH_SUCCESS_FILENAME)
    _write_json(
        path,
        {
            "timestamp": datetime.now().isoformat(),
            "endpoint": endpoint,
            "source": source,
            "request_payload": payload,
            "shape_summary": shape_summary,
            "response_json": response_json,
        },
    )
    _company_enrich_success_captured = True
    print(f"  🧪 Wrote company-enrich success sample: {path} | {format_shape_summary(shape_summary)}")
    return True
