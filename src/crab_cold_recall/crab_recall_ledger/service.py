"""Service facade for M7 persistent recall ledger and atomic snapshot export."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from crab_cold_recall.core.crab_wal_db import CrabWalDatabase
from crab_cold_recall.crab_intent_parser.contracts import CrabQueryIntent
from crab_cold_recall.crab_rank_fusion.contracts import FusionOutcome
from crab_cold_recall.crab_recall_ledger.contracts import (
    LedgerExportReport,
    PolicySyncAudit,
    RecallLedgerRecord,
)
from crab_cold_recall.crab_recall_ledger.recall_journal import RecallJournalStore


class CrabRecallLedgerService:
    """Persists recall outcomes and block orders bound to embargo config_hash."""

    subscriber_name = "crab_recall_ledger"

    def __init__(
        self,
        db: CrabWalDatabase,
        initial_revision: int = 1,
        initial_config_hash: str = "bootstrap-pending",
    ) -> None:
        self._journal = RecallJournalStore(db)
        self._policy_revision = initial_revision
        self._config_hash = initial_config_hash

    @property
    def bound_config_hash(self) -> str:
        """Return currently bound embargo policy config_hash."""
        return self._config_hash

    @property
    def policy_revision(self) -> int:
        """Return currently bound embargo policy revision."""
        return self._policy_revision

    def apply_policy_version(self, revision: int, config_hash: str) -> PolicySyncAudit:
        """Update bound config_hash and record WAL policy-sync audit event."""
        self._policy_revision = revision
        self._config_hash = config_hash
        return self._journal.record_policy_sync(
            subscriber_name=self.subscriber_name,
            revision=revision,
            config_hash=config_hash,
        )

    def record_outcome(
        self,
        intent: CrabQueryIntent,
        outcome: FusionOutcome,
        strict_hash_check: bool = False,
    ) -> RecallLedgerRecord:
        """Write recall outcome and block orders to SQLite WAL ledger."""
        if (
            strict_hash_check
            and self._config_hash != "bootstrap-pending"
            and outcome.config_hash != self._config_hash
        ):
            raise ValueError(
                f"POLICY_HASH_MISMATCH: outcome={outcome.config_hash}, ledger={self._config_hash}"
            )
        return self._journal.write_outcome(intent=intent, outcome=outcome)

    def list_recent(self, limit: int = 20) -> list[RecallLedgerRecord]:
        """Return most recent persisted recall records."""
        return self._journal.fetch_recent_entries(limit=limit)

    def list_block_orders(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return most recent persisted heatwave/oxygen block orders."""
        return self._journal.fetch_recent_block_orders(limit=limit)

    def list_policy_sync_events(self, limit: int = 30) -> list[PolicySyncAudit]:
        """Return policy hash propagation audit history."""
        return self._journal.fetch_policy_sync_events(limit=limit)

    def export_snapshot(self, snapshot_path: str | Path, limit: int = 200) -> LedgerExportReport:
        """Atomically export ledger snapshot JSON via tempfile + os.replace."""
        return self._journal.export_atomic_snapshot(
            snapshot_path=snapshot_path,
            bound_config_hash=self._config_hash,
            bound_revision=self._policy_revision,
            limit=limit,
        )
