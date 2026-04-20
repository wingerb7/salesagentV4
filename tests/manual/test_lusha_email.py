#!/usr/bin/env python3
"""
test_lusha_email.py — Test welke Lusha endpoints emailadressen teruggeven.

Testpersoon: Jose Meroño @ adeccogroup.com

Methode 1: POST /person  (naam + domein)
Methode 2: POST /prospecting/contact/search → contactId ophalen
           POST /prospecting/contact/enrich → emailadres via requestId + contactId
              (email-only: revealEmails=true, revealPhones=false)
Methode 3: GET  /api/v2/person (oudere REST endpoint)

Gebruik: python3 tests/manual/test_lusha_email.py
"""

import os
import json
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

TEST_FIRST  = "Jose"
TEST_LAST   = "Meroño"
TEST_DOMAIN = "adeccogroup.com"


def section(title):
    print(f"\n{'='*60}")
    print(f"  {title}")
    print('='*60)


def dump(label, response):
    print(f"\n--- {label} ---")
    print(f"Status:  {response.status_code}")
    print(f"Headers: {dict(response.headers)}")
    try:
        print(f"Body:\n{json.dumps(response.json(), indent=2)}")
    except Exception:
        print(f"Body (raw): {response.text[:2000]}")


def main():
    section("Methode 1 — POST https://api.lusha.com/person")

    payload_1 = {
        "firstName": TEST_FIRST,
        "lastName": TEST_LAST,
        "company": TEST_DOMAIN,
    }
    print(f"Payload: {json.dumps(payload_1, indent=2)}")

    r1 = None
    r2a = None
    r2b = None
    r3 = None

    try:
        r1 = requests.post("https://api.lusha.com/person", json=payload_1, headers=HEADERS, timeout=15)
        dump("Response", r1)
    except Exception as exc:
        print(f"❌ Fout: {exc}")

    section("Methode 2a — POST https://api.lusha.com/prospecting/contact/search")

    payload_2a = {
        "pages": {"page": 0, "size": 10},
        "filters": {
            "contacts": {"include": {"jobTitles": ["Chief Data Officer"]}},
            "companies": {"include": {"domains": [TEST_DOMAIN]}},
        },
    }
    print(f"Payload: {json.dumps(payload_2a, indent=2)}")

    request_id = None
    contact_ids = []

    try:
        r2a = requests.post(
            "https://api.lusha.com/prospecting/contact/search",
            json=payload_2a,
            headers=HEADERS,
            timeout=15,
        )
        dump("Response", r2a)

        if r2a.status_code in (200, 201):
            data = r2a.json()
            request_id = data.get("requestId")
            contacts = data.get("data") or []
            contact_ids = [
                c.get("contactId") or c.get("id")
                for c in contacts
                if c.get("contactId") or c.get("id")
            ]
            print(f"\nrequestId:   {request_id}")
            print(f"contactIds:  {contact_ids}")
    except Exception as exc:
        print(f"❌ Fout: {exc}")

    section("Methode 2b — POST https://api.lusha.com/prospecting/contact/enrich")

    if request_id and contact_ids:
        payload_2b = {
            "requestId": request_id,
            "contactIds": contact_ids[:3],
            "revealEmails": True,
            "revealPhones": False,
        }
        print(f"Payload: {json.dumps(payload_2b, indent=2)}")

        try:
            r2b = requests.post(
                "https://api.lusha.com/prospecting/contact/enrich",
                json=payload_2b,
                headers=HEADERS,
                timeout=20,
            )
            dump("Response", r2b)
        except Exception as exc:
            print(f"❌ Fout: {exc}")
    else:
        print("⏭️  Overgeslagen — geen requestId of contactIds uit stap 2a")

    section("Methode 3 — GET https://api.lusha.co/api/v2/person")

    params_3 = {
        "firstName": TEST_FIRST,
        "lastName": TEST_LAST,
        "company": TEST_DOMAIN,
    }
    print(f"Params: {params_3}")

    try:
        r3 = requests.get(
            "https://api.lusha.co/api/v2/person",
            params=params_3,
            headers=HEADERS,
            timeout=15,
        )
        dump("Response", r3)
    except Exception as exc:
        print(f"❌ Fout: {exc}")

    section("Samenvatting")

    results = []
    for label, resp in [
        ("POST /person", r1),
        ("POST /prospecting/search", r2a),
        ("POST /prospecting/enrich", r2b),
        ("GET  /api/v2/person", r3),
    ]:
        if resp is None:
            results.append(f"  {label}: ⏭️  niet uitgevoerd")
            continue
        try:
            body = resp.json()
            has_email = "email" in json.dumps(body).lower()
            results.append(
                f"  {label}: HTTP {resp.status_code} | email in response: {'✅ ja' if has_email else '❌ nee'}"
            )
        except Exception:
            results.append(f"  {label}: HTTP {resp.status_code} | (geen JSON)")

    for line in results:
        print(line)


if __name__ == "__main__":
    main()
