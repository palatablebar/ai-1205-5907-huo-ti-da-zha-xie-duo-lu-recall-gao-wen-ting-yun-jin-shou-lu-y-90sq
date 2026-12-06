"""Data contracts for persistent recall journal and embargo block-order ledger."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class RecallLedgerRecord:
    """Persisted audit entry for a single crab recall and embargo evaluation."""

    trace_id: str
    query_text: str
    dest_city: str
    config_hash: str
    policy_revision: int
    fusion_status: str
    shippable_count: int
    blocked_count: int
    free_energy: float
    payload: dict[str, Any]
    created_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize ledger entry into JSON-compatible dictionary."""
        return {
            "trace_id": self.trace_id,
            "query_text": self.query_text,
            "dest_city": self.dest_city,
            "config_hash": self.config_hash,
            "policy_revision": self.policy_revision,
            "fusion_status": self.fusion_status,
            "shippable_count": self.shippable_count,
            "blocked_count": self.blocked_count,
            "free_energy": round(self.free_energy, 6),
            "payload": self.payload,
            "created_at_utc": self.created_at_utc,
        }


@dataclass(frozen=True)
class PolicySyncAudit:
    """Recorded policy hash synchronization event in SQLite WAL."""

    subscriber_name: str
    revision: int
    config_hash: str
    synced_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize policy sync event."""
        return {
            "subscriber_name": self.subscriber_name,
            "revision": self.revision,
            "config_hash": self.config_hash,
            "synced_at_utc": self.synced_at_utc,
        }


@dataclass(frozen=True)
class LedgerExportReport:
    """Metadata emitted after atomic JSON snapshot export of the recall ledger."""

    snapshot_path: str
    entry_count: int
    block_order_count: int
    bound_config_hash: str
    bound_revision: int
    exported_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize snapshot export report."""
        return {
            "snapshot_path": self.snapshot_path,
            "entry_count": self.entry_count,
            "block_order_count": self.block_order_count,
            "bound_config_hash": self.bound_config_hash,
            "bound_revision": self.bound_revision,
            "exported_at_utc": self.exported_at_utc,
        }
