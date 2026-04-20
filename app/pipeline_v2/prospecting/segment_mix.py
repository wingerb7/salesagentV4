from __future__ import annotations

from config import ICP_SEGMENTS


def prioritize_candidates_by_segment_mix(
    candidates: list[dict],
    slot_limit: int,
    accepted_by_segment: dict,
) -> list[dict]:
    grouped: dict[str, list[dict]] = {segment: [] for segment in ICP_SEGMENTS}
    unknown_candidates: list[dict] = []
    for candidate in candidates:
        segment = candidate.get("icp_segment")
        if segment in ICP_SEGMENTS:
            grouped.setdefault(segment, []).append(candidate)
        else:
            unknown_candidates.append(candidate)

    for segment_candidates in grouped.values():
        segment_candidates.sort(key=lambda item: item.get("lookalike_score", 0), reverse=True)
    unknown_candidates.sort(key=lambda item: item.get("lookalike_score", 0), reverse=True)

    selected: list[dict] = []
    planned_counts = {
        segment: accepted_by_segment.get(segment, 0)
        for segment in ICP_SEGMENTS
    }

    while len(selected) < slot_limit:
        available_segments = [segment for segment, items in grouped.items() if items]
        if not available_segments:
            break

        future_total = sum(planned_counts.values()) + 1

        def _segment_priority(segment_key: str) -> tuple[float, int]:
            current = planned_counts.get(segment_key, 0)
            target = ICP_SEGMENTS[segment_key]["share"] * future_total
            deficit = target - current
            top_score = grouped[segment_key][0].get("lookalike_score", 0)
            return deficit, top_score

        chosen_segment = max(available_segments, key=_segment_priority)
        planned_counts[chosen_segment] = planned_counts.get(chosen_segment, 0) + 1
        selected.append(grouped[chosen_segment].pop(0))

    while len(selected) < slot_limit and unknown_candidates:
        selected.append(unknown_candidates.pop(0))

    return selected
