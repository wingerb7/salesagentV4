"""
Result types for external API calls in pipeline_v2.

These are thin value objects — no business logic, no side effects.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class SearchResult:
    """Result of a Lusha company search call."""
    request_id: str = ""
    companies: list[dict] = field(default_factory=list)
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error


@dataclass
class EnrichResult:
    """Result of a Lusha company enrich call.

    enriched is keyed by lusha company_id → raw enrich payload.
    """
    enriched: dict[str, dict] = field(default_factory=dict)
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error
