# Gate Audit Phase 1

Focused audit of the currently live gates in the company -> signal -> contact -> qualification funnel.

## Summary
- Total gates found: 37
- Live gates: 35
- Inactive inventory entries: 2
- Hard gates: 32
- Soft gates: 5
- Top suspicious gates: `no_enrich_budget` (35), `weak_description_match` (33), `industry_not_allowed` (26), `exclude_keyword_government` (1), `exclude_keyword_public_sector` (1)
- Top overlapping gates: `duplicate_same_run`, `no_enrich_budget`, `weak_description_match`, `industry_not_allowed`, `duplicate_known_company`

## Live Gate Inventory
### `bad_company_domain`
- Stage: `prospecting.normalization`
- Human name: Bad canonical company domain
- Live: `false`
- Hard/soft: `soft`
- Configurable: `hard-coded`
- Severity: `high`
- Default action: `accept`
- Recommendation: `remap`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `none`
- Current behavior: The pipeline trusts whatever normalize_company_domain returns; there is no root-domain fallback or explicit bad-domain rejection.
- Notes: This is the Kruidvat-style failure mode: careers/jobs/vendor domains can pass through as canonical.
- Sources:
- `app/pipeline_v2/prospecting/field_extractors.py` - `normalize_company_domain()`: Strips scheme, path, and leading www only. Returns the normalized string as the canonical domain.
- `app/pipeline_v2/prospecting/company_normalizer.py` - `_extract_company_domain()`: Uses normalize_company_domain() on the first non-empty fqdn/domain/website field. Whatever comes back becomes Candidate.company_domain.

### `bad_subdomain_domain`
- Stage: `prospecting.normalization`
- Human name: Bad subdomain domain
- Live: `false`
- Hard/soft: `soft`
- Configurable: `hard-coded`
- Severity: `high`
- Default action: `accept`
- Recommendation: `remap`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `none`
- Current behavior: Subdomains such as careers, jobs, and vendor-hosted domains are not classified as suspicious and are not rewritten to a corporate root domain.
- Notes: Should become a canonical-root normalization plus soft fallback when careers/jobs patterns are detected.
- Sources:
- `app/pipeline_v2/prospecting/field_extractors.py` - `normalize_company_domain()`: No root-domain canonicalization or subdomain policy exists. Subdomains are preserved after the light normalization step.

### `duplicate_known_company`
- Stage: `prospecting.prefilter`
- Human name: Known-company dedupe
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `medium`
- Default action: `reject`
- Recommendation: `keep`
- Observed hits in debug CSVs: `13`
- Diagnostic labels: `duplicate_known_company`
- Current behavior: Rejects a candidate when the normalized domain or normalized company name already exists in the companies table.
- Notes: Valid, but it becomes unsafe when canonical domain normalization is wrong upstream.
- Sources:
- `app/pipeline_v2/prospecting/icp_filter.py` - `novelty_reject_reason()`: normalize_company_domain(candidate.company_domain) in known_domains OR normalize_company_name(candidate.company_name) in known_names. Returns REJECT_KNOWN_DOMAIN or REJECT_KNOWN_NAME.
- `app/pipeline_v2/prospecting/store.py` - `load_known_domains_and_names()`: Known domains and names are loaded from the companies table and normalized up front. This is the dedupe reference set for the entire run.

### `duplicate_same_run`
- Stage: `prospecting.normalize`
- Human name: Same-run duplicate dedupe
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `high`
- Default action: `reject`
- Recommendation: `keep`
- Observed hits in debug CSVs: `364`
- Diagnostic labels: `duplicate_same_run`
- Current behavior: Rejects repeated dedup keys within the same run before prefiltering or enrich spend.
- Notes: This is a throughput killer in the debug snapshot, but it is also doing intended duplicate suppression.
- Sources:
- `app/pipeline_v2/prospecting/flow.py` - `_run_profile()`: elif dedup_key in seen_dedup_keys: reject duplicate_same_run. Stops same-run duplicates immediately and increments prefiltered_out.
- `app/pipeline_v2/prospecting/normalization.py` - `company_candidate_dedupe_key()`: Dedupe key is derived from company_id, then domain, then name/country. Any collision is treated as the same candidate.

### `no_query_variants`
- Stage: `prospecting.search_plan`
- Human name: Missing query variants
- Live: `true`
- Hard/soft: `hard`
- Configurable: `configurable`
- Severity: `low`
- Default action: `skip`
- Recommendation: `keep`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `none`
- Current behavior: Skips a profile when it has no query_variants configured.
- Sources:
- `app/pipeline_v2/prospecting/flow.py` - `_run_profile()`: If profile.get('query_variants') is empty, return []. The profile produces no raw search candidates.

### `no_queries_planned`
- Stage: `prospecting.search_plan`
- Human name: Empty query plan
- Live: `true`
- Hard/soft: `hard`
- Configurable: `configurable`
- Severity: `low`
- Default action: `skip`
- Recommendation: `keep`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `none`
- Current behavior: Skips a profile when the rotation logic produces no planned query/page pairs.
- Sources:
- `app/pipeline_v2/prospecting/flow.py` - `_planned_queries() / _run_profile()`: If variants_per_run is 0 or the page/variant windows are empty, no queries are planned. The profile exits before search.

### `no_raw_companies_from_search`
- Stage: `prospecting.search_execution`
- Human name: Empty search response
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `medium`
- Default action: `skip`
- Recommendation: `keep`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `none`
- Current behavior: Short-circuits a profile when the search API returns zero companies after all planned queries.
- Sources:
- `app/pipeline_v2/prospecting/flow.py` - `_run_profile()`: If all_raw is empty after search calls, emit skip_reason=no_raw_companies_from_search. No downstream candidate exists for that profile run.

### `weak_description_match`
- Stage: `prospecting.prefilter`
- Human name: Weak description / theme match
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `critical`
- Default action: `reject`
- Recommendation: `convert hard fail -> soft score`
- Observed hits in debug CSVs: `33`
- Diagnostic labels: `weak_description_match`
- Current behavior: Rejects long-enough candidates when the description/theme matcher finds no strong phrase or keyword evidence.
- Notes: This overlaps heavily with service-firm exclusion and with lookalike scoring. It is likely too strict.
- Sources:
- `app/pipeline_v2/prospecting/theme_scorer.py` - `evaluate_theme_match()`: filtered = word_count >= 18 and not phrase_hits and not strong_token_hits and score == 0.0 Candidate gets REJECT_THEME_MISMATCH / clear_theme_mismatch.
- `app/pipeline_v2/prospecting/scoring.py` - `check_hard_icp()`: Theme mismatch returns REJECTED before enrich spend. This is the hard blocker in the flow.

### `service_firm_exclusion`
- Stage: `prospecting.prefilter`
- Human name: Service-firm exclusion
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `medium`
- Default action: `reject`
- Recommendation: `remap`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `exclude_service_firm`
- Current behavior: Rejects consulting / service-firm patterns and then gets collapsed into weak_description_match in diagnostics.
- Notes: This is a separate live gate even though the current diagnostics merge it into weak_description_match.
- Sources:
- `app/pipeline_v2/prospecting/theme_scorer.py` - `service_firm_exclusion()`: Hard matches on exclusion keywords, then soft consulting/client-delivery heuristics can still reject. Returns a hard reject when the service-firm heuristic trips.
- `app/pipeline_v2/prospecting/scoring.py` - `check_hard_icp()`: The rejection is surfaced as a generic clear_theme_mismatch path in the flow. Diagnostics currently collapse it into weak_description_match.

### `exclude_keyword_public_sector`
- Stage: `prospecting.prefilter`
- Human name: Exclude keyword: public sector
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `medium`
- Default action: `reject`
- Recommendation: `remap`
- Observed hits in debug CSVs: `1`
- Diagnostic labels: `exclude_keyword=public sector`
- Current behavior: Rejects when the literal phrase appears in company name or description.
- Notes: This looks too blunt for public-sector-adjacent companies and should probably become a softer score or a manual-review flag.
- Sources:
- `app/pipeline_v2/prospecting/icp_filter.py` - `passes_hard_icp()`: for keyword in EXCLUDE_KEYWORDS: if keyword in company_name or description: reject. Returns reason=exclude_keyword=public sector.
- `app/workflows/company_gate/discovery_gate.py` - `CompanyDetectionAgent.ICP_CONFIG`: The same exclusion text appears in downstream company gating config. Legacy company gating can re-reject the same pattern.

### `exclude_keyword_government`
- Stage: `prospecting.prefilter`
- Human name: Exclude keyword: government
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `medium`
- Default action: `reject`
- Recommendation: `remap`
- Observed hits in debug CSVs: `1`
- Diagnostic labels: `exclude_keyword=government`
- Current behavior: Rejects when the literal phrase appears in company name or description.
- Notes: Government and public-sector terms should probably be downgraded rather than hard-blocked when the company is clearly an end customer.
- Sources:
- `app/pipeline_v2/prospecting/icp_filter.py` - `passes_hard_icp()`: for keyword in EXCLUDE_KEYWORDS: if keyword in company_name or description: reject. Returns reason=exclude_keyword=government.
- `app/workflows/company_gate/discovery_gate.py` - `CompanyDetectionAgent.ICP_CONFIG`: The same exclusion text appears in downstream company gating config. Legacy company gating can re-reject the same pattern.

### `country_not_allowed`
- Stage: `prospecting.prefilter`
- Human name: Country not allowed
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `high`
- Default action: `reject`
- Recommendation: `keep`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `country_not_allowed`
- Current behavior: Rejects candidates whose country is not in the allowed ICP country set.
- Notes: Valid if country normalization is correct. If country is missing or mis-normalized, this gate is over-triggering downstream.
- Sources:
- `app/pipeline_v2/prospecting/icp_filter.py` - `passes_hard_icp()`: If country is set and country not in ICP_ALLOWED_COUNTRIES, reject. Returns reason=country=XX.
- `app/domain/companies/signal_gate.py` - `legacy_company_admission_fallback()`: Older downstream company gating repeats the same country filter. Returns a rejection reason when outside target_countries.

### `industry_not_allowed`
- Stage: `prospecting.prefilter`
- Human name: Industry not allowed
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `critical`
- Default action: `reject`
- Recommendation: `remap`
- Observed hits in debug CSVs: `26`
- Diagnostic labels: `industry_not_allowed`
- Current behavior: Rejects candidates unless the normalized industry string contains one of the allowed ICP labels.
- Notes: This is the clearest literal-mapping problem in the funnel. Vattenfall / Statkraft / Backbase style records can fail here even when they are obviously in-scope.
- Sources:
- `app/pipeline_v2/prospecting/icp_filter.py` - `industry_allowed() / passes_hard_icp()`: any(label.lower() in normalized for label in TARGET_INDUSTRY_LABELS) Returns reason=industry=<raw string> when no substring match exists.
- `app/domain/companies/signal_gate.py` - `legacy_company_admission_fallback()`: industry_matches_icp_keywords() is reused for downstream company gating. A second hard reject can happen later even if prospecting passed.
- `app/domain/icp/policy.py` - `industry_matches_icp_keywords()`: Matches by substring against a keyword list. This is too literal for NAICS-like or vendor-specific industry strings.

### `employee_count_missing`
- Stage: `prospecting.prefilter`
- Human name: Missing employee count
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `high`
- Default action: `reject`
- Recommendation: `relax`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `employee_count_missing`
- Current behavior: Rejects candidates when employee_count cannot be inferred well enough to assign an ICP segment.
- Notes: Missing headcount should probably be a soft score, not a hard blocker, when domain and industry evidence are strong.
- Sources:
- `app/pipeline_v2/prospecting/icp_filter.py` - `classify_candidate_segment() / passes_hard_icp()`: If employee_count is absent and no text inference yields a segment, reject. Returns reason=employee_count=None.

### `employee_count_below_min`
- Stage: `prospecting.prefilter`
- Human name: Employee count below minimum
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `medium`
- Default action: `reject`
- Recommendation: `keep`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `employee_count_below_min`
- Current behavior: Rejects companies below the configured minimum employee threshold.
- Sources:
- `app/pipeline_v2/prospecting/icp_filter.py` - `passes_hard_icp()`: if employee_count and employee_count < ICP_MIN_EMPLOYEES: reject. Returns reason=employee_count=<value>.
- `app/domain/companies/signal_gate.py` - `legacy_company_admission_fallback()`: The same min-employees check is repeated downstream. This creates duplicate blocking for older companies.

### `no_enrich_budget`
- Stage: `prospecting.shortlist`
- Human name: No enrich budget
- Live: `true`
- Hard/soft: `soft`
- Configurable: `configurable`
- Severity: `critical`
- Default action: `defer`
- Recommendation: `relax`
- Observed hits in debug CSVs: `35`
- Diagnostic labels: `no_enrich_budget`
- Current behavior: Candidates below the per-profile shortlist cap are deferred instead of enriched immediately.
- Notes: This is artificial scarcity when accepted volume is already low. It should become adaptive.
- Sources:
- `app/pipeline_v2/prospecting/flow.py` - `_run_profile()`: shortlisted = ranked[:enrich_budget]; non_shortlisted are deferred with DEFER_NOT_SHORTLISTED. The shortlist cap is the direct throughput limiter.
- `app/pipeline_v2/prospecting/flow.py` - `run_prospecting()`: backlog_budget = max(0, enrich_budget - current_run_enriched). Unused enrich budget can be filled from backlog, but only after the current run.

### `lookalike_below_threshold`
- Stage: `prospecting.lookalike`
- Human name: Lookalike below threshold
- Live: `true`
- Hard/soft: `hard`
- Configurable: `configurable`
- Severity: `high`
- Default action: `reject`
- Recommendation: `relax`
- Observed hits in debug CSVs: `1`
- Diagnostic labels: `lookalike_below_threshold`
- Current behavior: Rejects enriched candidates unless the lookalike score clears the threshold or an ICP override matches.
- Notes: This gate is defensible, but it is likely compounding the description gate. It should probably be softened before the threshold itself is reduced.
- Sources:
- `app/pipeline_v2/prospecting/scoring.py` - `compute_lookalike()`: accepted = bool(overrides) or score >= threshold_points. Rejects to REJECT_LOOKALIKE when the score falls short.
- `app/pipeline_v2/prospecting/rules.py` - `resolve_lookalike_threshold_ratio() / lookalike_threshold_ratio_for_candidate()`: Threshold can be overridden by env var and softened for multinational or weak-theme cases. The candidate-specific threshold is already somewhat dynamic.

### `segment_mix_deferred`
- Stage: `prospecting.global_cap`
- Human name: Segment mix deferred
- Live: `true`
- Hard/soft: `soft`
- Configurable: `hard-coded`
- Severity: `medium`
- Default action: `defer`
- Recommendation: `keep`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `segment_mix_deferred`
- Current behavior: Accepted candidates beyond the weekly slot budget are deferred to preserve the configured segment mix.
- Notes: Not a blocker in the strict sense, but it absolutely affects delivered volume.
- Sources:
- `app/pipeline_v2/prospecting/flow.py` - `run_prospecting()`: If len(accepted) > remaining_slots, candidates outside the segment mix are marked deferred_segment_mix. Accepted companies are not dropped, but they are pushed into backlog.
- `app/pipeline_v2/prospecting/segment_mix.py` - `prioritize_candidates_by_segment_mix()`: The allocator enforces configured share targets per ICP segment. This is the actual balancing policy.

### `signal_window_pending`
- Stage: `signal_discovery.fallback_generation`
- Human name: Signal window pending
- Live: `true`
- Hard/soft: `soft`
- Configurable: `configurable`
- Severity: `medium`
- Default action: `defer`
- Recommendation: `keep`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `none`
- Current behavior: Tier 2 and Tier 3 signals only materialize once the age window is reached and the company has no recent contact or existing signal.
- Notes: This is a deliberate time gate, not a bug, but it should be visible in the audit because it delays supply.
- Sources:
- `app/domain/signals/fallback_generation.py` - `generate_tier_2_fallback()`: datetime('now') must be at least created_at + 14 days unless test_mode is enabled. No tier-2 signal is created before that window.
- `app/domain/signals/fallback_generation.py` - `generate_tier_3_fallback()`: datetime('now') must be at least created_at + 30 days unless test_mode is enabled. No tier-3 signal is created before that window.

### `stale_tier1_article`
- Stage: `signal_discovery.tier1_scan`
- Human name: Stale Tier 1 article
- Live: `true`
- Hard/soft: `hard`
- Configurable: `configurable`
- Severity: `low`
- Default action: `skip`
- Recommendation: `keep`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `none`
- Current behavior: Skips news items older than the configured max age for that signal type.
- Sources:
- `app/workflows/signal_discovery/discovery.py` - `scan_google_news()`: If article_is_recent is false, the item is skipped. The signal is not stored.

### `duplicate_signal`
- Stage: `signal_discovery.tier1_scan`
- Human name: Duplicate signal
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `low`
- Default action: `skip`
- Recommendation: `keep`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `none`
- Current behavior: Skips an incoming Tier 1 article when the signal hash already exists.
- Sources:
- `app/workflows/signal_discovery/discovery.py` - `scan_google_news()`: _find_existing_signal() on the hash returns an existing row. The duplicate is counted and ignored.
- `app/domain/signals/fallback_generation.py` - `generate_tier_2_fallback() / generate_tier_3_fallback()`: Fallback signals are also hash-deduped through signal_exists_fn. The same signal type/date pair will not be recreated.

### `company_alias_match_required`
- Stage: `signal_discovery.tier1_scan`
- Human name: Company alias match required
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `medium`
- Default action: `skip`
- Recommendation: `keep`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `none`
- Current behavior: A news item must clearly mention the company alias in the headline or summary before it can become a signal.
- Sources:
- `app/domain/signals/company_aliases.py` - `article_clearly_mentions_company()`: Requires a stable alias match in title or summary text. If no alias matches, the article is ignored.
- `app/workflows/signal_discovery/discovery.py` - `scan_google_news()`: Matched company is only assigned when the alias check passes. No matching company means no signal.

### `eu_relevance_gate`
- Stage: `signal_discovery.tier1_scan`
- Human name: EU relevance gate
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `medium`
- Default action: `skip`
- Recommendation: `keep`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `none`
- Current behavior: Rejects articles that appear non-EU and do not fall back to a relevant company country.
- Sources:
- `app/domain/signals/company_aliases.py` - `is_eu_relevant()`: Non-EU terms in the title dominate, or the company country is outside the EU set. The article is not treated as a qualifying signal.

### `no_signal_found`
- Stage: `contact_discovery.queue`
- Human name: No signal found for company
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `critical`
- Default action: `skip`
- Recommendation: `keep`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `no_signal_found`
- Current behavior: Skips a qualified company when no primary signal can be linked to it.
- Notes: This is a deliberate dependency gate. If it fires often, the problem is usually upstream signal supply or broken signal/company linking.
- Sources:
- `app/workflows/contact_discovery/company_queue.py` - `evaluate_company_run_guard()`: signal_linking.get_primary_signal_id(company_id) returns no signal_id. The company is skipped before contact selection.

### `active_sequence_exists`
- Stage: `contact_discovery.queue`
- Human name: Active outreach sequence exists
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `medium`
- Default action: `skip`
- Recommendation: `keep`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `none`
- Current behavior: Skips a company when an active sequence is already running.
- Sources:
- `app/workflows/contact_discovery/company_queue.py` - `evaluate_company_run_guard()`: lead_reuse.has_active_sequence(...) is true. The company is not re-processed.

### `contact_limit_reached`
- Stage: `contact_discovery.queue`
- Human name: Company contact limit reached
- Live: `true`
- Hard/soft: `hard`
- Configurable: `configurable`
- Severity: `medium`
- Default action: `skip`
- Recommendation: `keep`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `none`
- Current behavior: Skips a company once the active outreach contact cap is hit inside the configured 30-day window.
- Sources:
- `app/workflows/contact_discovery/company_queue.py` - `evaluate_company_run_guard()`: lead_reuse.check_contact_limit(...) returns false. No new contact selection work is done.
- `app/domain/companies/signal_gate.py` - `check_contact_limit()`: Counts recent active outreach leads within 30 days. Acts as the underlying cap policy.

### `budget_exceeded`
- Stage: `contact_discovery.stop_condition`
- Human name: Daily budget exceeded
- Live: `true`
- Hard/soft: `hard`
- Configurable: `configurable`
- Severity: `high`
- Default action: `stop`
- Recommendation: `keep`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `none`
- Current behavior: Stops the entire contact discovery loop when the daily spend cap is crossed.
- Sources:
- `app/workflows/contact_discovery/company_queue.py` - `evaluate_stop_condition()`: budget_checker() is true. Contact discovery halts for the rest of the run.

### `lusha_cap_reached`
- Stage: `contact_discovery.stop_condition`
- Human name: Lusha daily cap reached
- Live: `true`
- Hard/soft: `hard`
- Configurable: `configurable`
- Severity: `high`
- Default action: `stop`
- Recommendation: `keep`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `none`
- Current behavior: Stops the contact discovery loop when the Lusha daily API cap is hit.
- Sources:
- `app/workflows/contact_discovery/company_queue.py` - `evaluate_stop_condition()`: api_cap_checker('lusha') is true. Contact discovery halts for the rest of the run.

### `no_contact_found`
- Stage: `contact_discovery.selection`
- Human name: No contact found
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `critical`
- Default action: `skip`
- Recommendation: `remap`
- Observed hits in debug CSVs: `1`
- Diagnostic labels: `no_contact_found`
- Current behavior: Skips a company when Lusha returns zero usable contacts after all persona title searches.
- Notes: The Kruidvat careerskruidvat.com example suggests this can be a domain-identity problem rather than a true zero-contact company.
- Sources:
- `app/domain/leads/contact_selection.py` - `select_best_contact()`: If raw_contacts_count <= 0, append no_contact_found. The company produces no contactable lead.
- `app/workflows/contact_discovery/discovery.py` - `process_qualified_companies()`: Selection failure is recorded as a skip and written to the debug CSV. No lead is created.

### `no_matching_persona_title`
- Stage: `contact_discovery.selection`
- Human name: No matching persona title
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `medium`
- Default action: `skip`
- Recommendation: `relax`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `no_matching_persona_title`
- Current behavior: Skips a company when returned contacts exist but none match the target persona title groups.
- Notes: This is often a title-list calibration issue, not a total company failure.
- Sources:
- `app/domain/leads/contact_selection.py` - `select_best_contact()`: contacts_after_filter_count stays at 0 and matched_titles is empty. The company has contacts, but none satisfy the current persona list.

### `title_filter_too_strict`
- Stage: `contact_discovery.selection`
- Human name: Title filter too strict
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `high`
- Default action: `skip`
- Recommendation: `relax`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `title_filter_too_strict`
- Current behavior: Skips a company when persona-like titles were seen but all candidates were filtered out before contact selection.
- Notes: This is the right place to add a fallback title pass, not another hard reject.
- Sources:
- `app/domain/leads/contact_selection.py` - `select_best_contact()`: If contacts_after_filter_count <= 0 and matched_titles exists, append title_filter_too_strict. The title screen rejected all candidates.

### `contact_missing_email`
- Stage: `contact_discovery.selection`
- Human name: Contact missing email
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `high`
- Default action: `skip`
- Recommendation: `relax`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `contact_missing_email`
- Current behavior: Skips a selected contact when no work email can be extracted from enrichment.
- Notes: A second enrich attempt or alternate channel fallback would likely be better than treating this as a full stop.
- Sources:
- `app/domain/leads/contact_selection.py` - `select_best_contact()`: If email_value is empty after enrich, append contact_missing_email. The selected contact cannot become a lead.
- `app/workflows/contact_discovery/discovery.py` - `process_qualified_companies()`: A no_email_from_enrich application result is normalized to contact_missing_email. The debug CSV surfaces the same issue.
- `app/workflows/lead_qualification/qualification.py` - `process_all_leads()`: Only leads with non-empty emails are eligible downstream. This is the later-stage prerequisite gate.

### `enrichment_missing_company_context`
- Stage: `contact_discovery.selection`
- Human name: Missing enrichment context
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `medium`
- Default action: `skip`
- Recommendation: `keep`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `enrichment_missing_company_context`
- Current behavior: Skips contact work when the search/enrich request_id is missing or Lusha enrichment cannot be matched back to the company.
- Sources:
- `app/domain/leads/contact_selection.py` - `select_best_contact()`: If search_result.request_id is missing, append enrichment_missing_company_context. Without context, enrich cannot be safely applied.

### `duplicate_contact`
- Stage: `contact_discovery.application`
- Human name: Duplicate contact
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `medium`
- Default action: `skip`
- Recommendation: `keep`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `duplicate_contact`
- Current behavior: Prevents creating a new lead when the contact email already exists in an active sequence or another company.
- Sources:
- `app/domain/leads/contact_application.py` - `apply_contact()`: Duplicate email outcomes from lead_reuse.resolve_duplicate_email_outcome() are returned before add_lead(). The contact is reused or skipped instead of inserted again.
- `app/domain/leads/reuse.py` - `resolve_duplicate_email_outcome()`: The duplicate policy decides whether a contact is reused, duplicated, or added. This is the underlying dedupe policy.

### `lead_status_contact_found`
- Stage: `qualification.entry`
- Human name: Lead status must be contact_found
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `medium`
- Default action: `filter`
- Recommendation: `keep`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `none`
- Current behavior: Only leads already marked contact_found are considered for downstream qualification scoring.
- Sources:
- `app/workflows/lead_qualification/qualification.py` - `process_all_leads()`: WHERE l.status = 'contact_found'. All other leads are excluded from qualification.

### `lead_requires_email`
- Stage: `qualification.entry`
- Human name: Lead requires email
- Live: `true`
- Hard/soft: `hard`
- Configurable: `hard-coded`
- Severity: `high`
- Default action: `filter`
- Recommendation: `keep`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `none`
- Current behavior: Only leads with a non-empty email are eligible for qualification routing.
- Sources:
- `app/workflows/lead_qualification/qualification.py` - `process_all_leads()`: WHERE l.email IS NOT NULL AND TRIM(l.email) != ''. Leads without email do not enter scoring or routing.
- `app/workflows/lead_qualification/qualification.py` - `repair_signal_ready_without_email()`: Invalid signal_ready leads without email are repaired before processing. This repair is the safety valve for the prerequisite gate.

### `tier1_priority_threshold`
- Stage: `qualification.routing`
- Human name: Tier 1 priority threshold
- Live: `true`
- Hard/soft: `hard`
- Configurable: `configurable`
- Severity: `medium`
- Default action: `route`
- Recommendation: `keep`
- Observed hits in debug CSVs: `0`
- Diagnostic labels: `none`
- Current behavior: Tier 1 signals route to dormant unless the final priority score clears the configured threshold.
- Sources:
- `app/domain/leads/routing.py` - `route_priority_score()`: if is_tier_1 and priority_score < tier_1_threshold: route to dormant. Tier 1 leads below threshold do not reach signal_ready.

## Recommended Gate Removals / Relaxations

| gate_id | current behavior | proposed change | risk | expected effect | action |
| --- | --- | --- | --- | --- | --- |
| `bad_company_domain` | The pipeline trusts whatever normalize_company_domain returns; there is no root-domain fallback or explicit bad-domain rejection. | Canonical root-domain normalization plus soft fallback for careers/jobs/vendor subdomains. | low | raw coverage up, accepted companies up, contactable companies up, noise low | remap |
| `bad_subdomain_domain` | Subdomains such as careers, jobs, and vendor-hosted domains are not classified as suspicious and are not rewritten to a corporate root domain. | Canonical root-domain normalization plus soft fallback for careers/jobs/vendor subdomains. | low | raw coverage up, accepted companies up, contactable companies up, noise low | remap |
| `industry_not_allowed` | Rejects candidates unless the normalized industry string contains one of the allowed ICP labels. | Map raw industry strings into ICP buckets before gating; downgrade ambiguous labels to scoring. | medium | raw coverage up, accepted companies up, contactable companies up, noise medium | remap |
| `weak_description_match` | Rejects long-enough candidates when the description/theme matcher finds no strong phrase or keyword evidence. | Convert the hard reject into a soft score or defer it behind lookalike scoring. | medium | raw coverage up, accepted companies up, contactable companies up, noise medium | convert hard fail -> soft score |
| `no_enrich_budget` | Candidates below the per-profile shortlist cap are deferred instead of enriched immediately. | Make shortlist budget adaptive when accepted volume is low; fill from backlog earlier. | low | raw coverage unchanged, accepted companies unchanged, contactable companies up, noise low | relax threshold |
| `title_filter_too_strict` | Skips a company when persona-like titles were seen but all candidates were filtered out before contact selection. | Add a fallback persona pass and accept nearby seniority/title variants. | low | raw coverage unchanged, accepted companies unchanged, contactable companies up, noise low | relax threshold |
| `no_contact_found` | Skips a company when Lusha returns zero usable contacts after all persona title searches. | Treat careers/jobs domains as non-canonical and retry with a root-domain fallback. | low | raw coverage up, accepted companies unchanged, contactable companies up, noise low | remap normalization |
| `lookalike_below_threshold` | Rejects enriched candidates unless the lookalike score clears the threshold or an ICP override matches. | Lower the default threshold a bit and keep the override path for obvious ICP matches. | medium | raw coverage up, accepted companies up, contactable companies up, noise medium | relax threshold |
| `exclude_keyword_public_sector` | Rejects when the literal phrase appears in company name or description. | Downgrade to a soft score or manual-review flag instead of a hard reject. | low | raw coverage up, accepted companies up, contactable companies up, noise low | convert hard fail -> soft score |
| `exclude_keyword_government` | Rejects when the literal phrase appears in company name or description. | Downgrade to a soft score or manual-review flag instead of a hard reject. | low | raw coverage up, accepted companies up, contactable companies up, noise low | convert hard fail -> soft score |

## Special Focus Areas

### Domain / Company Identity
- `normalize_company_domain()` currently strips scheme, path, and `www` only.
- It does not canonicalize root domains or flag careers/jobs/vendor subdomains.
- That means `careerskruidvat.com` can be treated as canonical and later cause `no_contact_found` even when the company is real.

### Industry Gating
- `industry_allowed()` and `industry_matches_icp_keywords()` both use substring matching against label/keyword lists.
- Raw strings such as `Other Electric Power Generation` or NAICS-like values can miss the bucket even when the company is clearly in scope.
- This gate should be remapped before it is tightened.

### Description / Theme Matching
- `weak_description_match` is the most aggressive prefilter gate after industry.
- It overlaps with service-firm exclusion and lookalike scoring, so it is probably over-blocking.

### Enrich Budget
- The enrich shortlist cap is a hard throughput limiter and produces `no_enrich_budget` deferrals.
- It should become adaptive when accepted volume is low.

### Exclude Keywords
- `public sector` and `government` are currently hard blockers.
- They should likely become softer manual-review or scoring flags unless the company is actually a target-adjacent end customer.
