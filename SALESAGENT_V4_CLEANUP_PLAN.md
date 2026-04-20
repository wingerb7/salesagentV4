# SalesAgent V4 Cleanup Plan

## 1. Phase 1 Implementation Summary

### Changes Made
- Made the limited batch runner more truthful about same-run draft output versus pipeline growth.
- Softened early theme pre-match rejection so sparse or weak company-search text is no longer rejected too aggressively before enrich.
- Tightened wording around ICP gating to reflect that this is best-effort validation on incomplete metadata, not a perfectly hard gate.
- Removed low-value dead weight from the active company-first path:
  - removed the unreliable `known_duplicate_company_id` novelty path
  - removed the dead `_insert_universe_lead()` path
  - removed the unused `universe_leads_added` stat from active prospecting reporting
- Marked universe-lead enrichment support as legacy, not part of the active company-first intake path.

### Files Changed
- [prospecting.py](/Users/bartwingelaar/salesagent_v4/app/pipeline/prospecting.py)
- [run_phase1_limited.py](/Users/bartwingelaar/salesagent_v4/scripts/run_phase1_limited.py)
- [test_pipeline.py](/Users/bartwingelaar/salesagent_v4/test_pipeline.py)

### Rationale
- The system was over-reporting “failure” in limited runs when accepted companies were simply too new to have crossed the Tier 2 signal window yet.
- Theme pre-match was acting too much like a hard reject on weak metadata. That is the wrong tradeoff for sparse company-search input.
- The term “hard ICP” was overstating certainty. The current gate is best-effort because country, industry, and employee data can still be missing before enrich.
- Dead or misleading paths increase cognitive load in an already oversized [prospecting.py](/Users/bartwingelaar/salesagent_v4/app/pipeline/prospecting.py).

### Intentionally Left For Later
- No structural split of `prospecting.py` yet.
- No scoring or threshold changes.
- No retrieval redesign.
- No contact/outreach/personalization redesign.
- No new heuristics were added in Phase 1.

## 2. Phase 2 Plan

### What To Split / Simplify / Unify
- Split [prospecting.py](/Users/bartwingelaar/salesagent_v4/app/pipeline/prospecting.py) into:
  - `lusha_company_client.py`
  - `prospecting_prefilters.py`
  - `prospecting_acceptance.py`
  - `prospecting_diagnostics.py`
  - thin orchestration wrapper in `prospecting.py`
- Consolidate Lusha IO now duplicated across:
  - [prospecting.py](/Users/bartwingelaar/salesagent_v4/app/pipeline/prospecting.py)
  - [contact_discovery.py](/Users/bartwingelaar/salesagent_v4/app/pipeline/contact_discovery.py)
- Unify overlapping validation logic across:
  - [prospecting.py](/Users/bartwingelaar/salesagent_v4/app/pipeline/prospecting.py)
  - [company_detection.py](/Users/bartwingelaar/salesagent_v4/app/pipeline/company_detection.py)
  - [qualification_agent.py](/Users/bartwingelaar/salesagent_v4/app/pipeline/qualification_agent.py)
- Review whether [company_detection.py](/Users/bartwingelaar/salesagent_v4/app/pipeline/company_detection.py) should shrink into a narrower post-signal company updater instead of redoing ICP work.
- Review signal mention / validation duplication across:
  - [generate_outreach.py](/Users/bartwingelaar/salesagent_v4/mailing/generate_outreach.py)
  - [personalization_agent.py](/Users/bartwingelaar/salesagent_v4/app/agents/personalization_agent.py)

### Why
- Too much logic is concentrated in one file.
- Similar concepts are checked in different ways in different stages.
- The current codebase is harder to reason about than the current throughput justifies.

### Migration Sequence
1. Extract shared Lusha HTTP helpers first.
2. Extract prefilter + diagnostics helpers from prospecting without changing behavior.
3. Extract acceptance/scoring helpers.
4. Slim company detection or explicitly re-scope it.
5. Normalize duplicate validation logic downstream.

### Risk Level
- Medium.
- The biggest risk is behavior drift during extraction, not feature loss.
- This phase should stay behavior-preserving as much as possible.

## 3. Phase 3 Plan

### Top ROI Improvements
- Improve post-accept conversion speed:
  - make the limited runner and pipeline measure staged conversion over time, not just same-run drafts
  - prioritize accepted companies that are most likely to get a usable signal/contact next
- Use enriched metadata more directly in ranking and routing instead of leaning on sparse pre-enrich inference.
- Improve search profile tuning based on observed yield per cluster, not intuition.
- Revisit seed-profile usage only where it clearly improves acceptance quality.

### What To Postpone
- More heuristic filters on weak metadata.
- More theme/service-firm cleverness.
- Fancier segment logic before volume justifies it.
- Extra prompt logic beyond the current segment-aware messaging.

## 4. Keep / Simplify / Remove Matrix

### Keep
- Company-first retrieval
- Static search profiles as a small MVP
- Novelty filtering before enrich
- Lusha raw debug capture
- Candidate / cluster / funnel diagnostics
- Dedicated schema fields for `icp_segment`, `lookalike_score`, `lookalike_reason`
- Contact reuse / stale-state repair

### Simplify
- Early theme filtering
- Prospecting flow readability
- ICP naming and reporting
- Qualification precision where upstream values are still flat or inferred

### Remove / Deprecate
- Dead universe-lead insertion path in company-first prospecting
- Unreliable duplicate checks that compare incompatible identifiers
- Legacy-only logic should be clearly marked as such

### Improve Later
- Shared Lusha client
- Cross-module validation consistency
- Company detection role in the architecture
- Search profile tuning from real yield data

## 5. Validation

### Commands Run
- `python3 -m py_compile app/pipeline/prospecting.py scripts/run_phase1_limited.py test_pipeline.py`
- `python3 test_pipeline.py`

### Caveats
- The Phase 1 cleanup does not change the underlying timing reality: newly accepted companies often still need time before signal/contact/draft conversion.
- The latest historical debug CSVs in `data/` may reflect runs before the newest service-firm narrowing and Phase 1 cleanup.
