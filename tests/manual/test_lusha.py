"""
Quick Lusha API test — raw response only, no DB, no pipeline.
Usage: python3 tests/manual/test_lusha.py
"""

import json
import os
import sys

import requests

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from config import LUSHA_API_KEY

HEADERS = {
    "api_key": LUSHA_API_KEY,
    "Content-Type": "application/json",
}

PAYLOAD = {
    "pages": {"page": 0, "size": 10},
    "filters": {
        "contacts": {
            "include": {
                "jobTitles": [
                    "Head of Analytics",
                    "Chief Data Officer",
                    "Head of Data",
                    "CTO",
                    "Chief Technology Officer",
                ],
            }
        },
        "companies": {
            "include": {
                "locations": [{"country": "Netherlands"}],
            }
        },
    },
}

def main():
    print("=== Lusha Prospecting API test ===")
    print("URL:     POST https://api.lusha.com/prospecting/contact/search")
    print(f"API key: {LUSHA_API_KEY[:8]}...{LUSHA_API_KEY[-4:]}")
    print("Query:   Head of Analytics | Netherlands | 250+ medewerkers")
    print()

    response = requests.post(
        "https://api.lusha.com/prospecting/contact/search",
        json=PAYLOAD,
        headers=HEADERS,
        timeout=20,
    )

    print(f"HTTP status: {response.status_code}")
    print()
    print("=== Raw response ===")
    try:
        print(json.dumps(response.json(), indent=2))
    except Exception:
        print(response.text)


if __name__ == "__main__":
    main()
