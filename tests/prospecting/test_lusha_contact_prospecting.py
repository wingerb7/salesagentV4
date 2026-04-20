import unittest
from unittest import mock

import requests

from app.integrations.lusha.contact_prospecting import LushaContactProspectingClient


class _FakeRequestsModule:
    HTTPError = requests.exceptions.HTTPError
    RequestException = requests.exceptions.RequestException

    def __init__(self, responses):
        self._responses = iter(responses)
        self.post = mock.Mock(side_effect=self._post)

    def _post(self, *args, **kwargs):
        return next(self._responses)


def _http_error_response(status_code: int, text: str):
    response = mock.Mock()
    response.status_code = status_code
    response.text = text
    response.json.side_effect = ValueError("no json body")
    exc = requests.exceptions.HTTPError(text)
    exc.response = response
    response.raise_for_status.side_effect = exc
    return response


def _ok_response(payload: dict):
    response = mock.Mock()
    response.raise_for_status.return_value = None
    response.json.return_value = payload
    return response


class TestLushaContactProspectingClient(unittest.TestCase):
    def test_classify_request_error_detects_hourly_rate_limit(self):
        client = LushaContactProspectingClient("test-key")
        error = requests.exceptions.HTTPError("Too Many Requests")
        error.response = _http_error_response(429, "Hourly API rate limit exceeded")

        self.assertEqual(client.classify_request_error(error), "hourly_rate_limit_exceeded")

    def test_search_retries_once_on_transient_5xx_then_succeeds(self):
        client = LushaContactProspectingClient("test-key")
        fake_requests = _FakeRequestsModule(
            [
                _http_error_response(500, "Internal Server Error"),
                _ok_response(
                    {
                        "requestId": "req-123",
                        "data": [
                            {
                                "contactId": "c-1",
                                "name": "Alice Example",
                                "jobTitle": "Head Analytics",
                                "hasWorkEmail": True,
                                "hasEmails": True,
                            }
                        ],
                        "billing": {"creditsCharged": 1},
                    }
                ),
            ]
        )

        with mock.patch(
            "app.integrations.lusha.contact_prospecting.check_stage_resource_capacity",
            return_value=mock.Mock(allowed=True, remaining_total=10, reason=""),
        ), mock.patch("app.integrations.lusha.contact_prospecting.time.sleep") as sleep_mock:
            result = client.search(
                "careerskruidvat.com",
                "Head Analytics",
                requests_module=fake_requests,
                log_api_call_fn=None,
                pricing={"lusha": 1.0},
            )

        self.assertEqual(fake_requests.post.call_count, 2)
        sleep_mock.assert_called_once_with(1.0)
        self.assertEqual(result.request_id, "req-123")
        self.assertEqual(result.contacts[0]["contactId"], "c-1")
        self.assertEqual(result.error_category, "")

    def test_search_accepts_multiple_job_titles_and_deduplicates_payload(self):
        client = LushaContactProspectingClient("test-key")
        fake_requests = _FakeRequestsModule(
            [
                _ok_response(
                    {
                        "requestId": "req-456",
                        "data": [],
                        "billing": {"creditsCharged": 1},
                    }
                )
            ]
        )

        with mock.patch(
            "app.integrations.lusha.contact_prospecting.check_stage_resource_capacity",
            return_value=mock.Mock(allowed=True, remaining_total=10, reason=""),
        ):
            result = client.search(
                "careerskruidvat.com",
                ["Chief Data Officer", "Head of Analytics", "Chief Data Officer"],
                requests_module=fake_requests,
                log_api_call_fn=None,
                pricing={"lusha": 1.0},
            )

        self.assertEqual(result.request_id, "req-456")
        payload = fake_requests.post.call_args.kwargs["json"]
        self.assertEqual(
            payload["filters"]["contacts"]["include"]["jobTitles"],
            ["Chief Data Officer", "Head of Analytics"],
        )

    def test_enrich_records_provider_charge_and_logs_request_details(self):
        client = LushaContactProspectingClient("test-key")
        fake_requests = _FakeRequestsModule(
            [
                _ok_response(
                    {
                        "contacts": [
                            {
                                "id": "c-1",
                                "data": {
                                    "fullName": "Alice Example",
                                    "jobTitle": "Chief Data Officer",
                                    "emailAddresses": [{"email": "alice@example.com"}],
                                },
                            }
                        ],
                        "creditsCharged": 6,
                    }
                )
            ]
        )

        with mock.patch(
            "app.integrations.lusha.contact_prospecting.check_stage_resource_capacity",
            return_value=mock.Mock(allowed=True, remaining_total=10, reason=""),
        ), mock.patch(
            "app.integrations.lusha.contact_prospecting.record_resource_usage",
            return_value=mock.Mock(units_used=6, remaining_total=94),
        ) as record_mock, mock.patch("builtins.print") as print_mock:
            result = client.enrich(
                "req-789",
                ["c-1"],
                company_name="Acme Bank",
                enrich_attempts=1,
                requests_module=fake_requests,
            )

        self.assertEqual(fake_requests.post.call_count, 1)
        payload = fake_requests.post.call_args.kwargs["json"]
        self.assertEqual(payload["contactIds"], ["c-1"])
        self.assertTrue(payload["revealEmails"])
        self.assertFalse(payload["revealPhones"])
        self.assertEqual(result.billed_calls, 6)
        self.assertIn("c-1", result.contacts)
        record_kwargs = record_mock.call_args.kwargs
        self.assertEqual(record_kwargs["units_used"], 6)
        self.assertEqual(record_kwargs["metadata"]["requested_contact_ids_count"], 1)
        self.assertEqual(record_kwargs["metadata"]["response_contacts_count"], 1)
        self.assertEqual(record_kwargs["metadata"]["provider_reported_credits_charged"], 6)
        self.assertEqual(record_kwargs["metadata"]["enrich_attempts"], 1)
        self.assertTrue(record_kwargs["metadata"]["reveal_emails"])
        self.assertFalse(record_kwargs["metadata"]["reveal_phones"])

        printed = "\n".join(" ".join(str(arg) for arg in call.args) for call in print_mock.call_args_list)
        self.assertIn("endpoint=https://api.lusha.com/prospecting/contact/enrich", printed)
        self.assertIn("company=Acme Bank", printed)
        self.assertIn("requested_contact_ids_count=1", printed)
        self.assertIn("reveal_emails=true", printed)
        self.assertIn("reveal_phones=false", printed)
        self.assertIn("response_contacts_count=1", printed)
        self.assertIn("tracker_units_recorded=6", printed)
        self.assertIn("enrich_attempts=1", printed)

    def test_search_returns_upstream_5xx_after_retry_is_exhausted(self):
        client = LushaContactProspectingClient("test-key")
        fake_requests = _FakeRequestsModule(
            [
                _http_error_response(500, "Internal Server Error"),
                _http_error_response(502, "Bad Gateway"),
            ]
        )

        with mock.patch(
            "app.integrations.lusha.contact_prospecting.check_stage_resource_capacity",
            return_value=mock.Mock(allowed=True, remaining_total=10, reason=""),
        ), mock.patch("app.integrations.lusha.contact_prospecting.time.sleep") as sleep_mock:
            result = client.search(
                "careerskruidvat.com",
                "Head Analytics",
                requests_module=fake_requests,
                log_api_call_fn=None,
                pricing={"lusha": 1.0},
            )

        self.assertEqual(fake_requests.post.call_count, 2)
        sleep_mock.assert_called_once_with(1.0)
        self.assertEqual(result.error_category, "upstream_5xx")
        self.assertEqual(result.status_code, 502)
        self.assertIn("Bad Gateway", result.response_text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
