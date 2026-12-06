"""Unit tests for M6 embargo_policy_store covering  and ."""

from __future__ import annotations

import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from crab_cold_recall.core.crab_wal_db import CrabWalDatabase, OptimisticLockConflictError
from crab_cold_recall.crab_recall_ledger import CrabRecallLedgerService
from crab_cold_recall.embargo_policy_store import (
    EmbargoPolicyService,
    InvalidEmbargoWindowError,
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

    def test_same_city_second_window_coexists_without_losing_first(self) -> None:
        """Adding a second heatwave window for a city keeps both windows in the revision."""
        chongqing_windows_before = [
            w for w in self.initial_policy["embargo_cities"] if w["city"] == "重庆"
        ]
        self.assertEqual(len(chongqing_windows_before), 1)
        receipt = self.policy_service.update_embargo_policy(
            PolicyUpdateCommand(
                expected_revision=1,
                add_embargo_cities=(
                    {
                        "city": "重庆",
                        "window_start_utc": "2026-09-20T00:00:00Z",
                        "window_end_utc": "2026-09-22T00:00:00Z",
                        "forecast_temp_c": 38.6,
                        "reason_note": "二次秋老虎追加停运窗",
                    },
                ),
                note="chongqing_second_heatwave_window",
            )
        )
        self.assertEqual(receipt.revision, 2)
        active = self.policy_service.get_active_policy()
        chongqing_windows = [
            w for w in active.payload["embargo_cities"] if w["city"] == "重庆"
        ]
        self.assertEqual(len(chongqing_windows), 2)
        starts = sorted(w["window_start_utc"] for w in chongqing_windows)
        self.assertEqual(
            starts,
            ["2026-09-12T04:00:00Z", "2026-09-20T00:00:00Z"],
        )
        # Both windows enter the version fingerprint, so the hash changed.
        self.assertNotEqual(receipt.config_hash, self.init_receipt.config_hash)
        # Gate subscriber received the payload with both windows.
        gate_policy = self.embargo_gate.get_active_policy()
        self.assertEqual(
            len([w for w in gate_policy["embargo_cities"] if w["city"] == "重庆"]),
            2,
        )

    def test_inverted_window_rejects_whole_publish_and_preserves_old_revision(self) -> None:
        """An inverted (end <= start) window rolls back; old revision + hashes survive."""
        old_revision = self.policy_service.get_active_policy().revision
        old_gate_hash = self.embargo_gate.bound_config_hash
        old_ledger_hash = self.ledger.bound_config_hash
        with self.assertRaises(InvalidEmbargoWindowError) as ctx:
            self.policy_service.update_embargo_policy(
                PolicyUpdateCommand(
                    expected_revision=1,
                    add_embargo_cities=(
                        {
                            "city": "西安",
                            "window_start_utc": "2026-09-25T00:00:00Z",
                            "window_end_utc": "2026-09-24T00:00:00Z",
                            "forecast_temp_c": 38.0,
                            "reason_note": "倒置窗非法发布",
                        },
                    ),
                    note="inverted_window_probe",
                )
            )
        self.assertIn("inverted", ctx.exception.reason)
        active = self.policy_service.get_active_policy()
        self.assertEqual(active.revision, old_revision)
        self.assertEqual(active.config_hash, self.init_receipt.config_hash)
        # Subscriber fingerprints untouched because broadcast never ran.
        self.assertEqual(self.embargo_gate.bound_config_hash, old_gate_hash)
        self.assertEqual(self.ledger.bound_config_hash, old_ledger_hash)
        # The invalid city never entered the policy payload.
        self.assertNotIn("西安", [w["city"] for w in active.payload["embargo_cities"]])
        # Snapshot file still describes the old revision.
        snapshot = json.loads(
            Path(self.init_receipt.snapshot_path).read_text(encoding="utf-8")
        )
        self.assertEqual(snapshot["revision"], old_revision)

    def test_duplicate_same_interval_window_is_rejected(self) -> None:
        """Republishing an identical (city, start, end) window is rejected, not overwritten."""
        with self.assertRaises(InvalidEmbargoWindowError):
            self.policy_service.update_embargo_policy(
                PolicyUpdateCommand(
                    expected_revision=1,
                    add_embargo_cities=(
                        {
                            "city": "武汉",
                            "window_start_utc": "2026-09-13T00:00:00Z",
                            "window_end_utc": "2026-09-16T12:00:00Z",
                            "forecast_temp_c": 39.9,
                            "reason_note": "重复窗尝试覆盖",
                        },
                    ),
                    note="duplicate_window_probe",
                )
            )
        self.assertEqual(self.policy_service.get_active_policy().revision, 1)

    def test_remove_embargo_city_drops_all_of_its_coexisting_windows(self) -> None:
        """Removing a city removes every window of that city; other cities stay intact."""
        self.policy_service.update_embargo_policy(
            PolicyUpdateCommand(
                expected_revision=1,
                add_embargo_cities=(
                    {
                        "city": "重庆",
                        "window_start_utc": "2026-09-20T00:00:00Z",
                        "window_end_utc": "2026-09-22T00:00:00Z",
                        "forecast_temp_c": 38.6,
                        "reason_note": "追加窗",
                    },
                ),
                note="add_second_cq_window",
            )
        )
        receipt = self.policy_service.update_embargo_policy(
            PolicyUpdateCommand(
                expected_revision=2,
                remove_embargo_cities=("重庆",),
                note="lift_chongqing_embargo",
            )
        )
        self.assertEqual(receipt.revision, 3)
        cities = [w["city"] for w in self.policy_service.get_active_policy().payload["embargo_cities"]]
        self.assertNotIn("重庆", cities)
        self.assertIn("吐鲁番", cities)
        self.assertIn("武汉", cities)

    def test_every_coexisting_window_changes_config_hash_fingerprint(self) -> None:
        """Each additional window is folded into the deterministic config hash."""
        from crab_cold_recall.embargo_policy_store.policy_wal_store import (
            compute_policy_config_hash,
        )

        payload = deepcopy(self.initial_policy)
        hash_one = compute_policy_config_hash(1, payload)
        payload_with_extra = deepcopy(payload)
        payload_with_extra["embargo_cities"].append(
            {
                "city": "重庆",
                "window_start_utc": "2026-09-20T00:00:00Z",
                "window_end_utc": "2026-09-22T00:00:00Z",
                "forecast_temp_c": 38.6,
                "reason_note": "追加窗",
            }
        )
        hash_two = compute_policy_config_hash(2, payload_with_extra)
        self.assertNotEqual(hash_one, hash_two)
        # Hash is deterministic for identical payloads.
        self.assertEqual(
            hash_two,
            compute_policy_config_hash(2, deepcopy(payload_with_extra)),
        )


if __name__ == "__main__":
    unittest.main()
