"""Unit tests for M7 crab_recall_ledger persistence and atomic JSON export."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from crab_cold_recall.core.crab_wal_db import CrabWalDatabase
from crab_cold_recall.crab_intent_parser import CrabIntentParserService
from crab_cold_recall.crab_rank_fusion.contracts import FusedPondItem, FusionOutcome
from crab_cold_recall.crab_recall_ledger import CrabRecallLedgerService
from crab_cold_recall.heatwave_embargo_gate.contracts import BlockOrder


def _build_sample_outcome(trace_id: str, config_hash: str, rev: int) -> FusionOutcome:
    item = FusedPondItem(
        pond_id="YCH-EAST-01",
        title="阳澄湖东湖核心围网 公4.0两母3.0两 8只中秋礼盒",
        lake_origin="阳澄湖",
        male_liang=4.0,
        female_liang=3.0,
        box_count=8,
        raw_bm25=7.5,
        raw_vec_score=0.98,
        zscore_bm25=1.1,
        zscore_vec=1.2,
        rrf_score=0.032,
        ips_weight=1.0,
        ips_debiased_ctr=0.28,
        fused_logit=1.72,
        selection_probability=1.0,
        rank=1,
        ice_pack_required=False,
        gate_verdict="ALLOW",
        config_hash=config_hash,
    )
    block = BlockOrder(
        block_order_id=f"blk-{trace_id}",
        trace_id=trace_id,
        pond_id="XH-LOWOX-07",
        dest_city="上海",
        winning_rule_id="P2_OXYGEN_DEFICIT",
        winning_priority=90,
        block_reason="OXYGEN_STARVATION_BLOCK",
        matched_rule_ids=("P2_OXYGEN_DEFICIT",),
        ambient_temp_c=27.5,
        dissolved_oxygen_mg_l=3.9,
        water_temp_c=27.8,
        transit_hours=12.0,
        config_hash=config_hash,
        created_at_utc="2026-09-14T08:00:00Z",
        risk_flags=("NEW_CITY_DEFAULT_PROFILE",),
    )
    return FusionOutcome(
        trace_id=trace_id,
        status="SHIPPABLE",
        ood_rejected=False,
        free_energy=-6.2,
        config_hash=config_hash,
        policy_revision=rev,
        ranked_ponds=(item,),
        probabilities=(1.0,),
        block_orders=(block,),
        city_risk_flags=("NEW_CITY_DEFAULT_PROFILE",),
        is_new_city=True,
    )


class TestCrabRecallLedger(unittest.TestCase):
    """Independent tests for SQLite WAL recall journal and atomic JSON snapshots."""

    def setUp(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp_dir.name)
        self.db = CrabWalDatabase(self.tmp_path / "ledger_test.db")
        self.parser = CrabIntentParserService()
        self.ledger = CrabRecallLedgerService(db=self.db)
        self.ledger.apply_policy_version(revision=1, config_hash="ledger-hash-r1")

    def tearDown(self) -> None:
        self._tmp_dir.cleanup()

    def test_record_and_query_recent_entries(self) -> None:
        intent = self.parser.parse_raw(
            "阳澄湖 公4.0两 8只",
            "上海",
            eval_time_utc="2026-09-14T08:00:00Z",
            trace_id="trace-ledger-01",
        )
        outcome = _build_sample_outcome("trace-ledger-01", "ledger-hash-r1", 1)
        rec = self.ledger.record_outcome(intent, outcome, strict_hash_check=True)
        self.assertEqual(rec.trace_id, "trace-ledger-01")
        recent = self.ledger.list_recent(limit=10)
        self.assertEqual(len(recent), 1)
        self.assertEqual(recent[0].config_hash, "ledger-hash-r1")
        self.assertEqual(recent[0].shippable_count, 1)
        self.assertEqual(recent[0].blocked_count, 1)

    def test_block_orders_persisted_and_queryable(self) -> None:
        intent = self.parser.parse_raw("阳澄湖 公4.0两 8只", "上海", trace_id="trace-blk-02")
        outcome = _build_sample_outcome("trace-blk-02", "ledger-hash-r1", 1)
        self.ledger.record_outcome(intent, outcome)
        blocks = self.ledger.list_block_orders(limit=10)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["pond_id"], "XH-LOWOX-07")
        self.assertEqual(blocks[0]["block_reason"], "OXYGEN_STARVATION_BLOCK")

    def test_block_order_risk_flags_persisted_with_same_semantics_as_gate(self) -> None:
        """Ledger block orders carry the identical risk_flags the gate emitted."""
        intent = self.parser.parse_raw("阳澄湖 公4.0两 8只", "兰州", trace_id="trace-risk-06")
        outcome = _build_sample_outcome("trace-risk-06", "ledger-hash-r1", 1)
        self.ledger.record_outcome(intent, outcome)
        blocks = self.ledger.list_block_orders(limit=10)
        self.assertEqual(blocks[0]["risk_flags"], ["NEW_CITY_DEFAULT_PROFILE"])
        # The full outcome payload (ranked + block orders + city flags) is stored as JSON.
        record = self.ledger.list_recent(limit=1)[0]
        stored_outcome = record.payload["outcome"]
        self.assertTrue(stored_outcome["is_new_city"])
        self.assertEqual(
            stored_outcome["city_risk_flags"], ["NEW_CITY_DEFAULT_PROFILE"]
        )
        self.assertEqual(
            stored_outcome["block_orders"][0]["risk_flags"],
            ["NEW_CITY_DEFAULT_PROFILE"],
        )

    def test_policy_sync_audit_recorded_in_wal(self) -> None:
        self.ledger.apply_policy_version(revision=2, config_hash="ledger-hash-r2")
        events = self.ledger.list_policy_sync_events(limit=10)
        self.assertGreaterEqual(len(events), 2)
        self.assertEqual(events[0].config_hash, "ledger-hash-r2")
        self.assertEqual(events[0].revision, 2)

    def test_strict_hash_check_rejects_stale_outcome(self) -> None:
        intent = self.parser.parse_raw("阳澄湖 8只", "上海", trace_id="trace-stale-03")
        stale_outcome = _build_sample_outcome("trace-stale-03", "outdated-hash-00", 0)
        with self.assertRaises(ValueError) as ctx:
            self.ledger.record_outcome(intent, stale_outcome, strict_hash_check=True)
        self.assertIn("POLICY_HASH_MISMATCH", str(ctx.exception))

    def test_atomic_json_snapshot_export_writes_valid_payload(self) -> None:
        intent = self.parser.parse_raw("阳澄湖 8只", "上海", trace_id="trace-snap-04")
        outcome = _build_sample_outcome("trace-snap-04", "ledger-hash-r1", 1)
        self.ledger.record_outcome(intent, outcome)
        snap_file = self.tmp_path / "exports" / "ledger_snapshot.json"
        report = self.ledger.export_snapshot(snap_file)
        self.assertTrue(snap_file.is_file())
        self.assertEqual(report.entry_count, 1)
        self.assertEqual(report.block_order_count, 1)
        parsed = json.loads(snap_file.read_text(encoding="utf-8"))
        self.assertEqual(parsed["bound_config_hash"], "ledger-hash-r1")
        self.assertEqual(len(parsed["entries"]), 1)

    def test_non_strict_recording_allows_backfill_entries(self) -> None:
        intent = self.parser.parse_raw("固城湖 8只", "南京", trace_id="trace-backfill-05")
        outcome = _build_sample_outcome("trace-backfill-05", "legacy-hash", 0)
        rec = self.ledger.record_outcome(intent, outcome, strict_hash_check=False)
        self.assertEqual(rec.config_hash, "legacy-hash")


if __name__ == "__main__":
    unittest.main()
