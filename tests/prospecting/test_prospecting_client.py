import unittest
from unittest import mock

from app.pipeline_v2.prospecting import client as client_module
from app.pipeline_v2.prospecting import company_search_filters as filters_module
from app.pipeline_v2.prospecting.lusha_company_filter_resolver import LocationResolution


def _resolved_location() -> LocationResolution:
    emitted = {"country": "Netherlands", "continent": "Europe", "country_grouping": "eu"}
    return LocationResolution(
        input_text="Netherlands",
        candidates=(emitted,),
        matched=emitted,
        emitted=emitted,
        resolved=True,
    )


class TestProspectingClient(unittest.TestCase):
    def test_build_search_payload_for_active_nl_profiles_emits_only_structured_fields(self):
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
            "max_search_results": 5,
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
            payload = client_module._build_search_payload(profile, variant, page=2, api_key="test-key")

        include = payload["filters"]["companies"]["include"]

        self.assertEqual(payload["pages"], {"page": 2, "size": 10})
        self.assertEqual(set(include), {"locations", "sizes", "mainIndustriesIds"})
        self.assertEqual(include["locations"], [{"country": "Netherlands", "continent": "Europe", "country_grouping": "eu"}])
        self.assertEqual(
            include["sizes"],
            [{"min": 201, "max": 500}, {"min": 501, "max": 1000}, {"min": 1001, "max": 5000}],
        )
        self.assertEqual(include["mainIndustriesIds"], [16])
        self.assertNotIn("searchText", include)
        self.assertNotIn("revenues", include)

    def test_build_search_payload_uses_search_text_for_legacy_profiles(self):
        profile = {"search_filters": {}}
        variant = {"label": "legacy_a", "search_text": "banking operations"}

        with (
            mock.patch.object(filters_module, "load_company_sizes_catalog", return_value=({"min": 1, "max": 10},)),
            mock.patch.object(filters_module, "load_company_industries_catalog", return_value=(
                {"main_industry": "Unused", "main_industry_id": 1},
            )),
        ):
            payload = client_module._build_search_payload(profile, variant, page=3)
        include = payload["filters"]["companies"]["include"]

        self.assertEqual(include["searchText"], "banking operations")
        self.assertNotIn("sizes", include)
        self.assertNotIn("revenues", include)

    def test_build_search_payload_omits_empty_structured_filters(self):
        profile = {"search_filters": {}}
        variant = {"label": "legacy_a", "search_text": ""}

        with (
            mock.patch.object(filters_module, "load_company_sizes_catalog", return_value=({"min": 1, "max": 10},)),
            mock.patch.object(filters_module, "load_company_industries_catalog", return_value=(
                {"main_industry": "Unused", "main_industry_id": 1},
            )),
        ):
            payload = client_module._build_search_payload(profile, variant, page=3)
        include = payload["filters"]["companies"]["include"]

        self.assertEqual(include, {})
        self.assertNotIn("sizes", include)
        self.assertNotIn("revenues", include)
        self.assertNotIn("searchText", include)

    def test_search_companies_logs_when_prospecting_credit_cap_blocks_call(self):
        client = client_module.LushaCompanyClient("test-key")
        with (
            mock.patch(
                "app.pipeline_v2.prospecting.client.check_resource_capacity",
                return_value=mock.Mock(
                    allowed=False,
                    reason="lusha_daily_prospecting_cap_exceeded",
                    used_today=30,
                    remaining_total=0,
                    stage="prospecting",
                ),
            ),
            mock.patch("builtins.print") as print_mock,
        ):
            result = client.search_companies({"pages": {"page": 0, "size": 10}}, page=0)

        self.assertEqual(result.error_category, "lusha_daily_prospecting_cap_exceeded")
        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn("[prospecting] stopped_due_to_credit_cap used=30", printed)

    def test_search_logs_resolved_fields_and_emitted_field_summary(self):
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
            mock.patch.object(
                client_module.LushaCompanyClient,
                "search_companies",
                return_value=client_module.CompanySearchResponse(request_id="req-1", companies=[]),
            ),
            mock.patch("builtins.print") as print_mock,
        ):
            client_module.search(profile, variant, page=0, api_key="test-key")

        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn("search_mode=filter_only_structured", printed)
        self.assertIn(
            "size_resolution=configured=201-500 matched=201-500|configured=501-1000 matched=501-1000|configured=1001-5000 matched=1001-5000",
            printed,
        )
        self.assertIn(
            "location_resolution=input=Netherlands matched={\"continent\": \"Europe\", \"country\": \"Netherlands\", \"country_grouping\": \"eu\"}",
            printed,
        )
        self.assertIn(
            "industry_resolution=configured=Transportation & Logistics matched_main_industry=Transportation & Logistics resolved_main_industry_id=16",
            printed,
        )
        self.assertIn("industry_resolution_succeeded=true", printed)
        self.assertIn("emitted=locations,sizes,mainIndustriesIds", printed)
        self.assertNotIn("searchText", printed)
        self.assertNotIn("revenues", printed)

    def test_search_skips_active_nl_filter_only_profiles_when_industries_do_not_resolve(self):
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
            mock.patch.object(client_module.LushaCompanyClient, "search_companies") as search_companies_mock,
            mock.patch("builtins.print") as print_mock,
        ):
            result = client_module.search(profile, variant, page=0, api_key="test-key")

        self.assertEqual(result.error, "industry_resolution_required_for_filter_only")
        search_companies_mock.assert_not_called()
        printed = " ".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn("search_mode=filter_only_structured", printed)
        self.assertIn("emitted=none", printed)
        self.assertIn("skip_reason=industry_resolution_required_for_filter_only", printed)
        self.assertIn("industry_resolution=", printed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
