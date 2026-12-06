"""Data contracts for WAL-backed embargo policy management and config_hash broadcast."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class InvalidEmbargoWindowError(ValueError):
    """Raised when a published heatwave window is invalid (inverted/duplicate/malformed).

    The WAL transaction is rolled back before this exception propagates, so the
    previous active revision, its config_hash, and every subscriber fingerprint
    remain untouched.
    """

    def __init__(self, reason: str, city: str = "", window_start_utc: str = "", window_end_utc: str = "") -> None:
        self.reason = reason
        self.city = city
        self.window_start_utc = window_start_utc
        self.window_end_utc = window_end_utc
        detail = f"{reason}: city={city or '?'}, start={window_start_utc or '?'}, end={window_end_utc or '?'}"
        super().__init__(detail)


@dataclass(frozen=True)
class EmbargoPolicySnapshot:
    """Versioned embargo policy record persisted in SQLite WAL."""

    revision: int
    config_hash: str
    status: str
    created_at_utc: str
    note: str
    payload: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        """Serialize policy snapshot into JSON-ready dictionary."""
        return {
            "revision": self.revision,
            "config_hash": self.config_hash,
            "status": self.status,
            "created_at_utc": self.created_at_utc,
            "note": self.note,
            "payload": self.payload,
        }


@dataclass(frozen=True)
class PolicyUpdateCommand:
    """Optimistic-locked update command for heatwave embargo cities and thresholds."""

    expected_revision: int
    add_embargo_cities: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    remove_embargo_cities: tuple[str, ...] = field(default_factory=tuple)
    city_temp_overrides: dict[str, float] = field(default_factory=dict)
    blocked_lakes: tuple[str, ...] | None = None
    heatwave_temp_c: float | None = None
    min_oxygen_mg_l: float | None = None
    dead_crab_claim_threshold: float | None = None
    circuit_open: bool | None = None
    note: str = "policy_update"


@dataclass(frozen=True)
class PolicyRollbackCommand:
    """Optimistic-locked rollback command restoring a historical policy revision."""

    expected_revision: int
    target_revision: int
    note: str = "manual_rollback"


@dataclass(frozen=True)
class PolicyBroadcastReceipt:
    """Confirmation that a new policy config_hash propagated to >=3 modules."""

    revision: int
    config_hash: str
    status: str
    subscriber_hashes: dict[str, str]
    snapshot_path: str

    def all_synchronized(self) -> bool:
        """Return True iff every registered subscriber holds the broadcast config_hash."""
        return bool(self.subscriber_hashes) and all(
            val == self.config_hash for val in self.subscriber_hashes.values()
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize broadcast receipt."""
        return {
            "revision": self.revision,
            "config_hash": self.config_hash,
            "status": self.status,
            "subscriber_hashes": dict(self.subscriber_hashes),
            "all_synchronized": self.all_synchronized(),
            "snapshot_path": self.snapshot_path,
        }


@dataclass(frozen=True)
class CircuitBreakerDecision:
    """Result of dead-crab claim threshold evaluation and optional breaker trip."""

    observed_claim_rate: float
    threshold: float
    tripped: bool
    receipt: PolicyBroadcastReceipt | None = None
