import unittest
from unittest import mock
from types import SimpleNamespace

from app.domain.leads.contact_selection import select_best_contact
from app.integrations.lusha.contact_prospecting import ContactEnrichResponse


class TestContactSelectionRefactor(unittest.TestCase):
    def setUp(self):
        self._resource_capacity_patcher = mock.patch(
            "app.domain.leads.contact_selection.check_stage_resource_capacity",
            return_value=SimpleNamespace(allowed=True, reason=""),
        )
        self._resource_capacity_patcher.start()

    def tearDown(self):
        self._resource_capacity_patcher.stop()

    def test_select_best_contact_returns_selection_metadata(self):
        contact_client = mock.Mock()
        contact_client.search.return_value = SimpleNamespace(
            request_id="req-1",
            contacts=[
                {
                    "contactId": "c-1",
                    "name": "Alice Example",
                    "jobTitle": "Chief Data Officer",
                    "hasWorkEmail": True,
                    "hasEmails": True,
                }
            ],
            error_category="",
        )
        contact_client.enrich.return_value = ContactEnrichResponse(
            contacts={
                "c-1": {
                    "data": {
                        "fullName": "Alice Example",
                        "jobTitle": "Chief Data Officer",
                        "emailAddresses": [{"email": "alice@example.com"}],
                    }
                }
            }
        )

        result = select_best_contact(
            company_id=1,
            company_domain="acme.example",
            company_name="Acme Bank",
            lusha_key="test-key",
            title_priority=[["Chief Data Officer"]],
            contact_client=contact_client,
            enrich_company_from_lusha_fn=lambda **kwargs: {},
            log_api_call_fn=lambda *args, **kwargs: None,
            pricing={"lusha": 1.0},
        )

        self.assertIsNotNone(result.contact)
        self.assertEqual(result.request_id, "req-1")
        self.assertEqual(result.raw_contacts_count, 1)
        self.assertEqual(result.contacts_after_filter_count, 1)
        self.assertIn("Chief Data Officer", result.matched_titles)
        self.assertEqual(contact_client.search.call_count, 1)
        self.assertEqual(contact_client.enrich.call_count, 1)
        self.assertFalse(result.fallback_used)

    def test_select_best_contact_filters_before_enrich_and_bounds_enrich_count(self):
        contact_client = mock.Mock()
        contact_client.search.return_value = SimpleNamespace(
            request_id="req-1",
            contacts=[
                {
                    "contactId": "c-0",
                    "name": "No Match",
                    "jobTitle": "Sales Director",
                    "hasWorkEmail": True,
                    "hasEmails": True,
                },
                {
                    "contactId": "c-1",
                    "name": "First Match",
                    "jobTitle": "Chief Data Officer",
                    "hasWorkEmail": True,
                    "hasEmails": True,
                },
                {
                    "contactId": "c-2",
                    "name": "Second Match",
                    "jobTitle": "Chief Data Officer",
                    "hasWorkEmail": True,
                    "hasEmails": True,
                },
                {
                    "contactId": "c-3",
                    "name": "Third Match",
                    "jobTitle": "Chief Data Officer",
                    "hasWorkEmail": True,
                    "hasEmails": True,
                },
            ],
            error_category="",
        )
        contact_client.enrich.side_effect = [
            ContactEnrichResponse(
                contacts={
                    "c-1": {
                        "data": {
                            "fullName": "First Match",
                            "jobTitle": "Chief Data Officer",
                            "emailAddresses": [],
                        }
                    }
                }
            ),
            ContactEnrichResponse(
                contacts={
                    "c-2": {
                        "data": {
                            "fullName": "Second Match",
                            "jobTitle": "Chief Data Officer",
                            "emailAddresses": [{"email": "second@example.com"}],
                        }
                    }
                }
            ),
        ]

        result = select_best_contact(
            company_id=1,
            company_domain="acme.example",
            company_name="Acme Bank",
            lusha_key="test-key",
            title_priority=[["Chief Data Officer"]],
            contact_client=contact_client,
            enrich_company_from_lusha_fn=lambda **kwargs: {},
            log_api_call_fn=lambda *args, **kwargs: None,
            pricing={"lusha": 1.0},
        )

        self.assertIsNotNone(result.contact)
        self.assertEqual(result.raw_contacts_count, 4)
        self.assertEqual(result.contacts_after_filter_count, 3)
        self.assertEqual(result.selected_for_enrich_count, 2)
        self.assertEqual(result.enrich_attempted_count, 2)
        self.assertEqual(result.enrich_success_count, 2)
        self.assertTrue(result.fallback_used)
        self.assertEqual(contact_client.search.call_count, 1)
        self.assertEqual(contact_client.enrich.call_count, 2)
        self.assertEqual(contact_client.enrich.call_args_list[0].args[1], ["c-1"])
        self.assertEqual(contact_client.enrich.call_args_list[1].args[1], ["c-2"])

    def test_select_best_contact_stops_after_unpromising_no_email_candidates(self):
        contact_client = mock.Mock()
        contact_client.search.return_value = SimpleNamespace(
            request_id="req-2",
            contacts=[
                {
                    "contactId": "c-1",
                    "name": "First Match",
                    "jobTitle": "Chief Data Officer",
                    "hasWorkEmail": False,
                    "hasEmails": False,
                },
                {
                    "contactId": "c-2",
                    "name": "Second Match",
                    "jobTitle": "Chief Data Officer",
                    "hasWorkEmail": False,
                    "hasEmails": False,
                },
            ],
            error_category="",
        )
        contact_client.enrich.return_value = ContactEnrichResponse(
            contacts={
                "c-1": {
                    "data": {
                        "fullName": "First Match",
                        "jobTitle": "Chief Data Officer",
                        "emailAddresses": [],
                    }
                }
            }
        )

        result = select_best_contact(
            company_id=1,
            company_domain="acme.example",
            company_name="Acme Bank",
            lusha_key="test-key",
            title_priority=[["Chief Data Officer"]],
            contact_client=contact_client,
            enrich_company_from_lusha_fn=lambda **kwargs: {},
            log_api_call_fn=lambda *args, **kwargs: None,
            pricing={"lusha": 1.0},
        )

        self.assertIsNone(result.contact)
        self.assertEqual(result.matched_no_email_count, 1)
        self.assertEqual(result.usable_contacts_found, 0)
        self.assertEqual(result.stop_reason, "stopped_after_no_email_candidates")
        self.assertEqual(contact_client.enrich.call_count, 1)
        self.assertIn("Chief Data Officer=2", result.top_contact_titles_seen[0])

    def test_select_best_contact_exposes_no_contact_reason(self):
        contact_client = mock.Mock()
        contact_client.search.return_value = SimpleNamespace(
            request_id="req-1",
            contacts=[],
            error_category="",
        )

        result = select_best_contact(
            company_id=1,
            company_domain="acme.example",
            company_name="Acme Bank",
            lusha_key="test-key",
            title_priority=[["Chief Data Officer"]],
            contact_client=contact_client,
            enrich_company_from_lusha_fn=lambda **kwargs: {},
            log_api_call_fn=lambda *args, **kwargs: None,
            pricing={"lusha": 1.0},
        )

        self.assertIsNone(result.contact)
        self.assertEqual(result.raw_contacts_count, 0)
        self.assertIn("no_contact_found", result.skip_reasons)
        self.assertEqual(contact_client.enrich.call_count, 0)

    def test_select_best_contact_exposes_compact_failure_summary(self):
        contact_client = mock.Mock()
        contact_client.search.return_value = SimpleNamespace(
            request_id="req-1",
            contacts=[
                {
                    "contactId": "c-1",
                    "name": "Sales Example",
                    "jobTitle": "Sales Director",
                    "hasWorkEmail": True,
                    "hasEmails": True,
                },
                {
                    "contactId": "c-2",
                    "name": "Ops Example",
                    "jobTitle": "Finance Manager",
                    "hasWorkEmail": True,
                    "hasEmails": True,
                },
            ],
            error_category="",
        )

        result = select_best_contact(
            company_id=1,
            company_domain="acme.example",
            company_name="Acme Bank",
            lusha_key="test-key",
            title_priority=[["Chief Data Officer"]],
            contact_client=contact_client,
            enrich_company_from_lusha_fn=lambda **kwargs: {},
            log_api_call_fn=lambda *args, **kwargs: None,
            pricing={"lusha": 1.0},
        )

        self.assertIsNone(result.contact)
        self.assertEqual(result.contacts_after_filter_count, 0)
        self.assertEqual(result.top_contact_titles_seen[0], "Sales Director=1")
        self.assertEqual(result.top_contact_filter_reasons[0], "persona_score=0.0 tier=none=2")
        self.assertEqual(result.stop_reason, "no_matching_persona_title")

    def test_select_best_contact_uses_canonical_root_domain(self):
        contact_client = mock.Mock()
        contact_client.search.return_value = SimpleNamespace(
            request_id="req-1",
            contacts=[],
            error_category="",
        )

        result = select_best_contact(
            company_id=1,
            company_domain="careers.company.com",
            company_name="Company",
            lusha_key="test-key",
            title_priority=[["Chief Data Officer"]],
            contact_client=contact_client,
            enrich_company_from_lusha_fn=lambda **kwargs: {},
            log_api_call_fn=lambda *args, **kwargs: None,
            pricing={"lusha": 1.0},
        )

        self.assertIsNone(result.contact)
        self.assertEqual(contact_client.search.call_args[0][0], "company.com")
        self.assertEqual(result.lookup_domain, "company.com")
        self.assertTrue(result.suspicious_domain)

    def test_select_best_contact_stops_on_hourly_rate_limit(self):
        contact_client = mock.Mock()
        contact_client.search.return_value = SimpleNamespace(
            request_id="",
            contacts=[],
            error_category="hourly_rate_limit_exceeded",
            response_text="Hourly API rate limit exceeded",
        )

        result = select_best_contact(
            company_id=1,
            company_domain="careers.company.com",
            company_name="Company",
            lusha_key="test-key",
            title_priority=[["Chief Data Officer"], ["Head of Analytics"]],
            contact_client=contact_client,
            enrich_company_from_lusha_fn=lambda **kwargs: {},
            log_api_call_fn=lambda *args, **kwargs: None,
            pricing={"lusha": 1.0},
        )

        self.assertIsNone(result.contact)
        self.assertEqual(result.stop_reason, "lusha_hourly_rate_limit_exceeded")
        self.assertEqual(result.resource_block_reason, "hourly_rate_limit_exceeded")
        self.assertEqual(contact_client.search.call_count, 1)
        contact_client.enrich.assert_not_called()
        self.assertFalse(result.fallback_used)

    def test_select_best_contact_stops_search_on_daily_contact_cap_block(self):
        contact_client = mock.Mock()
        contact_client.search.return_value = SimpleNamespace(
            request_id="",
            contacts=[],
            error_category="lusha_daily_contact_cap_exceeded",
            response_text="Daily contact cap exceeded",
        )

        result = select_best_contact(
            company_id=1,
            company_domain="careers.company.com",
            company_name="Company",
            lusha_key="test-key",
            title_priority=[["Chief Data Officer"], ["Head of Analytics"]],
            contact_client=contact_client,
            enrich_company_from_lusha_fn=lambda **kwargs: {},
            log_api_call_fn=lambda *args, **kwargs: None,
            pricing={"lusha": 1.0},
        )

        self.assertIsNone(result.contact)
        self.assertEqual(result.stop_reason, "lusha_enrich_unavailable")
        self.assertEqual(result.resource_block_reason, "lusha_daily_contact_cap_exceeded")
        self.assertEqual(contact_client.search.call_count, 1)
        contact_client.enrich.assert_not_called()
        self.assertFalse(result.fallback_used)

    def test_select_best_contact_marks_enrich_unavailable_as_stop_reason(self):
        contact_client = mock.Mock()
        contact_client.search.return_value = SimpleNamespace(
            request_id="req-1",
            contacts=[
                {
                    "contactId": "c-1",
                    "name": "Alice Example",
                    "jobTitle": "Chief Data Officer",
                    "hasWorkEmail": True,
                    "hasEmails": True,
                }
            ],
            error_category="",
        )
        contact_client.enrich.return_value = ContactEnrichResponse(
            error_category="lusha_daily_credit_cap_exceeded",
            response_text="Daily credit cap exceeded",
        )

        result = select_best_contact(
            company_id=1,
            company_domain="acme.example",
            company_name="Acme Bank",
            lusha_key="test-key",
            title_priority=[["Chief Data Officer"]],
            contact_client=contact_client,
            enrich_company_from_lusha_fn=lambda **kwargs: {},
            log_api_call_fn=lambda *args, **kwargs: None,
            pricing={"lusha": 1.0},
        )

        self.assertIsNone(result.contact)
        self.assertEqual(result.stop_reason, "lusha_enrich_unavailable")
        self.assertEqual(result.resource_block_reason, "lusha_daily_credit_cap_exceeded")
        self.assertEqual(result.selected_for_enrich_count, 1)
        self.assertEqual(result.enrich_attempted_count, 1)
        self.assertFalse(result.fallback_used)

    def test_select_best_contact_skips_enrich_when_enrich_capacity_blocked(self):
        contact_client = mock.Mock()
        contact_client.search.return_value = SimpleNamespace(
            request_id="req-1",
            contacts=[
                {
                    "contactId": "c-1",
                    "name": "Alice Example",
                    "jobTitle": "Chief Data Officer",
                    "hasWorkEmail": True,
                    "hasEmails": True,
                },
                {
                    "contactId": "c-2",
                    "name": "Bob Example",
                    "jobTitle": "Chief Data Officer",
                    "hasWorkEmail": True,
                    "hasEmails": True,
                },
            ],
            error_category="",
        )

        with mock.patch(
            "app.domain.leads.contact_selection.check_stage_resource_capacity",
            return_value=SimpleNamespace(allowed=False, reason="lusha_daily_contact_cap_exceeded"),
        ):
            result = select_best_contact(
                company_id=1,
                company_domain="acme.example",
                company_name="Acme Bank",
                lusha_key="test-key",
                title_priority=[["Chief Data Officer"]],
                contact_client=contact_client,
                enrich_company_from_lusha_fn=lambda **kwargs: {},
                log_api_call_fn=lambda *args, **kwargs: None,
                pricing={"lusha": 1.0},
            )

        self.assertIsNone(result.contact)
        self.assertEqual(result.stop_reason, "lusha_enrich_unavailable")
        self.assertEqual(result.resource_block_reason, "lusha_daily_contact_cap_exceeded")
        self.assertEqual(result.selected_for_enrich_count, 2)
        self.assertEqual(result.enrich_attempted_count, 0)
        self.assertEqual(contact_client.search.call_count, 1)
        contact_client.enrich.assert_not_called()

    def test_select_best_contact_uses_bounded_tier_two_persona_pass(self):
        contact_client = mock.Mock()
        contact_client.search.return_value = SimpleNamespace(
            request_id="req-1",
            contacts=[
                {
                    "contactId": "c-1",
                    "name": "Bob Example",
                    "jobTitle": "Data Manager",
                    "hasWorkEmail": True,
                    "hasEmails": True,
                }
            ],
            error_category="",
        )
        contact_client.enrich.return_value = ContactEnrichResponse(
            contacts={
                "c-1": {
                    "data": {
                        "fullName": "Bob Example",
                        "jobTitle": "Data Manager",
                        "emailAddresses": [{"email": "bob@example.com"}],
                    }
                }
            }
        )

        result = select_best_contact(
            company_id=1,
            company_domain="careers.company.com",
            company_name="Company",
            lusha_key="test-key",
            title_priority=[["Chief Data Officer"]],
            contact_client=contact_client,
            enrich_company_from_lusha_fn=lambda **kwargs: {},
            log_api_call_fn=lambda *args, **kwargs: None,
            pricing={"lusha": 1.0},
        )

        self.assertIsNotNone(result.contact)
        self.assertTrue(result.title_filter_primary_miss)
        self.assertTrue(result.fallback_persona_pass_used)
        self.assertIn("Data Manager", result.fallback_titles_matched)
        self.assertEqual(contact_client.search.call_count, 1)

    def test_select_best_contact_matches_adjacent_information_technology_title(self):
        contact_client = mock.Mock()
        contact_client.search.return_value = SimpleNamespace(
            request_id="req-1",
            contacts=[
                {
                    "contactId": "c-1",
                    "name": "Iris Example",
                    "jobTitle": "Head of Information Technology",
                    "hasWorkEmail": True,
                    "hasEmails": True,
                }
            ],
            error_category="",
        )
        contact_client.enrich.return_value = ContactEnrichResponse(
            contacts={
                "c-1": {
                    "data": {
                        "fullName": "Iris Example",
                        "jobTitle": "Head of Information Technology",
                        "emailAddresses": [{"email": "iris@example.com"}],
                    }
                }
            }
        )

        result = select_best_contact(
            company_id=1,
            company_domain="careers.company.com",
            company_name="Company",
            lusha_key="test-key",
            title_priority=[["Chief Data Officer"]],
            contact_client=contact_client,
            enrich_company_from_lusha_fn=lambda **kwargs: {},
            log_api_call_fn=lambda *args, **kwargs: None,
            pricing={"lusha": 1.0},
        )

        self.assertIsNotNone(result.contact)
        self.assertEqual(result.persona_match_type, "adjacent")
        self.assertIn("Head of Information Technology", result.fallback_titles_matched)
        self.assertIn("Head of Information Technology=1", result.top_adjacent_titles_seen[0])
        self.assertEqual(contact_client.search.call_count, 1)

    def test_select_best_contact_matches_adjacent_data_process_title(self):
        contact_client = mock.Mock()
        contact_client.search.return_value = SimpleNamespace(
            request_id="req-1",
            contacts=[
                {
                    "contactId": "c-1",
                    "name": "Mila Example",
                    "jobTitle": "Lead Data, Analytics and Process Excellence",
                    "hasWorkEmail": True,
                    "hasEmails": True,
                }
            ],
            error_category="",
        )
        contact_client.enrich.return_value = ContactEnrichResponse(
            contacts={
                "c-1": {
                    "data": {
                        "fullName": "Mila Example",
                        "jobTitle": "Lead Data, Analytics and Process Excellence",
                        "emailAddresses": [{"email": "mila@example.com"}],
                    }
                }
            }
        )

        result = select_best_contact(
            company_id=1,
            company_domain="careers.company.com",
            company_name="Company",
            lusha_key="test-key",
            title_priority=[["Chief Data Officer"]],
            contact_client=contact_client,
            enrich_company_from_lusha_fn=lambda **kwargs: {},
            log_api_call_fn=lambda *args, **kwargs: None,
            pricing={"lusha": 1.0},
        )

        self.assertIsNotNone(result.contact)
        self.assertEqual(result.persona_match_type, "adjacent")
        self.assertIn("Lead Data, Analytics and Process Excellence", result.fallback_titles_matched)
        self.assertIn("Lead Data, Analytics and Process Excellence=1", result.top_adjacent_titles_seen[0])
        self.assertEqual(contact_client.search.call_count, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
