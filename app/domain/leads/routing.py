from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RoutingDecision:
    new_status: str
    route_reason: str
    is_tier_1: bool
    auto_send_eligible: bool


def route_priority_score(
    *,
    priority_score: int,
    signal_type: str,
    tier_1_threshold: int,
    auto_send_threshold: int,
) -> RoutingDecision:
    """
    Route a lead based on signal tier and final priority score.

    Decision boundaries:
    - Tier 1 signals require `priority_score >= tier_1_threshold`
    - Tier 2/3 signals always proceed to `signal_ready`
    """
    is_tier_1 = signal_type not in ["icp_match", "website_observation", "no_signal_fallback"]
    auto_send_eligible = auto_send_threshold > 0 and priority_score >= auto_send_threshold

    if is_tier_1 and priority_score < tier_1_threshold:
        return RoutingDecision(
            new_status="dormant",
            route_reason=f"tier1_below_threshold_{tier_1_threshold}",
            is_tier_1=True,
            auto_send_eligible=auto_send_eligible,
        )

    if is_tier_1:
        return RoutingDecision(
            new_status="signal_ready",
            route_reason=f"tier1_meets_threshold_{tier_1_threshold}",
            is_tier_1=True,
            auto_send_eligible=auto_send_eligible,
        )

    return RoutingDecision(
        new_status="signal_ready",
        route_reason="tier2_or_tier3_always_signal_ready",
        is_tier_1=False,
        auto_send_eligible=auto_send_eligible,
    )
