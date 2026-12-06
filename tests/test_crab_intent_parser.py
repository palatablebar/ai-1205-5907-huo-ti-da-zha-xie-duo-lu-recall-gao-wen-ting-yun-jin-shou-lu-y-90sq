"""Unit tests for M1 crab_intent_parser."""

from __future__ import annotations

import unittest

from crab_cold_recall.crab_intent_parser import (
    CrabIntentParserService,
    CrabQueryRequest,
)


class TestCrabIntentParser(unittest.TestCase):
    """Independent tests for query parsing, normalization, and degraded flags."""

    def setUp(self) -> None:
        self.service = CrabIntentParserService()

    def test_standard_midautumn_pair_query(self) -> None:
        intent = self.service.parse_raw(
            query_text="阳澄湖 公4.0两 母3.0两 8只 中秋礼盒",
            dest_city="上海",
            requested_boxes=2,
            eval_time_utc="2026-09-14T08:00:00Z",
        )
        self.assertEqual(intent.lake_preference, "阳澄湖")
        self.assertEqual(intent.male_liang, 4.0)
        self.assertEqual(intent.female_liang, 3.0)
        self.assertEqual(intent.box_count, 8)
        self.assertEqual(intent.gift_tier, "尊享礼盒")
        self.assertFalse(intent.degraded)
        self.assertGreater(intent.domain_signal_strength, 0.5)

    def test_pair_count_conversion_to_crab_count(self) -> None:
        intent = self.service.parse_raw(
            query_text="固城湖 4.5两公 3.5两母 4对 商务礼盒",
            dest_city="杭州",
        )
        self.assertEqual(intent.lake_preference, "固城湖")
        self.assertEqual(intent.male_liang, 4.5)
        self.assertEqual(intent.female_liang, 3.5)
        self.assertEqual(intent.box_count, 8)
        self.assertEqual(intent.gift_tier, "商务礼盒")
        self.assertFalse(intent.degraded)

    def test_timezone_offset_normalized_to_utc(self) -> None:
        intent = self.service.parse_raw(
            query_text="太湖 公5.0两 6只",
            dest_city="北京",
            eval_time_utc="2026-09-12T12:00:00+08:00",
        )
        self.assertEqual(intent.eval_time_utc, "2026-09-12T04:00:00Z")
        self.assertFalse(intent.degraded)

    def test_degraded_invalid_weight_and_box_count(self) -> None:
        intent = self.service.parse_raw(
            query_text="阳澄湖 公-3.0两 99只 礼盒",
            dest_city="上海",
            eval_time_utc="2026-09-14T08:00:00Z",
        )
        self.assertTrue(intent.degraded)
        self.assertIsNone(intent.male_liang)
        self.assertIsNone(intent.box_count)
        codes = {item.code for item in intent.anomalies}
        self.assertIn("INVALID_WEIGHT_SPEC", codes)
        self.assertIn("INVALID_BOX_COUNT", codes)

    def test_degraded_malformed_timestamp_and_empty_query(self) -> None:
        intent = self.service.parse_raw(
            query_text="   ",
            dest_city="",
            requested_boxes=0,
            eval_time_utc="invalid-date",
        )
        self.assertTrue(intent.degraded)
        codes = {item.code for item in intent.anomalies}
        self.assertIn("EMPTY_QUERY_TEXT", codes)
        self.assertIn("MISSING_DEST_CITY", codes)
        self.assertIn("INVALID_TIMESTAMP", codes)
        self.assertIn("INVALID_REQUESTED_BOXES", codes)
        self.assertTrue(intent.eval_time_utc.endswith("Z"))

    def test_ood_non_fresh_query_signal_suppressed(self) -> None:
        intent = self.service.parse_raw(
            query_text="iPhone 16 Pro 磁吸手机壳",
            dest_city="上海",
            eval_time_utc="2026-09-14T08:00:00Z",
        )
        self.assertEqual(intent.domain_signal_strength, 0.0)
        self.assertIsNone(intent.lake_preference)

    def test_batch_parsing_aggregates_anomaly_counts(self) -> None:
        summary = self.service.parse_batch(
            [
                CrabQueryRequest("阳澄湖 公4.0两 8只", "上海", 1, "2026-09-14T08:00:00Z"),
                CrabQueryRequest("兴化 公9.5两 8只", "南京", 1, "bad-ts"),
            ]
        )
        self.assertEqual(summary["total_queries"], 2)
        self.assertEqual(summary["degraded_count"], 1)
        self.assertEqual(summary["anomaly_codes"]["INVALID_WEIGHT_SPEC"], 1)
        self.assertEqual(summary["anomaly_codes"]["INVALID_TIMESTAMP"], 1)


if __name__ == "__main__":
    unittest.main()
