import os
import sys
import unittest
from unittest import mock

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from app.pipeline_v2.prospecting import company_search_filters as filters_module
from app.pipeline_v2.prospecting.lusha_company_filter_resolver import (
    IndustryResolution,
    LocationResolution,
    SizeRangeResolution,
)


def _resolved_location(country: str = "Netherlands") -> LocationResolution:
    emitted = {"country": country, "continent": "Europe", "country_grouping": "eu"}
    return LocationResolution(
        input_text=country,
        candidates=(emitted,),
        matched=emitted,
        emitted=emitted,
        resolved=True,
    )


class TestCompanySearchFilters(unittest.TestCase):
    def test_legacy_text_only_profiles_keep_legacy_mode_and_do_not_synthesize_variants(self):
        profile = {
            "name": "legacy_text_only_profile",
            "query_variants": [
                {"label": "legacy_a", "search_text": "banking operations"},
                {"label": "legacy_b", "search_text": "insurance operations"},
            ],
        }

        self.assertEqual(filters_module.profile_search_mode(profile), "legacy_text_only")
        self.assertEqual(filters_module.profile_variant_labels(profile), ["legacy_a", "legacy_b"])
        self.assertEqual(filters_module.profile_query_variants(profile)[0]["label"], "legacy_a")

    def test_filter_only_structured_profiles_emit_only_structured_fields(self):
        profile = {
            "name": "nl_logistics_midmarket",
            "search_mode": "filter_only_structured",
            "countries": ("NL",),
            "search_filters": {
                "company_size_ranges": [
                    {"min": 201, "max": 500},
                    {"min": 501, "max": 1000},
                    {"min": 1001, "max": 5000},
                ],
                "industries": ["Transportation & Logistics"],
            },
        }
        variant = {
            "label": "nl_logistics_midmarket__structured",
            "search_text": "logistics company netherlands",
        }

        with (
            mock.patch.object(filters_module, "resolve_company_location_query", return_value=_resolved_location()),
            mock.patch.object(
                filters_module,
                "load_company_sizes_catalog",
                return_value=(
                    {"min": 201, "max": 500},
                    {"min": 501, "max": 1000},
                    {"min": 1001, "max": 5000},
                ),
            ),
            mock.patch.object(filters_module, "load_company_industries_catalog", return_value=(
                {"main_industry": "Transportation & Logistics", "main_industry_id": 16},
            )),
        ):
            payload = filters_module.build_company_search_payload(profile, variant, page=0, api_key="test-key")

        include = payload["filters"]["companies"]["include"]

        self.assertEqual(filters_module.profile_search_mode(profile), "filter_only_structured")
        self.assertEqual(filters_module.profile_variant_labels(profile), ["nl_logistics_midmarket__structured"])
        self.assertEqual(payload["pages"], {"page": 0, "size": 10})
        self.assertEqual(set(include), {"locations", "sizes", "mainIndustriesIds"})
        self.assertEqual(include["locations"], [{"country": "Netherlands", "continent": "Europe", "country_grouping": "eu"}])
        self.assertEqual(
            include["sizes"],
            [{"min": 201, "max": 500}, {"min": 501, "max": 1000}, {"min": 1001, "max": 5000}],
        )
        self.assertEqual(include["mainIndustriesIds"], [16])
        self.assertNotIn("searchText", include)
        self.assertNotIn("revenues", include)

    def test_filter_only_structured_profiles_hard_fail_when_location_does_not_resolve(self):
        profile = {
            "name": "nl_logistics_midmarket",
            "search_mode": "filter_only_structured",
            "countries": ("NL",),
            "search_filters": {
                "company_size_ranges": [
                    {"min": 201, "max": 500},
                    {"min": 501, "max": 1000},
                    {"min": 1001, "max": 5000},
                ],
                "industries": ["Transportation & Logistics"],
            },
        }
        variant = {"label": "nl_logistics_midmarket__structured", "search_text": "logistics company netherlands"}

        with (
            mock.patch.object(
                filters_module,
                "resolve_company_location_query",
                return_value=LocationResolution(input_text="Netherlands", reason="location_not_in_catalog"),
            ),
            mock.patch.object(
                filters_module,
                "load_company_sizes_catalog",
                return_value=(
                    {"min": 201, "max": 500},
                    {"min": 501, "max": 1000},
                    {"min": 1001, "max": 5000},
                ),
            ),
            mock.patch.object(filters_module, "load_company_industries_catalog", return_value=(
                {"main_industry": "Transportation & Logistics", "main_industry_id": 16},
            )),
        ):
            with self.assertRaises(filters_module.CompanySearchPlanningError) as ctx:
                filters_module.build_company_search_payload(profile, variant, page=0, api_key="test-key")

        self.assertEqual(str(ctx.exception), "location_resolution_required_for_filter_only")
        self.assertEqual(ctx.exception.plan.skip_reason, "location_resolution_required_for_filter_only")
        self.assertTrue(ctx.exception.plan.industry_resolution_succeeded)

    def test_filter_only_structured_profiles_hard_fail_when_size_does_not_resolve(self):
        profile = {
            "name": "nl_logistics_midmarket",
            "search_mode": "filter_only_structured",
            "countries": ("NL",),
            "search_filters": {
                "company_size_ranges": [
                    {"min": 201, "max": 500},
                    {"min": 501, "max": 1000},
                    {"min": 1001, "max": 5000},
                ],
                "industries": ["Transportation & Logistics"],
            },
        }
        variant = {"label": "nl_logistics_midmarket__structured", "search_text": "logistics company netherlands"}

        with (
            mock.patch.object(filters_module, "resolve_company_location_query", return_value=_resolved_location()),
            mock.patch.object(filters_module, "load_company_sizes_catalog", return_value=()),
            mock.patch.object(filters_module, "fetch_company_sizes_catalog", return_value=()),
            mock.patch.object(filters_module, "load_company_industries_catalog", return_value=(
                {"main_industry": "Transportation & Logistics", "main_industry_id": 16},
            )),
        ):
            with self.assertRaises(filters_module.CompanySearchPlanningError) as ctx:
                filters_module.build_company_search_payload(profile, variant, page=0, api_key="test-key")

        self.assertEqual(str(ctx.exception), "size_resolution_required_for_filter_only")
        self.assertEqual(ctx.exception.plan.skip_reason, "size_resolution_required_for_filter_only")

    def test_filter_only_structured_profiles_hard_fail_when_industries_do_not_resolve(self):
        profile = {
            "name": "nl_energy_enterprise",
            "search_mode": "filter_only_structured",
            "countries": ("NL",),
            "search_filters": {
                "company_size_ranges": [
                    {"min": 201, "max": 500},
                    {"min": 501, "max": 1000},
                    {"min": 1001, "max": 5000},
                ],
                "industries": ["Utilities"],
            },
        }
        variant = {"label": "nl_energy_enterprise__structured", "search_text": "energy company netherlands"}

        with (
            mock.patch.object(filters_module, "resolve_company_location_query", return_value=_resolved_location()),
            mock.patch.object(
                filters_module,
                "load_company_sizes_catalog",
                return_value=(
                    {"min": 201, "max": 500},
                    {"min": 501, "max": 1000},
                    {"min": 1001, "max": 5000},
                ),
            ),
            mock.patch.object(filters_module, "load_company_industries_catalog", return_value=()),
            mock.patch.object(filters_module, "fetch_company_industries_catalog", return_value=()),
        ):
            with self.assertRaises(filters_module.CompanySearchPlanningError) as ctx:
                filters_module.build_company_search_payload(profile, variant, page=0, api_key="test-key")

        self.assertEqual(str(ctx.exception), "industry_resolution_required_for_filter_only")
        self.assertEqual(ctx.exception.plan.skip_reason, "industry_resolution_required_for_filter_only")
        self.assertFalse(ctx.exception.plan.industry_resolution_succeeded)

    def test_filter_only_profiles_synthesize_a_stable_variant_label(self):
        profile = {
            "name": "Filter Only Profile",
            "search_filters": {
                "company_size_ranges": [{"min": 250, "max": 2000}],
                "revenue_ranges": [{"min": 10000000, "max": 250000000}],
            },
        }

        self.assertEqual(filters_module.profile_search_mode(profile), "filter_first")
        self.assertEqual(
            filters_module.profile_variant_labels(profile),
            ["filter_only_profile__structured"],
        )
        with (
            mock.patch.object(
                filters_module,
                "load_company_sizes_catalog",
                return_value=(
                    {"min": 201, "max": 500},
                    {"min": 501, "max": 1000},
                    {"min": 1001, "max": 5000},
                ),
            ),
            mock.patch.object(
                filters_module,
                "load_company_industries_catalog",
                return_value=({"main_industry": "Unused", "main_industry_id": 1},),
            ),
        ):
            summary = filters_module.summarize_applied_filters(profile)
        self.assertIn("sizes=250-2000", summary)
        self.assertIn("revenues=10000000-250000000", summary)


if __name__ == "__main__":
    unittest.main(verbosity=2)
