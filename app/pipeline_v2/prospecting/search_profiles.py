"""
Static search-profile definitions for company-first prospecting retrieval.

These profiles sit between hard ICP guardrails and downstream lookalike scoring.
They define small, debuggable retrieval batches rather than broad all-market queries.
"""
from __future__ import annotations

from typing import Iterable


def _structured_search_filters(**kwargs) -> dict[str, object]:
    return {key: value for key, value in kwargs.items() if value}


def _variant(label: str, search_text: str, family: str = "") -> dict[str, str]:
    return {
        "label": str(label).strip(),
        "family": (family or label).strip(),
        "search_text": str(search_text).strip(),
    }


def _search_texts(variants: tuple[dict[str, str], ...]) -> tuple[str, ...]:
    return tuple(variant["search_text"] for variant in variants if variant.get("search_text"))


def _variants_from_texts(prefix: str, search_texts: Iterable[str], family: str) -> tuple[dict[str, str], ...]:
    return tuple(
        _variant(f"{prefix}_{index}", search_text, family)
        for index, search_text in enumerate(search_texts, start=1)
        if str(search_text).strip()
    )


def load_search_profiles(seed_profile: dict | None = None) -> list[dict]:
    _ = seed_profile  # reserved for future profile generation

    # ---------------------------
    # NL FINANCIAL SERVICES (ENTERPRISE)
    # ---------------------------
    nl_finserv_search_filters = _structured_search_filters(
        company_size_ranges=(
            {"min": 201, "max": 500},
            {"min": 501, "max": 1000},
            {"min": 1001, "max": 5000},
        ),
        industries=(
            "Finance",
        ),
    )

    # ---------------------------
    # NL CONSUMER / RETAIL
    # ---------------------------
    nl_consumer_search_filters = _structured_search_filters(
        company_size_ranges=(
            {"min": 201, "max": 500},
            {"min": 501, "max": 1000},
            {"min": 1001, "max": 5000},
        ),
        industries=(
            "Retail & Wholesale Trade",
        ),
    )

    # ---------------------------
    # NL INDUSTRIAL
    # ---------------------------
    nl_industrial_search_filters = _structured_search_filters(
        company_size_ranges=(
            {"min": 201, "max": 500},
            {"min": 501, "max": 1000},
            {"min": 1001, "max": 5000},
        ),
        industries=(
            "Manufacturing",
        ),
    )

    # ---------------------------
    # NL ENERGY
    # ---------------------------
    nl_energy_search_filters = _structured_search_filters(
        company_size_ranges=(
            {"min": 201, "max": 500},
            {"min": 501, "max": 1000},
            {"min": 1001, "max": 5000},
        ),
        industries=(
            "Utilities",
        ),
    )

    # ---------------------------
    # NL LOGISTICS
    # ---------------------------
    nl_logistics_search_filters = _structured_search_filters(
        company_size_ranges=(
            {"min": 201, "max": 500},
            {"min": 501, "max": 1000},
            {"min": 1001, "max": 5000},
        ),
        industries=(
            "Transportation & Logistics",
        ),
    )

    # ---------------------------
    # NL HEALTHCARE
    # ---------------------------
    nl_healthcare_search_filters = _structured_search_filters(
        company_size_ranges=(
            {"min": 201, "max": 500},
            {"min": 501, "max": 1000},
            {"min": 1001, "max": 5000},
        ),
        industries=(
            "Healthcare",
        ),
    )

    # ---------------------------
    # DACH INDUSTRIAL
    # ---------------------------
    dach_industrial_variants = (
        _variant("industrial_enterprise", "industrial manufacturing enterprise production operations", "industrial"),
        _variant("engineering_operations", "engineering manufacturing supply chain operations", "industrial"),
        _variant("machinery_enterprise", "machinery industrial production company operations", "industrial"),
        _variant("process_industry", "chemical industrial production plant operations", "industrial"),
        _variant("factory_operations", "factory operations industrial manufacturing company", "industrial"),
        _variant("industrial_analytics", "industrial analytics production data platform", "industrial"),
        _variant("supply_chain_industry", "industrial supply chain logistics manufacturing enterprise", "industrial"),
        _variant("production_planning", "production planning manufacturing enterprise systems", "industrial"),
    )

    # ---------------------------
    # NORDICS ENTERPRISE (FIXED)
    # ---------------------------
    nordics_enterprise_variants = (
        _variant("energy_enterprise", "energy utility enterprise operations data platform", "enterprise_governance"),
        _variant("telecom_enterprise", "telecom operator enterprise data platform", "enterprise_governance"),
        _variant("banking_nordics", "banking group nordics enterprise operations", "enterprise_governance"),
        _variant("enterprise_platform", "enterprise company nordics data platform governance", "enterprise_governance"),
        _variant("utilities_operations", "utilities operations enterprise systems nordics", "enterprise_governance"),
        _variant("telecom_analytics", "telecom analytics data platform nordics enterprise", "enterprise_governance"),
        _variant("energy_data", "energy data platform enterprise nordics", "enterprise_governance"),
        _variant("enterprise_reporting", "enterprise reporting data platform nordics company", "enterprise_governance"),
    )

    return [
        {
            "name": "nl_finserv_enterprise",
            "countries": ("NL",),
            "segment_target": "multinational",
            "search_mode": "filter_only_structured",
            "theme": "business unit reporting, governance across domains and data platform modernization for financial services",
            "search_filters": nl_finserv_search_filters,
            "query_variants_per_run": 1,
            "paging_mode": "cursor",
            "max_search_results": 10,
            "max_enrich_candidates": 5,
            "priority_order": 10,
        },
        {
            "name": "nl_consumer_midmarket",
            "countries": ("NL",),
            "segment_target": "mid_market",
            "search_mode": "filter_only_structured",
            "theme": "supply chain visibility, inventory planning and customer analytics for consumer operators",
            "search_filters": nl_consumer_search_filters,
            "query_variants_per_run": 1,
            "paging_mode": "cursor",
            "max_search_results": 10,
            "max_enrich_candidates": 5,
            "priority_order": 20,
        },
        {
            "name": "nl_industrial_midmarket",
            "countries": ("NL",),
            "segment_target": "mid_market",
            "search_mode": "filter_only_structured",
            "theme": "production planning, supply chain visibility and factory analytics for industrial operators",
            "search_filters": nl_industrial_search_filters,
            "query_variants_per_run": 1,
            "paging_mode": "cursor",
            "max_search_results": 10,
            "max_enrich_candidates": 5,
            "priority_order": 30,
        },
        {
            "name": "nl_energy_enterprise",
            "countries": ("NL",),
            "segment_target": "multinational",
            "search_mode": "filter_only_structured",
            "theme": "data platform analytics, governance and reporting for energy and utilities operators",
            "search_filters": nl_energy_search_filters,
            "query_variants_per_run": 1,
            "paging_mode": "cursor",
            "max_search_results": 10,
            "max_enrich_candidates": 5,
            "priority_order": 40,
        },
        {
            "name": "nl_logistics_midmarket",
            "countries": ("NL",),
            "segment_target": "mid_market",
            "search_mode": "filter_only_structured",
            "theme": "supply chain visibility, logistics operations and transport analytics for logistics operators",
            "search_filters": nl_logistics_search_filters,
            "query_variants_per_run": 1,
            "paging_mode": "cursor",
            "max_search_results": 10,
            "max_enrich_candidates": 5,
            "priority_order": 50,
        },
        {
            "name": "nl_healthcare_midmarket",
            "countries": ("NL",),
            "segment_target": "mid_market",
            "search_mode": "filter_only_structured",
            "theme": "healthcare reporting, clinical analytics and data platform modernization for healthcare providers",
            "search_filters": nl_healthcare_search_filters,
            "query_variants_per_run": 1,
            "paging_mode": "cursor",
            "max_search_results": 10,
            "max_enrich_candidates": 5,
            "priority_order": 60,
        },
        {
            "name": "dach_industrial_midmarket",
            "countries": ("DE", "AT", "CH"),
            "segment_target": "mid_market",
            "theme": "supply chain visibility, production planning and reporting reliability for industrial operators",
            "query_variants": dach_industrial_variants,
            "search_text_ideas": _search_texts(dach_industrial_variants),
            "query_variants_per_run": 2,
            "paging_mode": "cursor",
            "max_search_results": 10,
            "max_enrich_candidates": 5,
            "priority_order": 70,
        },
        {
            "name": "nordics_enterprise_governance",
            "countries": ("NO", "DK", "SE"),
            "segment_target": "multinational",
            "theme": "governance across domains, business unit reporting and platform operating model",
            "query_variants": nordics_enterprise_variants,
            "search_text_ideas": _search_texts(nordics_enterprise_variants),
            "query_variants_per_run": 2,
            "paging_mode": "cursor",
            "max_search_results": 10,
            "max_enrich_candidates": 5,
            "priority_order": 80,
        },
    ]
