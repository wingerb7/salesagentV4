import unittest
from unittest import mock

from app.pipeline_v2.prospecting import lusha_company_filter_resolver as resolver_module


class TestLushaCompanyFilterResolver(unittest.TestCase):
    def test_fetch_company_sizes_catalog_normalizes_real_min_max_entries(self):
        response = mock.Mock()
        response.json.return_value = [
            {"min": 1, "max": 10},
            {"min": "250", "max": "2000"},
            {"min": None, "max": 5},
        ]
        response.raise_for_status.return_value = None

        requests_module = mock.Mock()
        requests_module.get.return_value = response

        catalog = resolver_module.fetch_company_sizes_catalog(api_key="test-key", requests_module=requests_module)

        self.assertEqual(catalog, ({"min": 1, "max": 10}, {"min": 250, "max": 2000}))
        requests_module.get.assert_called_once_with(
            resolver_module.LUSHA_COMPANY_FILTER_SIZES_URL,
            headers={"Content-Type": "application/json", "api_key": "test-key"},
            timeout=20,
        )

    def test_resolve_company_location_query_posts_text_and_uses_returned_location(self):
        response = mock.Mock()
        response.json.return_value = [
            {
                "country": "United States",
                "continent": "North America",
                "country_grouping": "na",
            }
        ]
        response.raise_for_status.return_value = None

        requests_module = mock.Mock()
        requests_module.post.return_value = response

        with (
            mock.patch.object(resolver_module, "load_company_location_cache", return_value={}),
            mock.patch.object(resolver_module, "save_company_location_cache"),
        ):
            resolution = resolver_module.resolve_company_location_query(
                "Netherlands",
                api_key="test-key",
                requests_module=requests_module,
            )

        self.assertTrue(resolution.resolved)
        self.assertEqual(
            resolution.emitted,
            {"country": "United States", "continent": "North America", "country_grouping": "na"},
        )
        requests_module.post.assert_called_once_with(
            resolver_module.LUSHA_COMPANY_FILTER_LOCATIONS_URL,
            json={"text": "Netherlands"},
            headers={"Content-Type": "application/json", "api_key": "test-key"},
            timeout=20,
        )

    def test_resolve_company_main_industry_uses_real_main_industry_id(self):
        catalog = (
            {
                "main_industry": "Transportation & Logistics",
                "main_industry_id": 16,
            },
        )

        resolution = resolver_module.resolve_company_main_industry("Transportation & Logistics", industries_catalog=catalog)

        self.assertTrue(resolution.resolved)
        self.assertEqual(resolution.matched_main_industry, "Transportation & Logistics")
        self.assertEqual(resolution.main_industry_id, 16)


if __name__ == "__main__":
    unittest.main(verbosity=2)
