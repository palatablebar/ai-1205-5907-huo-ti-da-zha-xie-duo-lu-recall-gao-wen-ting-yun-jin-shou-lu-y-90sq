"""Unit tests for M5 crab_rank_fusion covering , , , and ."""

from __future__ import annotations

import math
import unittest

from crab_cold_recall.crab_intent_parser import CrabIntentParserService
from crab_cold_recall.crab_rank_fusion import CrabRankFusionService, FusionConfig
from crab_cold_recall.heatwave_embargo_gate.contracts import (
    BlockOrder,
    EmbargoEvaluation,
    GateBatchOutcome,
)
from crab_cold_recall.lake_origin_recall.contracts import (
    CrabPondProfile,
    LakeRecallBatch,
    LakeRecallCandidate,
)
from crab_cold_recall.weight_tier_recall.contracts import (
    WeightRecallBatch,
    WeightRecallCandidate,
    WeightSpecVector,
)


def _make_pond(pond_id: str, hist_clicks: int, hist_impr: int, hist_pos: int) -> CrabPondProfile:
    return CrabPondProfile(
        pond_id=pond_id,
        title=f"{pond_id} 阳澄湖 公4.0两 母3.0两 8只",
        lake_origin="阳澄湖",
        sub_area="东湖",
        male_liang=4.0,
        female_liang=3.0,
        box_count=8,
        gift_tier="尊享礼盒",
        cold_chain_grade=0.95,
        dissolved_oxygen_mg_l=7.0,
        water_temp_c=24.0,
        daily_quota_boxes=200,
        transit_hours_by_city={"上海": 6.0},
        hist_clicks=hist_clicks,
        hist_impressions=hist_impr,
        hist_pos=hist_pos,
        tags=("阳澄湖", "公4.0两"),
    )


class TestCrabRankFusion(unittest.TestCase):
    """Independent tests for Z-Score/RRF/IPS, max-shift Softmax, empty guard, and OOD energy."""

    def setUp(self) -> None:
        self.parser = CrabIntentParserService()
        self.fusion = CrabRankFusionService(FusionConfig())

    def test_max_shift_softmax_avoids_overflow_and_underflow(self) -> None:
        """Extreme positive/negative logits never trigger OverflowError or ZeroDivisionError."""
        huge_probs = self.fusion.stable_softmax([1200.0, 1199.0, 1198.0])
        self.assertEqual(len(huge_probs), 3)
        self.assertAlmostEqual(sum(huge_probs), 1.0, places=6)
        self.assertTrue(all(math.isfinite(p) and p > 0.0 for p in huge_probs))

        tiny_probs = self.fusion.stable_softmax([-1200.0, -1201.0, -1202.0])
        self.assertEqual(len(tiny_probs), 3)
        self.assertAlmostEqual(sum(tiny_probs), 1.0, places=6)
        self.assertAlmostEqual(huge_probs[0], tiny_probs[0], places=6)

    def test_empty_recall_guard_prevents_crash(self) -> None:
        """Empty recall set returns EMPTY_RECALL cleanly without ValueError."""
        intent = self.parser.parse_raw("阳澄湖 公4.0两 8只", "上海", eval_time_utc="2026-09-14T08:00:00Z")
        empty_lake = LakeRecallBatch(intent.trace_id, (), "hash-v1", 1, empty_reason="NO_MATCH")
        empty_vec = WeightRecallBatch(intent.trace_id, (), WeightSpecVector((0.0,) * 8, 0.0))
        empty_gate = GateBatchOutcome(
            trace_id=intent.trace_id,
            dest_city="上海",
            eval_time_utc=intent.eval_time_utc,
            config_hash="hash-v1",
            policy_revision=1,
            shippable_pond_ids=(),
            evaluations={},
            block_orders=(),
        )
        outcome = self.fusion.fuse(intent, empty_lake, empty_vec, empty_gate)
        self.assertEqual(outcome.status, "EMPTY_RECALL")
        self.assertFalse(outcome.ood_rejected)
        self.assertEqual(len(outcome.ranked_ponds), 0)
        self.assertEqual(len(outcome.probabilities), 0)

    def test_all_embargo_blocked_preserves_block_orders(self) -> None:
        """When every recalled pond is blocked by gate, return ALL_EMBARGO_BLOCKED."""
        pond = _make_pond("POND-CQ-1", 100, 500, 1)
        intent = self.parser.parse_raw("阳澄湖 公4.0两 8只", "重庆", eval_time_utc="2026-09-14T12:00:00Z")
        lake_batch = LakeRecallBatch(
            intent.trace_id,
            (LakeRecallCandidate(pond, 6.2, 1, ("阳澄湖",), "hash-v1", 1),),
            "hash-v1",
            1,
        )
        vec_batch = WeightRecallBatch(
            intent.trace_id,
            (WeightRecallCandidate(pond, 0.96, 0.0, 0.96, 1),),
            WeightSpecVector((0.8,) * 8, 2.2),
        )
        block = BlockOrder(
            block_order_id="blk-001",
            trace_id=intent.trace_id,
            pond_id=pond.pond_id,
            dest_city="重庆",
            winning_rule_id="P1_EXTREME_HEATWAVE",
            winning_priority=100,
            block_reason="OVERHEAT_EMBARGO",
            matched_rule_ids=("P1_EXTREME_HEATWAVE",),
            ambient_temp_c=39.2,
            dissolved_oxygen_mg_l=7.0,
            water_temp_c=24.0,
            transit_hours=28.0,
            config_hash="hash-v1",
            created_at_utc="2026-09-14T12:00:00Z",
        )
        gate_outcome = GateBatchOutcome(
            trace_id=intent.trace_id,
            dest_city="重庆",
            eval_time_utc=intent.eval_time_utc,
            config_hash="hash-v1",
            policy_revision=1,
            shippable_pond_ids=(),
            evaluations={
                pond.pond_id: EmbargoEvaluation(
                    pond.pond_id, "BLOCK", False, False, "P1_EXTREME_HEATWAVE", 100,
                    "OVERHEAT_EMBARGO", ("P1_EXTREME_HEATWAVE",), 28.0, 39.2, "hash-v1",
                )
            },
            block_orders=(block,),
        )
        outcome = self.fusion.fuse(intent, lake_batch, vec_batch, gate_outcome)
        self.assertEqual(outcome.status, "ALL_EMBARGO_BLOCKED")
        self.assertFalse(outcome.ood_rejected)
        self.assertEqual(len(outcome.block_orders), 1)

    def test_free_energy_ood_rejects_non_fresh_queries(self) -> None:
        """Non-fresh queries yield high free energy and trigger OOD_REJECTED."""
        id_energy = self.fusion.compute_free_energy([5.2, 4.8, 4.1])
        ood_energy = self.fusion.compute_free_energy([0.05, 0.02])
        self.assertLess(id_energy, -0.85)
        self.assertGreater(ood_energy, -0.85)

        intent = self.parser.parse_raw("机械键盘 青轴 RGB", "上海", eval_time_utc="2026-09-14T08:00:00Z")
        empty_lake = LakeRecallBatch(intent.trace_id, (), "hash-v1", 1)
        empty_vec = WeightRecallBatch(intent.trace_id, (), WeightSpecVector((0.0,) * 8, 0.0))
        empty_gate = GateBatchOutcome(
            intent.trace_id, "上海", intent.eval_time_utc, "hash-v1", 1, (), {}, ()
        )
        outcome = self.fusion.fuse(intent, empty_lake, empty_vec, empty_gate)
        self.assertTrue(outcome.ood_rejected)
        self.assertEqual(outcome.status, "OOD_REJECTED")

    def test_ips_debiasing_clips_propensity_and_rewards_lower_pos(self) -> None:
        """IPS upweights equal-CTR items at lower positions and clips extreme tail."""
        w_pos1 = self.fusion.ips_weight_for_position(1)
        w_pos8 = self.fusion.ips_weight_for_position(8)
        w_pos100 = self.fusion.ips_weight_for_position(100)
        self.assertAlmostEqual(w_pos1, 1.0, places=4)
        self.assertGreater(w_pos8, w_pos1)
        # min_propensity=0.20 caps max IPS weight at 5.0
        self.assertAlmostEqual(w_pos100, 5.0, places=4)

    def test_zscore_rrf_calibrates_heterogeneous_bm25_and_vec_scales(self) -> None:
        """Z-Score + RRF prevents unbounded BM25 scale from crushing cosine top hit."""
        pond_a = _make_pond("POND-BM25-HEAVY", hist_clicks=200, hist_impr=1000, hist_pos=1)
        pond_b = _make_pond("POND-BALANCED-POS6", hist_clicks=240, hist_impr=1000, hist_pos=6)

        intent = self.parser.parse_raw("阳澄湖 公4.0两 母3.0两 8只", "上海", eval_time_utc="2026-09-14T08:00:00Z")
        # pond_a has huge BM25 (18.0 vs 16.0) but poor cosine (0.50); pond_b has top cosine (0.99) + pos6 IPS
        lake_batch = LakeRecallBatch(
            intent.trace_id,
            (
                LakeRecallCandidate(pond_a, 18.0, 1, ("阳澄湖",), "hash-v1", 1),
                LakeRecallCandidate(pond_b, 16.0, 2, ("阳澄湖",), "hash-v1", 1),
            ),
            "hash-v1",
            1,
        )
        vec_batch = WeightRecallBatch(
            intent.trace_id,
            (
                WeightRecallCandidate(pond_b, 0.99, 0.0, 0.99, 1),
                WeightRecallCandidate(pond_a, 0.50, 1.0, 0.42, 2),
            ),
            WeightSpecVector((0.8,) * 8, 2.2),
        )
        gate_outcome = GateBatchOutcome(
            trace_id=intent.trace_id,
            dest_city="上海",
            eval_time_utc=intent.eval_time_utc,
            config_hash="hash-v1",
            policy_revision=1,
            shippable_pond_ids=("POND-BM25-HEAVY", "POND-BALANCED-POS6"),
            evaluations={
                "POND-BM25-HEAVY": EmbargoEvaluation(
                    "POND-BM25-HEAVY", "ALLOW", True, False, "NONE", 0, "CLEAR", (), 6.0, 27.5, "hash-v1"
                ),
                "POND-BALANCED-POS6": EmbargoEvaluation(
                    "POND-BALANCED-POS6", "ALLOW", True, False, "NONE", 0, "CLEAR", (), 6.0, 27.5, "hash-v1"
                ),
            },
            block_orders=(),
        )
        outcome = self.fusion.fuse(intent, lake_batch, vec_batch, gate_outcome)
        self.assertEqual(outcome.status, "SHIPPABLE")
        self.assertEqual(outcome.ranked_ponds[0].pond_id, "POND-BALANCED-POS6")
        self.assertAlmostEqual(sum(outcome.probabilities), 1.0, places=6)

    def test_gate_risk_flags_propagate_into_ranked_ponds_and_outcome(self) -> None:
        """M5 ranking items and M7-bound payload share the gate's risk flags (same口径)."""
        pond = _make_pond("POND-HEFEI-01", hist_clicks=100, hist_impr=500, hist_pos=1)
        intent = self.parser.parse_raw(
            "阳澄湖 公4.0两 8只", "合肥", eval_time_utc="2026-09-14T08:00:00Z"
        )
        lake_batch = LakeRecallBatch(
            intent.trace_id,
            (LakeRecallCandidate(pond, 6.2, 1, ("阳澄湖",), "hash-v2", 2),),
            "hash-v2",
            2,
        )
        vec_batch = WeightRecallBatch(
            intent.trace_id,
            (WeightRecallCandidate(pond, 0.96, 0.0, 0.96, 1),),
            WeightSpecVector((0.8,) * 8, 2.2),
        )
        gate_outcome = GateBatchOutcome(
            trace_id=intent.trace_id,
            dest_city="合肥",
            eval_time_utc=intent.eval_time_utc,
            config_hash="hash-v2",
            policy_revision=2,
            shippable_pond_ids=("POND-HEFEI-01",),
            evaluations={
                pond.pond_id: EmbargoEvaluation(
                    pond_id=pond.pond_id,
                    verdict="ALLOW_WITH_ICE_PACK",
                    shippable=True,
                    ice_pack_required=True,
                    winning_rule_id="P6_HEAT_ADVISORY_ICEPACK",
                    winning_priority=60,
                    block_reason="HEAT_ADVISORY_ICE_PACK",
                    matched_rule_ids=("P6_HEAT_ADVISORY_ICEPACK",),
                    transit_hours=12.0,
                    ambient_temp_c=34.5,
                    config_hash="hash-v2",
                    risk_flags=("HEAT_ADVISORY_ICE_PACK_RISK",),
                    is_new_city=False,
                    transit_data_available=True,
                    forecast_data_available=True,
                )
            },
            block_orders=(),
            city_risk_flags=("HEAT_ADVISORY_ICE_PACK_RISK",),
            is_new_city=False,
        )
        outcome = self.fusion.fuse(intent, lake_batch, vec_batch, gate_outcome)
        self.assertEqual(outcome.status, "SHIPPABLE")
        self.assertEqual(
            outcome.city_risk_flags, ("HEAT_ADVISORY_ICE_PACK_RISK",)
        )
        self.assertFalse(outcome.is_new_city)
        ranked = outcome.ranked_ponds[0]
        self.assertTrue(ranked.ice_pack_required)
        self.assertEqual(ranked.gate_verdict, "ALLOW_WITH_ICE_PACK")
        self.assertEqual(ranked.risk_flags, ("HEAT_ADVISORY_ICE_PACK_RISK",))
        # Serialized payload keeps the flags for ledger persistence.
        self.assertEqual(
            outcome.to_dict()["ranked_ponds"][0]["risk_flags"],
            ["HEAT_ADVISORY_ICE_PACK_RISK"],
        )


if __name__ == "__main__":
    unittest.main()
