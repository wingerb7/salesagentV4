"""Developer-friendly regression harness for Phase 2 prospecting extraction."""

from __future__ import annotations

import csv
import json
import math
import os
import sys
import tempfile
from typing import Any

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from app.pipeline_v2.prospecting import normalization, prefilters, rules, seed_profile


DEFAULT_FIXTURE_PATH = os.path.join(ROOT_DIR, "data", "fixtures", "prospecting_phase2_golden.json")


def load_fixture(path: str = DEFAULT_FIXTURE_PATH) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _round_component_scores(component_scores: dict[str, float]) -> dict[str, float]:
    return {key: round(value, 2) for key, value in component_scores.items()}


def _lookalike_score_band(score: int | float | None) -> str:
    if score is None:
        return ""
    ratio = float(score)
    if ratio > 1.0:
        ratio = ratio / 100.0
    if ratio < 0.25:
        return "0.00-0.24"
    if ratio < 0.35:
        return "0.25-0.34"
    if ratio < 0.45:
        return "0.35-0.44"
    return "0.45+"


def compute_case_result(
    case: dict[str, Any],
    profile: dict[str, Any],
    seed_profile: dict[str, Any],
    default_threshold_ratio: float,
) -> dict[str, Any]:
    normalized = normalization.normalize_company_candidate(case["raw_search"], case.get("raw_enrich"))
    candidate = dict(normalized)
    segment, source = prefilters.classify_candidate_segment(
        normalized.get("employee_count"),
        normalized.get("description", ""),
        normalized.get("website", ""),
        normalized.get("company_name", ""),
        normalized.get("industry", ""),
    )
    candidate["icp_segment"] = segment
    candidate["icp_segment_source"] = source

    theme_score, theme_keywords, theme_filtered = prefilters.evaluate_theme_match(candidate, profile)
    candidate["theme_match_score"] = theme_score
    candidate["theme_match_keywords"] = theme_keywords
    service_reject, service_matches, service_override = prefilters.service_firm_exclusion(candidate)
    hard_icp = prefilters.passes_hard_icp(candidate)
    passes_icp, icp_reason = hard_icp.accepted, hard_icp.reason

    lookalike_score = None
    matched_keywords: list[str] = []
    component_scores: dict[str, float] = {}
    score_band = ""
    override_matches: list[str] = []
    threshold_ratio = None
    if passes_icp and candidate.get("company_domain"):
        override_matches = rules.strong_icp_override_matches(candidate)
        candidate["strong_icp_override_matches"] = override_matches
        lookalike_score, matched_keywords, component_scores = rules.score_lookalike(candidate, seed_profile)
        candidate["strong_icp_override_matches"] = override_matches
        threshold_ratio = rules.lookalike_threshold_ratio_for_candidate(candidate, default_threshold_ratio)
        score_band = _lookalike_score_band(lookalike_score)

    return {
        "normalized": normalized,
        "segment": {"value": segment, "source": source},
        "theme_match": {
            "score": round(theme_score, 2),
            "keywords": theme_keywords,
            "filtered": theme_filtered,
        },
        "service_firm": {
            "rejected": service_reject,
            "matches": service_matches,
            "override": service_override,
        },
        "hard_icp": {
            "passes": passes_icp,
            "reason": icp_reason,
        },
        "lookalike": {
            "score": lookalike_score,
            "keywords": matched_keywords,
            "components": _round_component_scores(component_scores),
            "score_band": score_band,
            "override_matches": override_matches,
            "threshold_ratio": threshold_ratio,
        },
    }


def _compare(expected: Any, actual: Any, path: str, mismatches: list[str]):
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            mismatches.append(f"{path}: expected dict, got {type(actual).__name__}")
            return
        for key, value in expected.items():
            next_path = f"{path}.{key}" if path else key
            if key not in actual:
                mismatches.append(f"{next_path}: missing in actual result")
                continue
            _compare(value, actual[key], next_path, mismatches)
        return

    if isinstance(expected, list):
        if expected != actual:
            mismatches.append(f"{path}: expected {expected!r}, got {actual!r}")
        return

    if isinstance(expected, float):
        if actual is None or not math.isclose(float(expected), float(actual), rel_tol=0.0, abs_tol=0.01):
            mismatches.append(f"{path}: expected {expected!r}, got {actual!r}")
        return

    if expected != actual:
        mismatches.append(f"{path}: expected {expected!r}, got {actual!r}")


def run_regression(fixture_path: str = DEFAULT_FIXTURE_PATH) -> list[str]:
    fixture = load_fixture(fixture_path)
    profile = dict(fixture["profile"])
    if isinstance(profile.get("countries"), list):
        profile["countries"] = tuple(profile["countries"])
    if isinstance(profile.get("search_text_ideas"), list):
        profile["search_text_ideas"] = tuple(profile["search_text_ideas"])
    default_threshold_ratio, _ = rules.resolve_lookalike_threshold_ratio()

    mismatches: list[str] = []
    with tempfile.TemporaryDirectory(prefix="prospecting_phase2_") as tmpdir:
        seed_csv_path = os.path.join(tmpdir, "seed.csv")
        with open(seed_csv_path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(fixture["seed_rows"][0].keys()))
            writer.writeheader()
            writer.writerows(fixture["seed_rows"])
        seed_profile_dict = seed_profile.build_seed_profile(
            seed_profile.load_seed_companies(seed_csv_path)
        )

        for case in fixture["cases"]:
            actual = compute_case_result(case, profile, seed_profile_dict, default_threshold_ratio)
            _compare(case["expected"], actual, case["name"], mismatches)
    return mismatches


def main() -> int:
    fixture_path = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_FIXTURE_PATH
    mismatches = run_regression(fixture_path)
    if mismatches:
        print("Phase 2 regression mismatches detected:")
        for mismatch in mismatches:
            print(f"  - {mismatch}")
        return 1

    print("Phase 2 regression fixture matched.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
