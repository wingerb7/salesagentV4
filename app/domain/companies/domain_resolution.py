from __future__ import annotations

from dataclasses import dataclass
import re


_BAD_PREFIXES = (
    "careers",
    "career",
    "jobs",
    "job",
    "apply",
    "work",
    "join",
    "hiring",
)

_VENDOR_HINTS = (
    "workdayjobs",
    "myworkdayjobs",
    "greenhouse",
    "lever",
    "recruitee",
    "smartrecruiters",
    "ashby",
    "teamtailor",
)

_SECOND_LEVEL_SUFFIXES = {
    "co.uk",
    "org.uk",
    "gov.uk",
    "ac.uk",
    "co.nz",
    "co.au",
    "com.au",
    "net.au",
    "org.au",
    "com.br",
    "com.tr",
    "co.jp",
    "co.in",
    "co.za",
    "com.sg",
}


@dataclass(frozen=True, slots=True)
class DomainResolution:
    raw_domain: str
    cleaned_domain: str
    canonical_domain: str
    fallback_domain: str
    lookup_domain: str
    suspicious_domain: bool
    suspicious_vendor_domain: bool
    reason: str


def _clean_domain(value: str) -> str:
    text = re.sub(r"^https?://", "", (value or "").strip(), flags=re.IGNORECASE)
    text = text.strip().strip("/").split("/", 1)[0].lower()
    if text.startswith("www."):
        text = text[4:]
    return text


def _company_slug(company_name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "", (company_name or "").strip().lower())
    return slug


def _root_domain(host: str) -> str:
    labels = [label for label in host.split(".") if label]
    if len(labels) <= 2:
        return host

    suffix = ".".join(labels[-2:])
    if suffix in _SECOND_LEVEL_SUFFIXES and len(labels) >= 3:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def _strip_bad_prefix(stem: str, company_name: str) -> str:
    company_slug = _company_slug(company_name)
    if not company_slug:
        return stem

    for prefix in _BAD_PREFIXES:
        if not stem.startswith(prefix):
            continue
        remainder = stem[len(prefix) :].lstrip("-_.")
        if not remainder:
            continue
        if remainder == company_slug:
            return remainder
        if remainder in company_slug or company_slug in remainder:
            return remainder
    return stem


def resolve_company_domain(value: str, *, company_name: str = "") -> DomainResolution:
    cleaned = _clean_domain(value)
    if not cleaned:
        return DomainResolution(
            raw_domain="",
            cleaned_domain="",
            canonical_domain="",
            fallback_domain="",
            lookup_domain="",
            suspicious_domain=False,
            suspicious_vendor_domain=False,
            reason="missing_domain",
        )

    labels = [label for label in cleaned.split(".") if label]
    if len(labels) < 2:
        return DomainResolution(
            raw_domain=cleaned,
            cleaned_domain=cleaned,
            canonical_domain=cleaned,
            fallback_domain="",
            lookup_domain=cleaned,
            suspicious_domain=False,
            suspicious_vendor_domain=False,
            reason="invalid_domain",
        )

    root = _root_domain(cleaned)
    first_label = labels[0]
    stem = labels[0] if len(labels) == 2 else ".".join(labels[:-2])
    suspicious_vendor = any(hint in cleaned for hint in _VENDOR_HINTS)

    canonical = root
    fallback = ""
    reason = "domain_normalized"
    suspicious = False

    if len(labels) > 2:
        suspicious = True
        if first_label in _BAD_PREFIXES:
            reason = "bad_subdomain_domain"
        elif any(prefix in first_label for prefix in _BAD_PREFIXES):
            reason = "bad_subdomain_domain"
        elif suspicious_vendor:
            reason = "suspicious_vendor_domain"
        else:
            reason = "canonical_domain_fallback"
    elif any(stem.startswith(prefix) for prefix in _BAD_PREFIXES):
        stripped_stem = _strip_bad_prefix(stem, company_name)
        if stripped_stem != stem:
            canonical = f"{stripped_stem}.{labels[-1]}"
            fallback = canonical
            suspicious = True
            reason = "bad_subdomain_domain"

    if suspicious_vendor and reason != "bad_subdomain_domain":
        reason = "suspicious_vendor_domain"
        suspicious = True

    if canonical != cleaned and not fallback:
        fallback = canonical

    lookup_domain = canonical or fallback or cleaned
    return DomainResolution(
        raw_domain=cleaned,
        cleaned_domain=cleaned,
        canonical_domain=canonical or cleaned,
        fallback_domain=fallback,
        lookup_domain=lookup_domain,
        suspicious_domain=suspicious,
        suspicious_vendor_domain=suspicious_vendor,
        reason=reason,
    )
