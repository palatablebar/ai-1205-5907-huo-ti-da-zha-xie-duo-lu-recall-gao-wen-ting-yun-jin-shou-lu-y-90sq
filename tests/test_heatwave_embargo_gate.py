"""Unit tests for M4 heatwave_embargo_gate covering  and ."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from crab_cold_recall.crab_intent_parser import CrabIntentParserService
from crab_cold_recall.heatwave_embargo_gate import HeatwaveEmbargoGateService
from crab_cold_recall.lake_origin_recall import CrabPondProfile, LakeRecallBatch, LakeRecallCandidate
from crab_cold_recall.weight_tier_recall import WeightRecallBatch, WeightSpecVector

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _load_policy() -> dict:
    return json.loads(
        (PROJECT_ROOT / "configs" / "crab_embargo_policies.json").read_text(encoding="utf-8")
    )


def _make_pond(
    pond_id: str = "POND-TEST-01",
    oxygen: float = 7.0,
    water_temp: float = 24.0,
    quota: int = 100,
    transit_hours: float = 12.0,
    dest_city: str = "上海",
) -> CrabPondProfile:
    return CrabPondProfile(
        pond_id=pond_id,
        title="测试蟹塘 公4.0两 母3.0两 8只",
        lake_origin="阳澄湖",
        sub_area="东湖",
        male_liang=4.0,
        female_liang=3.0,
        box_count=8,
        gift_tier="尊享礼盒",
        cold_chain_grade=0.95,
        dissolved_oxygen_mg_l=oxygen,
        water_temp_c=water_temp,
        daily_quota_boxes=quota,
        transit_hours_by_city={dest_city: transit_hours},
        hist_clicks=100,
        hist_impressions=500,
        hist_pos=1,
        tags=("阳澄湖", "公4.0两"),
    )


class TestHeatwaveEmbargoGate(unittest.TestCase):
    """Independent tests for  priority arbitration and  UTC windows."""

    def setUp(self) -> None:
        self.parser = CrabIntentParserService()
        self.policy = _load_policy()
        self.gate = HeatwaveEmbargoGateService(
            initial_policy=self.policy,
            initial_revision=1,
            initial_config_hash="gate-hash-v1",
        )

    def test_explicit_priority_arbitration_order_independent(self) -> None:
        """Highest-priority rule wins regardless of rule configuration order."""
        # Low-priority advisory rule listed FIRST, extreme heatwave & oxygen deficit later
        shuffled_policy = dict(self.policy)
        shuffled_policy["rules"] = [
            {
                "rule_id": "P6_HEAT_ADVISORY_ICEPACK",
                "priority": 60,
                "verdict": "ALLOW_WITH_ICE_PACK",
                "block_reason": "HEAT_ADVISORY_ICE_PACK",
            },
            {
                "rule_id": "P4_TRANSIT_DURATION_CAP",
                "priority": 80,
                "verdict": "BLOCK",
                "block_reason": "TRANSIT_TIMEOUT_BLOCK",
            },
            {
                "rule_id": "P2_OXYGEN_DEFICIT",
                "priority": 90,
                "verdict": "BLOCK",
                "block_reason": "OXYGEN_STARVATION_BLOCK",
            },
            {
                "rule_id": "P1_EXTREME_HEATWAVE",
                "priority": 100,
                "verdict": "BLOCK",
                "block_reason": "OVERHEAT_EMBARGO",
            },
        ]
        self.gate.apply_policy_version(2, "gate-hash-shuffled", shuffled_policy)
        # Pond triggers BOTH oxygen deficit (prio 90), transit timeout (prio 80), AND city heatwave (prio 100)
        pond = _make_pond(oxygen=3.2, transit_hours=44.0, dest_city="重庆")
        intent = self.parser.parse_raw(
            "阳澄湖 公4.0两 8只",
            dest_city="重庆",
            eval_time_utc="2026-09-14T12:00:00Z",
        )
        outcome = self.gate.evaluate_ponds([pond], intent)
        eval_res = outcome.evaluations[pond.pond_id]
        self.assertEqual(eval_res.verdict, "BLOCK")
        self.assertEqual(eval_res.winning_rule_id, "P1_EXTREME_HEATWAVE")
        self.assertEqual(eval_res.winning_priority, 100)
        self.assertEqual(
            eval_res.matched_rule_ids,
            ("P1_EXTREME_HEATWAVE", "P2_OXYGEN_DEFICIT", "P4_TRANSIT_DURATION_CAP"),
        )
        self.assertEqual(len(outcome.block_orders), 1)
        self.assertEqual(outcome.block_orders[0].block_reason, "OVERHEAT_EMBARGO")

    def test_half_open_window_start_inclusive(self) -> None:
        """Timestamp t == start (via +08:00 -> UTC) is IN [start, end) embargo."""
        pond = _make_pond(dest_city="重庆")
        # Chongqing window_start_utc is 2026-09-12T04:00:00Z == 2026-09-12T12:00:00+08:00
        intent = self.parser.parse_raw(
            "阳澄湖 公4.0两 8只",
            dest_city="重庆",
            eval_time_utc="2026-09-12T12:00:00+08:00",
        )
        outcome = self.gate.evaluate_ponds([pond], intent)
        self.assertEqual(len(outcome.shippable_pond_ids), 0)
        self.assertEqual(outcome.evaluations[pond.pond_id].winning_rule_id, "P1_EXTREME_HEATWAVE")

    def test_half_open_window_end_exclusive(self) -> None:
        """Timestamp t == end is strictly OUTSIDE [start, end) embargo."""
        pond = _make_pond(dest_city="重庆")
        # Chongqing window_end_utc is 2026-09-18T16:00:00Z
        intent = self.parser.parse_raw(
            "阳澄湖 公4.0两 8只",
            dest_city="重庆",
            eval_time_utc="2026-09-18T16:00:00Z",
        )
        outcome = self.gate.evaluate_ponds([pond], intent)
        self.assertEqual(outcome.shippable_pond_ids, (pond.pond_id,))
        self.assertEqual(outcome.evaluations[pond.pond_id].verdict, "ALLOW")

    def test_advisory_temperature_requires_ice_pack_without_blocking(self) -> None:
        pond = _make_pond(dest_city="广州", transit_hours=24.0)
        intent = self.parser.parse_raw(
            "固城湖 公4.0两 8只",
            dest_city="广州",
            eval_time_utc="2026-09-14T10:00:00Z",
        )
        outcome = self.gate.evaluate_ponds([pond], intent)
        self.assertEqual(outcome.shippable_pond_ids, (pond.pond_id,))
        ev = outcome.evaluations[pond.pond_id]
        self.assertEqual(ev.verdict, "ALLOW_WITH_ICE_PACK")
        self.assertTrue(ev.ice_pack_required)

    def test_oxygen_deficit_issues_block_order(self) -> None:
        pond = _make_pond(pond_id="LOW-OX-99", oxygen=3.9, dest_city="上海")
        intent = self.parser.parse_raw(
            "兴化 公4.0两 8只",
            dest_city="上海",
            eval_time_utc="2026-09-14T08:00:00Z",
        )
        outcome = self.gate.evaluate_ponds([pond], intent)
        self.assertEqual(len(outcome.shippable_pond_ids), 0)
        self.assertEqual(outcome.block_orders[0].block_reason, "OXYGEN_STARVATION_BLOCK")

    def test_detects_stale_candidate_config_hash(self) -> None:
        """Gate flags POLICY_HASH_MISMATCH if recall batch hash is stale."""
        pond = _make_pond(dest_city="上海")
        intent = self.parser.parse_raw("阳澄湖 8只", "上海", eval_time_utc="2026-09-14T08:00:00Z")
        stale_lake_batch = LakeRecallBatch(
            trace_id=intent.trace_id,
            candidates=(
                LakeRecallCandidate(
                    pond=pond,
                    bm25_score=5.0,
                    rank=1,
                    matched_terms=("阳澄湖",),
                    config_hash="stale-hash-000",
                    policy_revision=0,
                ),
            ),
            config_hash="stale-hash-000",
            policy_revision=0,
        )
        empty_vec = WeightRecallBatch(
            trace_id=intent.trace_id,
            candidates=(),
            query_vector=WeightSpecVector((0.0,) * 8, 0.0),
        )
        outcome = self.gate.evaluate_recall_batches(intent, stale_lake_batch, empty_vec)
        self.assertTrue(outcome.hash_mismatch_detected)
        self.assertTrue(any("POLICY_HASH_MISMATCH" in w for w in outcome.warnings))

    def test_new_city_without_forecast_or_transit_uses_28c_30h_defaults_and_blocks(self) -> None:
        """Unknown city (no ambient temp, no pond transit) is evaluated on 28C/30h defaults."""
        pond = _make_pond(dest_city="上海")  # pond has no transit entry for 兰州
        intent = self.parser.parse_raw(
            "阳澄湖 公4.0两 8只",
            dest_city="兰州",
            eval_time_utc="2026-09-14T08:00:00Z",
        )
        outcome = self.gate.evaluate_ponds([pond], intent)
        self.assertTrue(outcome.is_new_city)
        eval_res = outcome.evaluations[pond.pond_id]
        self.assertTrue(eval_res.is_new_city)
        self.assertFalse(eval_res.forecast_data_available)
        self.assertFalse(eval_res.transit_data_available)
        self.assertEqual(eval_res.ambient_temp_c, 28.0)
        self.assertEqual(eval_res.transit_hours, 30.0)
        # Conservative block due to missing evidence.
        self.assertEqual(eval_res.verdict, "BLOCK")
        self.assertEqual(eval_res.winning_rule_id, "P8_NEW_CITY_DATA_GAP")
        self.assertEqual(eval_res.block_reason, "NEW_CITY_DATA_GAP_BLOCK")
        self.assertEqual(len(outcome.block_orders), 1)
        self.assertIn("NEW_CITY_DEFAULT_PROFILE", eval_res.risk_flags)
        self.assertIn("NEW_CITY_DEFAULT_PROFILE", outcome.city_risk_flags)

    def test_new_city_with_forecast_and_transit_within_cap_ships_with_ice_and_risk(self) -> None:
        """Evidence-backed new city: forecast + configured transit within cap -> ice + risk."""
        policy = dict(self.policy)
        policy["city_ambient_temps_c"] = dict(self.policy["city_ambient_temps_c"])
        policy["city_ambient_temps_c"]["合肥"] = 34.5  # advisory band 33 <= t < 37
        self.gate.apply_policy_version(2, "gate-hash-hefei", policy)
        pond = _make_pond(dest_city="合肥", transit_hours=12.0)
        intent = self.parser.parse_raw(
            "阳澄湖 公4.0两 8只",
            dest_city="合肥",
            eval_time_utc="2026-09-14T08:00:00Z",
        )
        outcome = self.gate.evaluate_ponds([pond], intent)
        self.assertFalse(outcome.is_new_city)
        eval_res = outcome.evaluations[pond.pond_id]
        self.assertEqual(eval_res.verdict, "ALLOW_WITH_ICE_PACK")
        self.assertTrue(eval_res.shippable)
        self.assertTrue(eval_res.ice_pack_required)
        self.assertEqual(eval_res.winning_rule_id, "P6_HEAT_ADVISORY_ICEPACK")
        self.assertIn("HEAT_ADVISORY_ICE_PACK_RISK", eval_res.risk_flags)
        self.assertEqual(outcome.shippable_pond_ids, (pond.pond_id,))
        self.assertEqual(outcome.block_orders, ())

    def test_new_city_with_forecast_but_transit_over_cap_blocks_on_timeout(self) -> None:
        """Forecast present but configured transit exceeds cap -> P4 transit block, not P8."""
        policy = dict(self.policy)
        policy["city_ambient_temps_c"] = dict(self.policy["city_ambient_temps_c"])
        policy["city_ambient_temps_c"]["合肥"] = 30.0
        self.gate.apply_policy_version(2, "gate-hash-hefei-timeout", policy)
        pond = _make_pond(dest_city="合肥", transit_hours=44.0)
        intent = self.parser.parse_raw(
            "阳澄湖 公4.0两 8只",
            dest_city="合肥",
            eval_time_utc="2026-09-14T08:00:00Z",
        )
        outcome = self.gate.evaluate_ponds([pond], intent)
        eval_res = outcome.evaluations[pond.pond_id]
        self.assertFalse(eval_res.is_new_city)
        self.assertEqual(eval_res.winning_rule_id, "P4_TRANSIT_DURATION_CAP")
        self.assertEqual(eval_res.block_reason, "TRANSIT_TIMEOUT_BLOCK")

    def test_multiple_coexisting_windows_for_same_city_all_intercept(self) -> None:
        """Two windows of one city coexist; timestamps inside either window are blocked."""
        policy = dict(self.policy)
        policy["embargo_cities"] = list(self.policy["embargo_cities"]) + [
            {
                "city": "重庆",
                "window_start_utc": "2026-09-20T00:00:00Z",
                "window_end_utc": "2026-09-22T00:00:00Z",
                "forecast_temp_c": 38.6,
                "reason_note": "二次秋老虎追加停运窗",
            }
        ]
        self.gate.apply_policy_version(3, "gate-hash-multi-window", policy)
        pond = _make_pond(dest_city="重庆")
        # Timestamp inside the SECOND window, after the first one ended.
        intent = self.parser.parse_raw(
            "阳澄湖 公4.0两 8只",
            dest_city="重庆",
            eval_time_utc="2026-09-21T10:00:00Z",
        )
        outcome = self.gate.evaluate_ponds([pond], intent)
        eval_res = outcome.evaluations[pond.pond_id]
        self.assertEqual(eval_res.verdict, "BLOCK")
        self.assertEqual(eval_res.winning_rule_id, "P1_EXTREME_HEATWAVE")
        self.assertIn("HEATWAVE_WINDOW_HIT", eval_res.risk_flags)
        # Gap between the two windows: first ended 09-18T16:00Z, second starts 09-20T00:00Z.
        intent_gap = self.parser.parse_raw(
            "阳澄湖 公4.0两 8只",
            dest_city="重庆",
            eval_time_utc="2026-09-19T10:00:00Z",
        )
        gap_outcome = self.gate.evaluate_ponds([pond], intent_gap)
        gap_eval = gap_outcome.evaluations[pond.pond_id]
        self.assertNotIn("HEATWAVE_WINDOW_HIT", gap_eval.risk_flags)
        self.assertNotEqual(gap_eval.winning_rule_id, "P1_EXTREME_HEATWAVE")


if __name__ == "__main__":
    unittest.main()
