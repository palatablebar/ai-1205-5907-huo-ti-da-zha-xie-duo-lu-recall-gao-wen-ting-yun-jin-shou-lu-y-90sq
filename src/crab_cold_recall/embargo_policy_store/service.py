"""Service facade for M6 WAL policy store and cross-module config_hash broadcast."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from crab_cold_recall.core.crab_wal_db import CrabWalDatabase
from crab_cold_recall.crab_recall_ledger.service import CrabRecallLedgerService
from crab_cold_recall.embargo_policy_store.contracts import (
    CircuitBreakerDecision,
    EmbargoPolicySnapshot,
    PolicyBroadcastReceipt,
    PolicyRollbackCommand,
    PolicyUpdateCommand,
)
from crab_cold_recall.embargo_policy_store.policy_wal_store import PolicyWalStore
from crab_cold_recall.heatwave_embargo_gate.service import HeatwaveEmbargoGateService
from crab_cold_recall.lake_origin_recall.service import LakeOriginRecallService


class EmbargoPolicyService:
    """Coordinates WAL policy versions and propagates config_hash across M2, M4, M7."""

    def __init__(
        self,
        db: CrabWalDatabase,
        lake_recall: LakeOriginRecallService,
        embargo_gate: HeatwaveEmbargoGateService,
        recall_ledger: CrabRecallLedgerService,
        snapshot_path: str | Path | None = None,
    ) -> None:
        self._store = PolicyWalStore(db=db, snapshot_path=snapshot_path)
        self._lake_recall = lake_recall
        self._embargo_gate = embargo_gate
        self._recall_ledger = recall_ledger

    def bootstrap(self, initial_policy: dict[str, Any]) -> PolicyBroadcastReceipt:
        """Initialize WAL revision 1 and broadcast initial config_hash to subscribers."""
        snapshot = self._store.bootstrap(initial_policy)
        return self._broadcast(snapshot)

    def get_active_policy(self) -> EmbargoPolicySnapshot:
        """Return currently active WAL policy snapshot."""
        return self._store.get_active()

    def list_policy_history(self, limit: int = 20) -> list[EmbargoPolicySnapshot]:
        """Return historical embargo policy revisions."""
        return self._store.list_history(limit=limit)

    def update_embargo_policy(self, cmd: PolicyUpdateCommand) -> PolicyBroadcastReceipt:
        """Update embargo cities/thresholds under optimistic lock and broadcast config_hash."""
        snapshot = self._store.update_policy(cmd)
        return self._broadcast(snapshot)

    def rollback_embargo_policy(self, cmd: PolicyRollbackCommand) -> PolicyBroadcastReceipt:
        """Rollback policy revision under optimistic lock and broadcast restored config_hash."""
        snapshot = self._store.rollback_policy(cmd)
        return self._broadcast(snapshot)

    def evaluate_dead_crab_circuit_breaker(
        self,
        observed_claim_rate: float,
        expected_revision: int,
        note: str = "dead_crab_claim_spike_breaker",
    ) -> CircuitBreakerDecision:
        """Trip global circuit breaker if dead-crab claim rate exceeds threshold."""
        active = self._store.get_active()
        threshold = float(active.payload.get("dead_crab_claim_threshold", 0.035))
        if observed_claim_rate < threshold:
            return CircuitBreakerDecision(
                observed_claim_rate=observed_claim_rate,
                threshold=threshold,
                tripped=False,
                receipt=None,
            )

        cmd = PolicyUpdateCommand(
            expected_revision=expected_revision,
            circuit_open=True,
            note=f"{note}:claim_rate={observed_claim_rate:.4f}>={threshold:.4f}",
        )
        receipt = self.update_embargo_policy(cmd)
        return CircuitBreakerDecision(
            observed_claim_rate=observed_claim_rate,
            threshold=threshold,
            tripped=True,
            receipt=receipt,
        )

    def _broadcast(self, snapshot: EmbargoPolicySnapshot) -> PolicyBroadcastReceipt:
        """Propagate revision and config_hash to M2, M4, and M7."""
        blocked_lakes = tuple(snapshot.payload.get("blocked_lakes", ()))
        circuit_open = bool(snapshot.payload.get("circuit_open", False))

        lake_state = self._lake_recall.apply_policy_version(
            revision=snapshot.revision,
            config_hash=snapshot.config_hash,
            blocked_lakes=blocked_lakes,
            circuit_open=circuit_open,
        )
        gate_hash = self._embargo_gate.apply_policy_version(
            revision=snapshot.revision,
            config_hash=snapshot.config_hash,
            policy_payload=snapshot.payload,
        )
        ledger_audit = self._recall_ledger.apply_policy_version(
            revision=snapshot.revision,
            config_hash=snapshot.config_hash,
        )

        subscriber_hashes = {
            self._lake_recall.subscriber_name: lake_state.config_hash,
            self._embargo_gate.subscriber_name: gate_hash,
            self._recall_ledger.subscriber_name: ledger_audit.config_hash,
        }
        return PolicyBroadcastReceipt(
            revision=snapshot.revision,
            config_hash=snapshot.config_hash,
            status=snapshot.status,
            subscriber_hashes=subscriber_hashes,
            snapshot_path=str(self._store.snapshot_path),
        )
