import unittest
from unittest import mock

import requests

from app.pipeline_v2.prospecting.client import LushaCompanyClient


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
    exc = requests.exceptions.HTTPError(text)
    exc.response = response
    response.raise_for_status.side_effect = exc
    return response


def _ok_response(payload: dict):
    response = mock.Mock()
    response.raise_for_status.return_value = None
    response.json.return_value = payload
    return response


class TestLushaCompanyClientRetry(unittest.TestCase):
    def test_search_companies_retries_once_on_transient_5xx_then_succeeds(self):
        client = LushaCompanyClient("test-key")
        fake_requests = _FakeRequestsModule(
            [
                _http_error_response(502, "Bad Gateway"),
                _ok_response(
                    {
                        "requestId": "company-req-1",
                        "companies": [{"companyId": "c-1", "name": "Acme"}],
                        "billing": {"creditsCharged": 1},
                    }
                ),
            ]
        )

        with mock.patch("app.pipeline_v2.prospecting.client.time.sleep") as sleep_mock:
            result = client.search_companies(
                {"pages": {"page": 0, "size": 10}},
                requests_module=fake_requests,
            )

        self.assertEqual(fake_requests.post.call_count, 2)
        sleep_mock.assert_called_once_with(1.0)
        self.assertEqual(result.request_id, "company-req-1")
        self.assertEqual(result.companies[0]["companyId"], "c-1")
        self.assertEqual(result.error_category, "")

    def test_enrich_companies_retries_once_on_transient_5xx_then_succeeds(self):
        client = LushaCompanyClient("test-key")
        fake_requests = _FakeRequestsModule(
            [
                _http_error_response(500, "Internal Server Error"),
                _ok_response(
                    {
                        "companies": [{"companyId": "c-1", "name": "Acme"}],
                        "billing": {"creditsCharged": 1},
                    }
                ),
            ]
        )

        with mock.patch("app.pipeline_v2.prospecting.client.time.sleep") as sleep_mock:
            result = client.enrich_companies(
                "req-123",
                ["c-1"],
                requests_module=fake_requests,
            )

        self.assertEqual(fake_requests.post.call_count, 2)
        sleep_mock.assert_called_once_with(1.0)
        self.assertEqual(result.enriched["c-1"]["companyId"], "c-1")
        self.assertEqual(result.error_category, "")


if __name__ == "__main__":
    unittest.main(verbosity=2)

