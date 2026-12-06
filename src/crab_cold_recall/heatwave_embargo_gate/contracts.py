"""Data contracts for heatwave embargo gate and block-order issuance."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class EmbargoRuleSpec:
    """Explicitly prioritized embargo evaluation rule."""

    rule_id: str
    priority: int
    verdict: str
    block_reason: str
    description: str = ""

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> EmbargoRuleSpec:
        """Create rule spec from policy JSON dictionary."""
        return cls(
            rule_id=str(raw["rule_id"]),
            priority=int(raw["priority"]),
            verdict=str(raw["verdict"]),
            block_reason=str(raw["block_reason"]),
            description=str(raw.get("description", "")),
        )


@dataclass(frozen=True)
class CityHeatwaveWindow:
    """Half-open UTC embargo interval [window_start_utc, window_end_utc)."""

    city: str
    window_start_utc: str
    window_end_utc: str
    forecast_temp_c: float
    reason_note: str = ""

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> CityHeatwaveWindow:
        """Construct CityHeatwaveWindow from policy configuration."""
        return cls(
            city=str(raw["city"]),
            window_start_utc=str(raw["window_start_utc"]),
            window_end_utc=str(raw["window_end_utc"]),
            forecast_temp_c=float(raw["forecast_temp_c"]),
            reason_note=str(raw.get("reason_note", "")),
        )


@dataclass(frozen=True)
class BlockOrder:
    """Structured fulfillment block order emitted for overheated or oxygen-starved ponds."""

    block_order_id: str
    trace_id: str
    pond_id: str
    dest_city: str
    winning_rule_id: str
    winning_priority: int
    block_reason: str
    matched_rule_ids: tuple[str, ...]
    ambient_temp_c: float
    dissolved_oxygen_mg_l: float
    water_temp_c: float
    transit_hours: float
    config_hash: str
    created_at_utc: str
    risk_flags: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize block order for ledger storage and API response."""
        return {
            "block_order_id": self.block_order_id,
            "trace_id": self.trace_id,
            "pond_id": self.pond_id,
            "dest_city": self.dest_city,
            "winning_rule_id": self.winning_rule_id,
            "winning_priority": self.winning_priority,
            "block_reason": self.block_reason,
            "matched_rule_ids": list(self.matched_rule_ids),
            "ambient_temp_c": round(self.ambient_temp_c, 2),
            "dissolved_oxygen_mg_l": round(self.dissolved_oxygen_mg_l, 2),
            "water_temp_c": round(self.water_temp_c, 2),
            "transit_hours": round(self.transit_hours, 2),
            "config_hash": self.config_hash,
            "created_at_utc": self.created_at_utc,
            "risk_flags": list(self.risk_flags),
        }


@dataclass(frozen=True)
class EmbargoEvaluation:
    """Per-pond gate verdict after deterministic priority arbitration."""

    pond_id: str
    verdict: str
    shippable: bool
    ice_pack_required: bool
    winning_rule_id: str
    winning_priority: int
    block_reason: str
    matched_rule_ids: tuple[str, ...]
    transit_hours: float
    ambient_temp_c: float
    config_hash: str
    risk_flags: tuple[str, ...] = field(default_factory=tuple)
    is_new_city: bool = False
    transit_data_available: bool = True
    forecast_data_available: bool = True


@dataclass(frozen=True)
class GateBatchOutcome:
    """Aggregated embargo evaluation across all recalled candidate ponds."""

    trace_id: str
    dest_city: str
    eval_time_utc: str
    config_hash: str
    policy_revision: int
    shippable_pond_ids: tuple[str, ...]
    evaluations: dict[str, EmbargoEvaluation]
    block_orders: tuple[BlockOrder, ...]
    hash_mismatch_detected: bool = False
    warnings: tuple[str, ...] = field(default_factory=tuple)
    city_risk_flags: tuple[str, ...] = field(default_factory=tuple)
    is_new_city: bool = False
