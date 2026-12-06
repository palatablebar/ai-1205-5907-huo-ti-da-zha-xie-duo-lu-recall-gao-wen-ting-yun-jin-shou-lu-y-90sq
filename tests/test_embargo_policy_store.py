"""Unit tests for M6 embargo_policy_store covering  and ."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from crab_cold_recall.core.crab_wal_db import CrabWalDatabase, OptimisticLockConflictError
from crab_cold_recall.crab_recall_ledger import CrabRecallLedgerService
from crab_cold_recall.embargo_policy_store import (
    EmbargoPolicyService,
    PolicyRollbackCommand,
    PolicyUpdateCommand,
)
from crab_cold_recall.heatwave_embargo_gate import HeatwaveEmbargoGateService
from crab_cold_recall.lake_origin_recall import LakeOriginRecallService

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _load_initial_policy() -> dict:
    return json.loads(
        (PROJECT_ROOT / "configs" / "crab_embargo_policies.json").read_text(encoding="utf-8")
    )


class TestEmbargoPolicyStore(unittest.TestCase):
    """Independent SQLite WAL BEGIN IMMEDIATE optimistic locking and broadcast tests."""

    def setUp(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp_dir.name)
        self.db = CrabWalDatabase(self.tmp_path / "policy_test.db")
        self.lake_recall = LakeOriginRecallService()
        self.embargo_gate = HeatwaveEmbargoGateService()
        self.ledger = CrabRecallLedgerService(self.db)
        self.policy_service = EmbargoPolicyService(
            db=self.db,
            lake_recall=self.lake_recall,
            embargo_gate=self.embargo_gate,
            recall_ledger=self.ledger,
            snapshot_path=self.tmp_path / "policy_snapshot.json",
        )
        self.initial_policy = _load_initial_policy()
        self.init_receipt = self.policy_service.bootstrap(self.initial_policy)

    def tearDown(self) -> None:
        self._tmp_dir.cleanup()

    def test_wal_journal_mode_enabled_on_sqlite_db(self) -> None:
        self.assertEqual(self.db.journal_mode(), "wal")

    def test_optimistic_lock_update_succeeds_and_increments_revision(self) -> None:
        """Matching expected_revision updates policy inside BEGIN IMMEDIATE WAL tx."""
        receipt = self.policy_service.update_embargo_policy(
            PolicyUpdateCommand(
                expected_revision=1,
                city_temp_overrides={"南京": 38.2},
                dead_crab_claim_threshold=0.025,
                note="nanjing_heatwave_alert",
            )
        )
        self.assertEqual(receipt.revision, 2)
        self.assertNotEqual(receipt.config_hash, self.init_receipt.config_hash)
        active = self.policy_service.get_active_policy()
        self.assertEqual(active.revision, 2)
        self.assertEqual(active.payload["city_ambient_temps_c"]["南京"], 38.2)
        self.assertEqual(active.payload["dead_crab_claim_threshold"], 0.025)

    def test_stale_expected_revision_raises_optimistic_lock_conflict(self) -> None:
        """Stale expected_revision raises OptimisticLockConflictError without mutating state."""
        self.policy_service.update_embargo_policy(
            PolicyUpdateCommand(expected_revision=1, heatwave_temp_c=36.5, note="rev2")
        )
        with self.assertRaises(OptimisticLockConflictError) as ctx:
            self.policy_service.update_embargo_policy(
                PolicyUpdateCommand(expected_revision=1, heatwave_temp_c=35.0, note="stale_rev1")
            )
        self.assertEqual(ctx.exception.expected_revision, 1)
        self.assertEqual(ctx.exception.actual_revision, 2)
        self.assertEqual(self.policy_service.get_active_policy().revision, 2)

    def test_broadcasts_config_hash_to_all_three_subscribers(self) -> None:
        """Publish & rollback propagate identical config_hash to M2, M4, and M7."""
        receipt = self.policy_service.update_embargo_policy(
            PolicyUpdateCommand(
                expected_revision=1,
                blocked_lakes=("高邮湖",),
                note="suspend_gaoyou_lake",
            )
        )
        self.assertTrue(receipt.all_synchronized())
        self.assertEqual(self.lake_recall.get_policy_binding().config_hash, receipt.config_hash)
        self.assertEqual(self.embargo_gate.bound_config_hash, receipt.config_hash)
        self.assertEqual(self.ledger.bound_config_hash, receipt.config_hash)
        self.assertEqual(self.lake_recall.get_policy_binding().blocked_lakes, ("高邮湖",))

    def test_rollback_restores_previous_policy_under_optimistic_lock(self) -> None:
        """Rollback restores revision 1 thresholds and broadcasts new revision hash."""
        self.policy_service.update_embargo_policy(
            PolicyUpdateCommand(expected_revision=1, heatwave_temp_c=34.0, note="tighten")
        )
        rb_receipt = self.policy_service.rollback_embargo_policy(
            PolicyRollbackCommand(expected_revision=2, target_revision=1, note="revert_tighten")
        )
        self.assertEqual(rb_receipt.revision, 3)
        self.assertEqual(rb_receipt.status, "ROLLED_BACK")
        self.assertTrue(rb_receipt.all_synchronized())
        active = self.policy_service.get_active_policy()
        self.assertEqual(active.payload["heatwave_temp_c"], 37.0)

    def test_circuit_breaker_trips_when_dead_crab_claim_exceeds_threshold(self) -> None:
        decision = self.policy_service.evaluate_dead_crab_circuit_breaker(
            observed_claim_rate=0.048,
            expected_revision=1,
        )
        self.assertTrue(decision.tripped)
        self.assertIsNotNone(decision.receipt)
        assert decision.receipt is not None
        self.assertTrue(decision.receipt.all_synchronized())
        self.assertTrue(self.policy_service.get_active_policy().payload["circuit_open"])
        self.assertTrue(Path(decision.receipt.snapshot_path).is_file())


if __name__ == "__main__":
    unittest.main()
