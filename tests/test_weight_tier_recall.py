"""Unit tests for M3 weight_tier_recall."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from crab_cold_recall.crab_intent_parser import CrabIntentParserService
from crab_cold_recall.lake_origin_recall import CrabPondProfile
from crab_cold_recall.weight_tier_recall import WeightTierRecallService

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _load_sample_ponds() -> list[CrabPondProfile]:
    raw = json.loads(
        (PROJECT_ROOT / "sample_data" / "crab_pond_inventory.json").read_text(encoding="utf-8")
    )
    return [CrabPondProfile.from_dict(item) for item in raw]


class TestWeightTierRecall(unittest.TestCase):
    """Independent specification vector similarity recall tests."""

    def setUp(self) -> None:
        self.parser = CrabIntentParserService()
        self.service = WeightTierRecallService()
        self.service.load_ponds(_load_sample_ponds())

    def test_exact_weight_spec_ranks_highest(self) -> None:
        intent = self.parser.parse_raw("公5.0两 母3.8两 6只 商务礼盒", "北京")
        batch = self.service.recall(intent, top_k=5)
        self.assertGreater(len(batch.candidates), 0)
        self.assertEqual(batch.candidates[0].pond.pond_id, "TH-WEST-08")
        self.assertAlmostEqual(batch.candidates[0].spec_distance, 0.0, places=4)

    def test_all_female_query_prefers_full_female_pond(self) -> None:
        intent = self.parser.parse_raw("全母 母3.2两 8只 尊享礼盒", "南京")
        batch = self.service.recall(intent, top_k=5)
        self.assertEqual(batch.candidates[0].pond.pond_id, "GCH-NORTH-05")
        self.assertGreater(batch.candidates[0].cosine_score, 0.90)

    def test_all_male_query_prefers_full_male_pond(self) -> None:
        intent = self.parser.parse_raw("全公 公4.5两 8只 尊享礼盒", "上海")
        batch = self.service.recall(intent, top_k=5)
        self.assertEqual(batch.candidates[0].pond.pond_id, "YCH-FULLMALE-11")

    def test_ood_query_produces_zero_domain_vector(self) -> None:
        intent = self.parser.parse_raw("蓝牙降噪耳机 无线充电", "上海")
        batch = self.service.recall(intent, top_k=5)
        self.assertEqual(len(batch.candidates), 0)
        self.assertEqual(batch.empty_reason, "ZERO_DOMAIN_QUERY_VECTOR")
        self.assertEqual(batch.query_vector.norm, 0.0)

    def test_empty_vector_index_handled_safely(self) -> None:
        empty_svc = WeightTierRecallService()
        intent = self.parser.parse_raw("公4.0两 母3.0两 8只", "上海")
        batch = empty_svc.recall(intent, top_k=5)
        self.assertEqual(len(batch.candidates), 0)
        self.assertEqual(batch.empty_reason, "EMPTY_VECTOR_INDEX")

    def test_vector_index_stats_reports_gift_tiers(self) -> None:
        stats = self.service.get_vector_index_stats()
        self.assertEqual(stats["indexed_ponds"], 12)
        self.assertIn("商务礼盒", stats["gift_tier_distribution"])
        self.assertEqual(self.service.indexed_count, 12)


if __name__ == "__main__":
    unittest.main()
