from __future__ import annotations

from dataclasses import dataclass, field
from collections import Counter
from typing import Callable, Dict, Iterable, Optional

from app.integrations.lusha.contact_prospecting import LushaContactProspectingClient
from app.domain.companies.domain_resolution import resolve_company_domain
from monitoring.cost_tracker import (
    LUSHA_CONTACT_ENRICH_CREDIT_COST,
    check_stage_resource_capacity,
)

_MAX_CONTACTS_TO_ENRICH = 2
_SENIORITY_MARKERS = (
    "chief",
    "head of",
    "director",
    "lead",
    "vp",
    "vice president",
)
_TIER_1_PATTERNS = (
    "chief data officer",
    "head of data",
    "director of data",
    "director data",
    "vp data",
    "vice president data",
    "head of analytics",
    "director of analytics",
    "director analytics",
)
_TIER_2_PATTERNS = (
    "data manager",
    "analytics manager",
    "bi manager",
    "data platform lead",
)
_TIER_3_PATTERNS = (
    "it manager",
    "information manager",
    "digital manager",
    "operations manager",
)
_ADJACENT_TITLE_GROUPS = (
    ("Head of Information Technology", "information technology"),
    ("Lead Data, Analytics and Process Excellence", "data analytics", "analytics and process excellence", "process excellence"),
    ("Head of Supply Chain Management and Field Operations", "supply chain", "field operations", "operations excellence"),
)


@dataclass(frozen=True, slots=True)
class ContactSelectionResult:
    contact: Optional[Dict] = None
    api_error_categories: tuple[str, ...] = field(default_factory=tuple)
    request_id: str = ""
    raw_contacts_count: int = 0
    contacts_after_filter_count: int = 0
    matched_titles: tuple[str, ...] = field(default_factory=tuple)
    skip_reasons: tuple[str, ...] = field(default_factory=tuple)
    raw_domain: str = ""
    canonical_domain: str = ""
    lookup_domain: str = ""
    domain_resolution_reason: str = ""
    suspicious_domain: bool = False
    title_filter_primary_miss: bool = False
    fallback_persona_pass_used: bool = False
    fallback_titles_matched: tuple[str, ...] = field(default_factory=tuple)
    primary_titles_matched: tuple[str, ...] = field(default_factory=tuple)
    selected_for_enrich_count: int = 0
    enrich_attempted_count: int = 0
    enrich_success_count: int = 0
    candidates_considered: int = 0
    usable_contacts_found: int = 0
    matched_no_email_count: int = 0
    top_contact_titles_seen: tuple[str, ...] = field(default_factory=tuple)
    top_adjacent_titles_seen: tuple[str, ...] = field(default_factory=tuple)
    top_contact_filter_reasons: tuple[str, ...] = field(default_factory=tuple)
    persona_match_type: str = ""
    fallback_used: bool = False
    stop_reason: str = ""
    resource_block_reason: str = ""


def _group_matches(job_title: str, title_groups: Iterable[Iterable[str]]) -> bool:
    lowered = job_title.lower()
    for group in title_groups:
        for title_variant in group:
            if str(title_variant).strip().lower() in lowered:
                return True
    return False


def _match_adjacent_title(job_title: str) -> str:
    lowered = job_title.lower()
    if not any(marker in lowered for marker in _SENIORITY_MARKERS):
        return ""
    for group in _ADJACENT_TITLE_GROUPS:
        for title_variant in group:
            variant = str(title_variant).strip().lower()
            if variant and variant in lowered:
                return next((candidate for candidate in group if str(candidate).strip()), title_variant)
    return ""


def _fallback_title_priority(title_priority: Iterable[Iterable[str]]) -> tuple[tuple[str, ...], ...]:
    fallback_map = {
        "chief data officer": ("Head of Data", "Director of Data", "Data Lead", "Analytics Lead", "BI Manager"),
        "cdo": ("Head of Data", "Director of Data", "Data Lead", "Analytics Lead", "BI Manager"),
        "head of analytics": ("Analytics Manager", "Director Analytics", "Insights Lead", "Head of BI", "BI Manager"),
        "head of data": ("Director of Data", "Data Lead", "Analytics Manager", "BI Manager"),
        "head analytics": ("Analytics Manager", "Director Analytics", "Insights Lead", "Head of BI", "BI Manager"),
        "chief technology officer": ("VP Engineering", "IT Director", "Head of Technology", "Director of Engineering"),
        "cto": ("VP Engineering", "IT Director", "Head of Technology", "Director of Engineering"),
        "chief operating officer": ("Operations Director", "Head of Business Operations", "Director Operations"),
        "coo": ("Operations Director", "Head of Business Operations", "Director Operations"),
        "vp strategy": ("Operations Director", "Business Operations Lead"),
        "vp operations": ("Operations Director", "Business Operations Lead"),
        "head of operations": ("Operations Manager", "Business Operations Lead", "Director Operations"),
        "director of operations": ("Operations Manager", "Business Operations Lead", "Head of Operations"),
    }

    fallback_groups: list[tuple[str, ...]] = []
    seen: set[str] = set()
    for group in title_priority:
        group_terms: list[str] = []
        for title_variant in group:
            key = str(title_variant).strip().lower()
            for fallback_title in fallback_map.get(key, ()):
                clean = fallback_title.strip()
                if clean and clean.lower() not in seen:
                    seen.add(clean.lower())
                    group_terms.append(clean)
        if group_terms:
            fallback_groups.append(tuple(group_terms))
    return tuple(fallback_groups)


def select_best_contact(
    *,
    company_id: int,
    company_domain: str,
    company_name: str,
    lusha_key: str,
    title_priority: Iterable[Iterable[str]],
    contact_client: LushaContactProspectingClient,
    enrich_company_from_lusha_fn: Callable[..., dict],
    log_api_call_fn: Callable[..., object],
    pricing: dict[str, float],
) -> ContactSelectionResult:
    """Search, rank, enrich, and shape the best Lusha contact for a company."""
    if not lusha_key:
        print("Lusha API key not configured")
        return ContactSelectionResult()

    domain_resolution = resolve_company_domain(company_domain, company_name=company_name)
    search_domain = domain_resolution.lookup_domain or company_domain
    if search_domain and search_domain != domain_resolution.cleaned_domain:
        print(
            f"[contact-discovery-v2:debug] domain_resolution raw={domain_resolution.cleaned_domain} "
            f"canonical={search_domain} reason={domain_resolution.reason}"
        )

    api_error_categories: list[str] = []
    skip_reasons: list[str] = []
    primary_matched_titles: list[str] = []
    fallback_matched_titles: list[str] = []
    adjacent_matched_titles: list[str] = []
    raw_contacts_count = 0
    contacts_after_filter_count = 0
    request_id = ""
    fallback_title_priority = _fallback_title_priority(title_priority)
    primary_pass_miss = False
    selected_for_enrich_count = 0
    enrich_attempted_count = 0
    enrich_success_count = 0
    fallback_used = False
    stop_reason = ""
    resource_block_reason = ""
    candidate_pool: list[dict] = []
    primary_candidate_pool: list[dict] = []
    fallback_candidate_pool: list[dict] = []
    candidate_order = 0
    top_contact_titles_seen: Counter[str] = Counter()
    top_adjacent_titles_seen: Counter[str] = Counter()
    contact_filter_reasons: Counter[str] = Counter()
    candidates_considered = 0
    matched_no_email_count = 0
    usable_contacts_found = 0

    hard_stop_error_categories = {
        "lusha_daily_contact_cap_exceeded",
        "lusha_daily_credit_cap_exceeded",
        "lusha_total_credits_exhausted",
        "hourly_rate_limit_exceeded",
        "rate_limit_exceeded",
    }

    def _dedupe(values: list[str]) -> tuple[str, ...]:
        seen: set[str] = set()
        ordered: list[str] = []
        for value in values:
            clean = str(value).strip()
            if not clean or clean in seen:
                continue
            seen.add(clean)
            ordered.append(clean)
        return tuple(ordered)

    def _stop_reason_for_error(error_category: str) -> str:
        if error_category in {
            "lusha_daily_contact_cap_exceeded",
            "lusha_daily_credit_cap_exceeded",
            "lusha_total_credits_exhausted",
        }:
            return "lusha_enrich_unavailable"
        if error_category == "hourly_rate_limit_exceeded":
            return "lusha_hourly_rate_limit_exceeded"
        if error_category == "rate_limit_exceeded":
            return "lusha_rate_limit_exceeded"
        return ""

    def _flatten_title_groups(title_groups: Iterable[Iterable[str]]) -> tuple[str, ...]:
        titles: list[str] = []
        for group in title_groups:
            for title_variant in group:
                clean = str(title_variant).strip()
                if clean:
                    titles.append(clean)
        return _dedupe(titles)

    def _contact_title_rank(job_title: str, title_groups: Iterable[Iterable[str]]) -> int:
        lowered = job_title.lower()
        for group_index, group in enumerate(title_groups):
            for title_variant in group:
                if str(title_variant).strip().lower() in lowered:
                    return group_index
        return 999

    def _resolve_contact_identity(candidate: dict, enriched_contact: dict) -> tuple[str, str, str]:
        job_title = (
            candidate.get("jobTitle")
            or candidate.get("job_title")
            or (enriched_contact.get("data") or {}).get("jobTitle")
            or ""
        ).strip()
        email_value = LushaContactProspectingClient.extract_email(enriched_contact)
        full_name = (
            candidate.get("name")
            or (enriched_contact.get("data") or {}).get("fullName")
            or ""
        ).strip()
        return job_title, email_value, full_name

    def _candidate_is_usable(candidate: dict, enriched_contact: dict, expected_title: str) -> tuple[bool, bool, bool]:
        job_title, email_value, _ = _resolve_contact_identity(candidate, enriched_contact)
        title_matches = bool(expected_title) and expected_title.strip().lower() in job_title.lower()
        email_present = bool(email_value)
        return email_present and title_matches, email_present, title_matches

    def _contact_has_pre_enrich_email(candidate: dict) -> bool:
        return bool(candidate.get("hasWorkEmail") is True or candidate.get("hasEmails") is True)

    def _compact_counter(counter: Counter[str], limit: int = 3) -> tuple[str, ...]:
        return tuple(f"{label}={count}" for label, count in counter.most_common(limit))

    def _top_titles(counter: Counter[str], limit: int = 3) -> tuple[str, ...]:
        return tuple(f"{title}={count}" for title, count in counter.most_common(limit))

    def _persona_match_profile(job_title: str) -> tuple[float, str, str, str]:
        lowered = job_title.lower()
        if _group_matches(job_title, search_title_groups):
            return 1.0, "tier_1", "strong", job_title
        for pattern in _TIER_1_PATTERNS:
            if pattern in lowered:
                return 1.0, "tier_1", "strong", pattern
        for pattern in _TIER_2_PATTERNS:
            if pattern in lowered:
                return 0.7, "tier_2", "adjacent", pattern
        if "engineering manager" in lowered and any(marker in lowered for marker in ("data", "analytics", "bi", "platform")):
            return 0.7, "tier_2", "adjacent", "engineering manager"
        adjacent_match = _match_adjacent_title(job_title)
        if adjacent_match:
            return 0.4, "tier_3", "adjacent", adjacent_match
        for pattern in _TIER_3_PATTERNS:
            if pattern in lowered:
                return 0.4, "tier_3", "adjacent", pattern
        return 0.0, "none", "", ""

    search_title_groups = tuple(tuple(group) for group in title_priority)
    adjacent_title_groups = tuple(tuple(group) for group in _ADJACENT_TITLE_GROUPS)
    broad_title_groups = search_title_groups + fallback_title_priority + adjacent_title_groups
    search_titles = _flatten_title_groups(broad_title_groups or search_title_groups)
    search_result = contact_client.search(
        search_domain,
        search_titles,
        log_api_call_fn=log_api_call_fn,
        pricing=pricing,
    )
    if search_result.request_id:
        request_id = search_result.request_id
    raw_contacts_count = len(search_result.contacts or [])
    candidates_considered = raw_contacts_count
    if search_result.error_category:
        api_error_categories.append(search_result.error_category)
        skip_reasons.append(search_result.error_category)
        print(
            f"Lusha API error for {company_domain} ({' | '.join(search_titles[:4])}): "
            f"{search_result.response_text}"
        )
        if search_result.error_category in hard_stop_error_categories:
            nonlocal_stop_reason = _stop_reason_for_error(search_result.error_category)
            print(
                f"[contact-discovery] aborting company={company_name} "
                f"reason={search_result.error_category} stage=contact_discovery "
                f"operation=contact_search"
            )
            return ContactSelectionResult(
                api_error_categories=tuple(api_error_categories),
                request_id=request_id,
                raw_contacts_count=raw_contacts_count,
                contacts_after_filter_count=contacts_after_filter_count,
                matched_titles=_dedupe(primary_matched_titles + fallback_matched_titles),
                skip_reasons=_dedupe(skip_reasons + ([nonlocal_stop_reason] if nonlocal_stop_reason else [])),
                raw_domain=domain_resolution.cleaned_domain,
                canonical_domain=domain_resolution.canonical_domain,
                lookup_domain=search_domain,
                domain_resolution_reason=domain_resolution.reason,
                suspicious_domain=domain_resolution.suspicious_domain,
                title_filter_primary_miss=bool(primary_pass_miss),
                fallback_persona_pass_used=bool(fallback_candidate_pool and not primary_candidate_pool),
                fallback_titles_matched=_dedupe(fallback_matched_titles),
                primary_titles_matched=_dedupe(primary_matched_titles),
                selected_for_enrich_count=selected_for_enrich_count,
                enrich_attempted_count=enrich_attempted_count,
                enrich_success_count=enrich_success_count,
                top_adjacent_titles_seen=tuple(),
                persona_match_type="",
                fallback_used=fallback_used,
                stop_reason=nonlocal_stop_reason,
                resource_block_reason=search_result.error_category,
            )
    elif search_result.contacts and request_id:
        ranked = sorted(
            search_result.contacts,
            key=lambda candidate: (
                candidate.get("hasWorkEmail") is not True,
                candidate.get("hasEmails") is not True,
            ),
        )

        for candidate in ranked:
            job_title = (
                candidate.get("jobTitle")
                or candidate.get("job_title")
                or (candidate.get("data") or {}).get("jobTitle")
                or ""
            ).strip()
            if job_title:
                top_contact_titles_seen[job_title] += 1
            if not job_title:
                contact_filter_reasons["missing_job_title"] += 1
                continue

            persona_score, tier_name, persona_match_type, matched_label = _persona_match_profile(job_title)
            if persona_score > 0:
                candidate_record = {
                    "candidate": candidate,
                    "request_id": request_id,
                    "matched_title": job_title,
                    "persona_score": persona_score,
                    "persona_tier": tier_name,
                    "persona_match_type": persona_match_type,
                    "rank": _contact_title_rank(job_title, search_title_groups),
                    "order": candidate_order,
                }
                candidate_pool.append(candidate_record)
                if tier_name == "tier_1":
                    primary_matched_titles.append(job_title)
                    primary_candidate_pool.append(candidate_record)
                else:
                    fallback_matched_titles.append(job_title)
                    fallback_candidate_pool.append(candidate_record)
                    adjacent_matched_titles.append(job_title)
                    top_adjacent_titles_seen[matched_label or job_title] += 1
                candidate_order += 1
                if not _contact_has_pre_enrich_email(candidate):
                    contact_filter_reasons["missing_email_pre_enrich"] += 1
                continue

            contact_filter_reasons["persona_score=0.0 tier=none"] += 1

        contacts_after_filter_count = len(candidate_pool)
    else:
        if not search_result.contacts:
            skip_reasons.append("no_contact_found")
        if not request_id:
            skip_reasons.append("enrichment_missing_company_context")

    top_titles_summary = _top_titles(top_contact_titles_seen)
    top_adjacent_titles_summary = _top_titles(top_adjacent_titles_seen)
    top_filter_reasons_summary = _compact_counter(contact_filter_reasons)
    primary_pass_miss = bool(fallback_candidate_pool and not primary_candidate_pool)
    if primary_pass_miss and "title_filter_primary_miss" not in skip_reasons:
        skip_reasons.append("title_filter_primary_miss")
    if raw_contacts_count > 0 and contacts_after_filter_count == 0:
        print(
            f"[contact-discovery] company={company_name} contact_filter_summary "
            f"candidates_considered={candidates_considered} filtered_contacts=0 "
            f"top_contact_titles_seen={'|'.join(top_titles_summary) or 'none'} "
            f"top_adjacent_titles_seen={'|'.join(top_adjacent_titles_summary) or 'none'} "
            f"top_contact_filter_reasons={'|'.join(top_filter_reasons_summary) or 'none'}"
        )

    candidate_pool = sorted(
        candidate_pool,
        key=lambda item: (
            -item["persona_score"],
            item["candidate"].get("hasWorkEmail") is not True,
            item["candidate"].get("hasEmails") is not True,
            item["rank"],
            item["order"],
        ),
    )
    selected_candidates = candidate_pool[:_MAX_CONTACTS_TO_ENRICH]
    selected_for_enrich_count = len(selected_candidates)
    print(
        f"[contact-discovery] company={company_name} search_calls=1 raw_contacts={raw_contacts_count} "
        f"filtered_contacts={contacts_after_filter_count} selected_for_enrich={selected_for_enrich_count} "
        f"strategy=sequential_enrich"
    )

    if selected_candidates:
        enrich_capacity = check_stage_resource_capacity(
            "lusha",
            stage="contact_discovery",
            units_requested=LUSHA_CONTACT_ENRICH_CREDIT_COST,
            unit_type="credits",
        )
        if not enrich_capacity.allowed:
            stop_reason = "lusha_enrich_unavailable"
            resource_block_reason = enrich_capacity.reason
            print(
                f"[contact-discovery] enrich_skipped company={company_name} "
                f"reason={stop_reason} fallback_not_attempted=true"
            )
            return ContactSelectionResult(
                api_error_categories=tuple(api_error_categories),
                request_id=request_id,
                raw_contacts_count=raw_contacts_count,
                contacts_after_filter_count=contacts_after_filter_count,
                matched_titles=_dedupe(primary_matched_titles if primary_candidate_pool else fallback_matched_titles),
                skip_reasons=_dedupe(skip_reasons),
                raw_domain=domain_resolution.cleaned_domain,
                canonical_domain=domain_resolution.canonical_domain,
                lookup_domain=search_domain,
                domain_resolution_reason=domain_resolution.reason,
                suspicious_domain=domain_resolution.suspicious_domain,
                title_filter_primary_miss=bool(primary_pass_miss),
                fallback_persona_pass_used=bool(fallback_candidate_pool and not primary_candidate_pool),
                fallback_titles_matched=_dedupe(fallback_matched_titles if not primary_candidate_pool else []),
                primary_titles_matched=_dedupe(primary_matched_titles if primary_candidate_pool else []),
                selected_for_enrich_count=selected_for_enrich_count,
                enrich_attempted_count=enrich_attempted_count,
                enrich_success_count=enrich_success_count,
                candidates_considered=candidates_considered,
                usable_contacts_found=usable_contacts_found,
                matched_no_email_count=matched_no_email_count,
                top_contact_titles_seen=top_titles_summary,
                top_adjacent_titles_seen=tuple(),
                top_contact_filter_reasons=top_filter_reasons_summary,
                persona_match_type="adjacent" if fallback_candidate_pool else "",
                fallback_used=fallback_used,
                stop_reason=stop_reason,
                resource_block_reason=resource_block_reason,
            )

    for index, item in enumerate(selected_candidates, start=1):
        if index > 1:
            fallback_used = True
            print(f"[contact-discovery] company={company_name} fallback_enrich_triggered=true")

        candidate = item["candidate"]
        request_id = item["request_id"] or request_id
        contact_id = str(candidate.get("contactId") or "").strip()
        if not contact_id:
            skip_reasons.append("enrichment_missing_company_context")
            continue

        enrich_attempted_count += 1
        enrich_result = contact_client.enrich(
            request_id,
            [contact_id],
            log_api_call_fn=log_api_call_fn,
            pricing=pricing,
            company_name=company_name,
            enrich_attempts=enrich_attempted_count,
        )
        if enrich_result.error_category:
            api_error_categories.append(enrich_result.error_category)
            skip_reasons.append(enrich_result.error_category)
            print(
                f"Lusha enrich error ({request_id}): "
                f"{enrich_result.response_text}"
            )
            print(
                f"[contact-discovery] company={company_name} candidate={index} usable=false "
                f"email_present=false title_matches=false"
            )
            if enrich_result.error_category in hard_stop_error_categories:
                stop_reason = _stop_reason_for_error(enrich_result.error_category)
                resource_block_reason = enrich_result.error_category
                print(
                    f"[contact-discovery] enrich_skipped company={company_name} "
                    f"reason={stop_reason} fallback_not_attempted=true"
                )
                break
            continue

        enrich_success_count += 1
        enriched_contact = enrich_result.contacts.get(contact_id)
        if not enriched_contact:
            skip_reasons.append("enrichment_missing_company_context")
            print(
                f"[contact-discovery] company={company_name} candidate={index} usable=false "
                f"email_present=false title_matches=false"
            )
            continue

        enrich_company_from_lusha_fn(
            company_id=company_id,
            company_name=company_name,
            search_candidate=candidate,
            enriched_contact=enriched_contact,
        )

        job_title, email_value, full_name = _resolve_contact_identity(candidate, enriched_contact)
        usable, email_present, title_matches = _candidate_is_usable(candidate, enriched_contact, item["matched_title"])
        if title_matches and not email_present:
            matched_no_email_count += 1
        print(
            f"[contact-discovery] company={company_name} candidate={index} usable={str(usable).lower()} "
            f"email_present={str(email_present).lower()} title_matches={str(title_matches).lower()} "
            f"persona_match_type={item.get('persona_match_type', '') or 'unknown'} "
            f"matched_no_email={str(title_matches and not email_present).lower()}"
        )
        if not usable:
            skip_reasons.append("contact_missing_email")
            remaining_candidates = selected_candidates[index:]
            remaining_have_email = any(
                _contact_has_pre_enrich_email(other_item["candidate"]) for other_item in remaining_candidates
            )
            if not remaining_have_email:
                stop_reason = "stopped_after_no_email_candidates"
                print(
                    f"[contact-discovery] company={company_name} "
                    f"stop_reason={stop_reason} fallback_not_attempted=true"
                )
                break
            continue

        usable_contacts_found += 1
        parts = full_name.split(" ", 1)
        first_name = parts[0] if parts else ""
        last_name = parts[1] if len(parts) > 1 else ""
        final_selected_contact = f"{first_name} {last_name}".strip() or contact_id
        print(
            f"[contact-discovery] company={company_name} final_selected_contact={final_selected_contact} "
            f"enrich_attempts={enrich_attempted_count}"
        )

        return ContactSelectionResult(
            contact={
                "first_name": first_name,
                "last_name": last_name,
                "email": email_value,
                "job_title": job_title,
                "linkedin_url": "",
                "lusha_id": contact_id,
            },
            api_error_categories=tuple(api_error_categories),
            request_id=request_id,
            raw_contacts_count=raw_contacts_count,
            contacts_after_filter_count=contacts_after_filter_count,
            matched_titles=_dedupe(primary_matched_titles if primary_candidate_pool else fallback_matched_titles),
            skip_reasons=_dedupe(skip_reasons),
            raw_domain=domain_resolution.cleaned_domain,
            canonical_domain=domain_resolution.canonical_domain,
            lookup_domain=search_domain,
            domain_resolution_reason=domain_resolution.reason,
            suspicious_domain=domain_resolution.suspicious_domain,
            title_filter_primary_miss=bool(primary_pass_miss),
            fallback_persona_pass_used=any(item.get("persona_tier") != "tier_1" for item in selected_candidates),
            fallback_titles_matched=_dedupe(fallback_matched_titles if not primary_candidate_pool else []),
            primary_titles_matched=_dedupe(primary_matched_titles if primary_candidate_pool else []),
            selected_for_enrich_count=selected_for_enrich_count,
            enrich_attempted_count=enrich_attempted_count,
            enrich_success_count=enrich_success_count,
            candidates_considered=candidates_considered,
            usable_contacts_found=usable_contacts_found,
            matched_no_email_count=matched_no_email_count,
            top_contact_titles_seen=top_titles_summary,
            top_adjacent_titles_seen=top_adjacent_titles_summary,
            top_contact_filter_reasons=top_filter_reasons_summary,
            persona_match_type=item.get("persona_match_type", ""),
            fallback_used=fallback_used,
        )

    if raw_contacts_count <= 0:
        if not api_error_categories:
            skip_reasons.append("no_contact_found")
    elif not request_id:
        if not api_error_categories:
            skip_reasons.append("enrichment_missing_company_context")
        if not stop_reason:
            stop_reason = "enrichment_missing_company_context"
    elif contacts_after_filter_count <= 0:
        skip_reasons.append("no_matching_persona_title")
        if not stop_reason:
            stop_reason = "no_matching_persona_title"
    elif "contact_missing_email" not in skip_reasons:
        skip_reasons.append("unknown")
    if stop_reason == "" and selected_for_enrich_count > 0 and enrich_attempted_count == 0:
        stop_reason = "enrichment_missing_company_context"
    if stop_reason == "" and enrich_attempted_count > 0 and usable_contacts_found <= 0:
        stop_reason = "no_contact_with_email"

    print(
        f"[contact-discovery] company={company_name} final_selected_contact=none "
        f"enrich_attempts={enrich_attempted_count} stop_reason={stop_reason or 'unknown'}"
    )

    return ContactSelectionResult(
        api_error_categories=tuple(api_error_categories),
        request_id=request_id,
        raw_contacts_count=raw_contacts_count,
        contacts_after_filter_count=contacts_after_filter_count,
        matched_titles=_dedupe(primary_matched_titles if primary_candidate_pool else fallback_matched_titles),
        skip_reasons=_dedupe(skip_reasons),
        raw_domain=domain_resolution.cleaned_domain,
        canonical_domain=domain_resolution.canonical_domain,
        lookup_domain=search_domain,
        domain_resolution_reason=domain_resolution.reason,
        suspicious_domain=domain_resolution.suspicious_domain,
        title_filter_primary_miss=primary_pass_miss,
        fallback_persona_pass_used=any(item.get("persona_tier") != "tier_1" for item in selected_candidates),
        fallback_titles_matched=_dedupe(fallback_matched_titles if not primary_candidate_pool else []),
        primary_titles_matched=_dedupe(primary_matched_titles if primary_candidate_pool else []),
        selected_for_enrich_count=selected_for_enrich_count,
        enrich_attempted_count=enrich_attempted_count,
        enrich_success_count=enrich_success_count,
        candidates_considered=candidates_considered,
        usable_contacts_found=usable_contacts_found,
        matched_no_email_count=matched_no_email_count,
        top_contact_titles_seen=top_titles_summary,
        top_adjacent_titles_seen=top_adjacent_titles_summary,
        top_contact_filter_reasons=top_filter_reasons_summary,
        persona_match_type="adjacent" if fallback_candidate_pool and not primary_candidate_pool else ("strong" if primary_candidate_pool else ""),
        fallback_used=fallback_used,
        stop_reason=stop_reason,
        resource_block_reason=resource_block_reason,
    )
