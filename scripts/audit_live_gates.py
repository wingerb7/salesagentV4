from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter
from pathlib import Path
from typing import Iterable

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.gate_inventory.gates import GateInventoryItem, get_gate_inventory


DEFAULT_DOC_PATH = PROJECT_ROOT / "docs" / "gate_audit_phase1.md"
DEFAULT_PROSPECTING_DEBUG = PROJECT_ROOT / "data" / "debug_prospecting_candidates_v2.csv"
DEFAULT_CONTACT_DEBUG = PROJECT_ROOT / "data" / "debug_contact_discovery_candidates_v2.csv"
SEVERITY_RANK = {"critical": 4, "high": 3, "medium": 2, "low": 1}


def _read_counts(path: Path, field: str) -> Counter[str]:
    counts: Counter[str] = Counter()
    if not path.exists():
        return counts
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            value = (row.get(field) or "").strip()
            if value:
                counts[value] += 1
    return counts


def load_observed_hits() -> Counter[str]:
    counts = Counter()
    counts.update(_read_counts(DEFAULT_PROSPECTING_DEBUG, "primary_reason"))
    counts.update(_read_counts(DEFAULT_CONTACT_DEBUG, "primary_skip_reason"))
    return counts


def _source_lines(item: GateInventoryItem) -> list[str]:
    lines: list[str] = []
    for source in item.sources:
        lines.append(
            f"- `{source.source_file}` - `{source.function}`: {source.condition} {source.effect}"
        )
    return lines


def _gate_hit_count(item: GateInventoryItem, hits: Counter[str]) -> int:
    if item.diagnostic_labels:
        return sum(hits.get(label, 0) for label in item.diagnostic_labels)
    return hits.get(item.gate_id, 0)


def _render_gate_section(item: GateInventoryItem, observed_hits: int) -> str:
    lines = [
        f"### `{item.gate_id}`",
        f"- Stage: `{item.stage}`",
        f"- Human name: {item.human_name}",
        f"- Live: `{str(item.live).lower()}`",
        f"- Hard/soft: `{item.hard_or_soft}`",
        f"- Configurable: `{item.configurable}`",
        f"- Severity: `{item.severity}`",
        f"- Default action: `{item.default_action}`",
        f"- Recommendation: `{item.recommendation}`",
        f"- Observed hits in debug CSVs: `{observed_hits}`",
        f"- Diagnostic labels: `{', '.join(item.diagnostic_labels) if item.diagnostic_labels else 'none'}`",
        f"- Current behavior: {item.current_behavior}",
    ]
    if item.notes:
        lines.append(f"- Notes: {item.notes}")
    lines.append("- Sources:")
    lines.extend(_source_lines(item))
    lines.append("")
    return "\n".join(lines)


def _summary_lines(inventory: Iterable[GateInventoryItem], hits: Counter[str]) -> list[str]:
    items = list(inventory)
    hard_count = sum(1 for item in items if item.hard_or_soft == "hard")
    soft_count = sum(1 for item in items if item.hard_or_soft == "soft")
    live_count = sum(1 for item in items if item.live)
    inactive_count = len(items) - live_count
    suspicious = [
        item
        for item in items
        if item.live and item.recommendation in {"relax", "remap", "convert hard fail -> soft score", "remove"}
    ]
    overlapping = [
        item
        for item in items
        if item.live and len(item.sources) > 1
    ]
    lines = [
        f"- Total gates found: {len(items)}",
        f"- Live gates: {live_count}",
        f"- Inactive inventory entries: {inactive_count}",
        f"- Hard gates: {hard_count}",
        f"- Soft gates: {soft_count}",
        "- Top suspicious gates: "
        + ", ".join(
            f"`{item.gate_id}` ({_gate_hit_count(item, hits)})"
            for item in sorted(suspicious, key=lambda item: (-_gate_hit_count(item, hits), item.gate_id))[:5]
        ),
        "- Top overlapping gates: "
        + ", ".join(
            f"`{item.gate_id}`"
            for item in sorted(
                overlapping,
                key=lambda item: (
                    -_gate_hit_count(item, hits),
                    -SEVERITY_RANK.get(item.severity, 0),
                    -len(item.sources),
                    item.gate_id,
                ),
            )[:5]
        ),
    ]
    return lines


def _recommendation_table(inventory: Iterable[GateInventoryItem], hits: Counter[str]) -> str:
    ranked_ids = [
        "bad_company_domain",
        "bad_subdomain_domain",
        "industry_not_allowed",
        "weak_description_match",
        "no_enrich_budget",
        "title_filter_too_strict",
        "no_contact_found",
        "lookalike_below_threshold",
        "exclude_keyword_public_sector",
        "exclude_keyword_government",
    ]
    by_id = {item.gate_id: item for item in inventory}
    rows = [
        "| gate_id | current behavior | proposed change | risk | expected effect | action |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for gate_id in ranked_ids:
        item = by_id.get(gate_id)
        if not item:
            continue
        if gate_id in {"bad_company_domain", "bad_subdomain_domain"}:
            proposed = "Canonical root-domain normalization plus soft fallback for careers/jobs/vendor subdomains."
            risk = "low"
            effect = "raw coverage up, accepted companies up, contactable companies up, noise low"
            action = "remap"
        elif gate_id == "industry_not_allowed":
            proposed = "Map raw industry strings into ICP buckets before gating; downgrade ambiguous labels to scoring."
            risk = "medium"
            effect = "raw coverage up, accepted companies up, contactable companies up, noise medium"
            action = "remap"
        elif gate_id == "weak_description_match":
            proposed = "Convert the hard reject into a soft score or defer it behind lookalike scoring."
            risk = "medium"
            effect = "raw coverage up, accepted companies up, contactable companies up, noise medium"
            action = "convert hard fail -> soft score"
        elif gate_id == "no_enrich_budget":
            proposed = "Make shortlist budget adaptive when accepted volume is low; fill from backlog earlier."
            risk = "low"
            effect = "raw coverage unchanged, accepted companies unchanged, contactable companies up, noise low"
            action = "relax threshold"
        elif gate_id == "title_filter_too_strict":
            proposed = "Add a fallback persona pass and accept nearby seniority/title variants."
            risk = "low"
            effect = "raw coverage unchanged, accepted companies unchanged, contactable companies up, noise low"
            action = "relax threshold"
        elif gate_id == "no_contact_found":
            proposed = "Treat careers/jobs domains as non-canonical and retry with a root-domain fallback."
            risk = "low"
            effect = "raw coverage up, accepted companies unchanged, contactable companies up, noise low"
            action = "remap normalization"
        elif gate_id == "lookalike_below_threshold":
            proposed = "Lower the default threshold a bit and keep the override path for obvious ICP matches."
            risk = "medium"
            effect = "raw coverage up, accepted companies up, contactable companies up, noise medium"
            action = "relax threshold"
        elif gate_id == "exclude_keyword_government":
            proposed = "Downgrade to a soft score or manual-review flag instead of a hard reject."
            risk = "low"
            effect = "raw coverage up, accepted companies up, contactable companies up, noise low"
            action = "convert hard fail -> soft score"
        else:
            proposed = "Downgrade to a soft score or manual-review flag instead of a hard reject."
            risk = "low"
            effect = "raw coverage up, accepted companies up, contactable companies up, noise low"
            action = "convert hard fail -> soft score"
        rows.append(
            f"| `{gate_id}` | {item.current_behavior} | {proposed} | {risk} | {effect} | {action} |"
        )
    return "\n".join(rows)


def render_markdown(inventory: Iterable[GateInventoryItem], hits: Counter[str]) -> str:
    items = list(inventory)
    lines = [
        "# Gate Audit Phase 1",
        "",
        "Focused audit of the currently live gates in the company -> signal -> contact -> qualification funnel.",
        "",
        "## Summary",
        * _summary_lines(items, hits),
        "",
        "## Live Gate Inventory",
    ]
    for item in items:
        lines.append(_render_gate_section(item, _gate_hit_count(item, hits)))
    lines.extend(
        [
            "## Recommended Gate Removals / Relaxations",
            "",
            _recommendation_table(items, hits),
            "",
            "## Special Focus Areas",
            "",
            "### Domain / Company Identity",
            "- `normalize_company_domain()` currently strips scheme, path, and `www` only.",
            "- It does not canonicalize root domains or flag careers/jobs/vendor subdomains.",
            "- That means `careerskruidvat.com` can be treated as canonical and later cause `no_contact_found` even when the company is real.",
            "",
            "### Industry Gating",
            "- `industry_allowed()` and `industry_matches_icp_keywords()` both use substring matching against label/keyword lists.",
            "- Raw strings such as `Other Electric Power Generation` or NAICS-like values can miss the bucket even when the company is clearly in scope.",
            "- This gate should be remapped before it is tightened.",
            "",
            "### Description / Theme Matching",
            "- `weak_description_match` is the most aggressive prefilter gate after industry.",
            "- It overlaps with service-firm exclusion and lookalike scoring, so it is probably over-blocking.",
            "",
            "### Enrich Budget",
            "- The enrich shortlist cap is a hard throughput limiter and produces `no_enrich_budget` deferrals.",
            "- It should become adaptive when accepted volume is low.",
            "",
            "### Exclude Keywords",
            "- `public sector` and `government` are currently hard blockers.",
            "- They should likely become softer manual-review or scoring flags unless the company is actually a target-adjacent end customer.",
        ]
    )
    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit live funnel gates and write a markdown report.")
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_DOC_PATH,
        help="Path to the markdown audit report.",
    )
    parser.add_argument(
        "--print-only",
        action="store_true",
        help="Print the summary to stdout without writing the markdown report.",
    )
    args = parser.parse_args()

    inventory = get_gate_inventory()
    hits = load_observed_hits()
    markdown = render_markdown(inventory, hits)

    print("Gate audit summary:")
    for line in _summary_lines(inventory, hits):
        print(line)

    if not args.print_only:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(markdown, encoding="utf-8")
        print(f"\nWrote {args.output}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
