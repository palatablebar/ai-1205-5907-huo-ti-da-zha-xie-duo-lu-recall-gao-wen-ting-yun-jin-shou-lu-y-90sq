"""Data contracts for live hairy crab search intent parsing."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class CrabQueryRequest:
    """Incoming search and fulfillment request for live crab gift boxes."""

    query_text: str
    dest_city: str
    requested_boxes: int = 1
    eval_time_utc: str = ""
    trace_id: str = ""

    def validate_basic(self) -> list[str]:
        """Return structural validation warnings without raising on degraded input."""
        issues: list[str] = []
        if not self.query_text or not self.query_text.strip():
            issues.append("EMPTY_QUERY_TEXT")
        if not self.dest_city or not self.dest_city.strip():
            issues.append("MISSING_DEST_CITY")
        if self.requested_boxes <= 0:
            issues.append("NON_POSITIVE_REQUESTED_BOXES")
        return issues


@dataclass(frozen=True)
class IntentAnomaly:
    """Structured anomaly marker emitted when query specifications are degraded."""

    code: str
    field_name: str
    raw_value: str
    detail: str

    def to_dict(self) -> dict[str, str]:
        """Serialize anomaly marker into JSON-friendly dictionary."""
        return {
            "code": self.code,
            "field_name": self.field_name,
            "raw_value": self.raw_value,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class CrabQueryIntent:
    """Parsed semantic intent and telemetry normalized for downstream recall."""

    trace_id: str
    raw_query: str
    normalized_tokens: tuple[str, ...]
    lake_preference: str | None
    male_liang: float | None
    female_liang: float | None
    box_count: int | None
    gift_tier: str | None
    dest_city: str
    requested_boxes: int
    eval_time_utc: str
    domain_signal_strength: float
    degraded: bool = False
    anomalies: tuple[IntentAnomaly, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Convert parsed intent to dictionary for ledger persistence and HTTP API."""
        return {
            "trace_id": self.trace_id,
            "raw_query": self.raw_query,
            "normalized_tokens": list(self.normalized_tokens),
            "lake_preference": self.lake_preference,
            "male_liang": self.male_liang,
            "female_liang": self.female_liang,
            "box_count": self.box_count,
            "gift_tier": self.gift_tier,
            "dest_city": self.dest_city,
            "requested_boxes": self.requested_boxes,
            "eval_time_utc": self.eval_time_utc,
            "domain_signal_strength": round(self.domain_signal_strength, 4),
            "degraded": self.degraded,
            "anomalies": [item.to_dict() for item in self.anomalies],
        }
