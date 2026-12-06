"""Unit tests for M2 lake_origin_recall including  policy hash binding."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from crab_cold_recall.crab_intent_parser import CrabIntentParserService
from crab_cold_recall.lake_origin_recall import (
    CrabPondProfile,
    LakeOriginRecallService,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _load_sample_ponds() -> list[CrabPondProfile]:
    raw = json.loads(
        (PROJECT_ROOT / "sample_data" / "crab_pond_inventory.json").read_text(encoding="utf-8")
    )
    return [CrabPondProfile.from_dict(item) for item in raw]


class TestLakeOriginRecall(unittest.TestCase):
    """Independent BM25 recall and policy hash binding tests."""

    def setUp(self) -> None:
        self.parser = CrabIntentParserService()
        self.service = LakeOriginRecallService(
            initial_revision=1,
            initial_config_hash="rev1-hash-0001",
        )
        self.service.index_ponds(_load_sample_ponds())

    def test_bm25_prioritizes_matching_lake_origin(self) -> None:
        intent = self.parser.parse_raw(
            "固城湖 公4.0两 母3.0两 8只 中秋礼盒",
            "南京",
            eval_time_utc="2026-09-14T08:00:00Z",
        )
        batch = self.service.recall(intent, top_k=5)
        self.assertGreater(len(batch.candidates), 0)
        self.assertEqual(batch.candidates[0].pond.lake_origin, "固城湖")
        self.assertGreater(batch.candidates[0].bm25_score, 0.0)

    def test_candidates_bound_to_active_config_hash(self) -> None:
        """Every recalled candidate and batch must carry active config_hash."""
        intent = self.parser.parse_raw("阳澄湖 公4.0两 8只", "上海")
        batch = self.service.recall(intent, top_k=4)
        self.assertEqual(batch.config_hash, "rev1-hash-0001")
        for cand in batch.candidates:
            self.assertEqual(cand.config_hash, "rev1-hash-0001")
            self.assertEqual(cand.policy_revision, 1)

    def test_suspended_lake_excluded_and_hash_updated(self) -> None:
        """Propagating blocked_lakes + new config_hash filters suspended lakes."""
        self.service.apply_policy_version(
            revision=2,
            config_hash="rev2-hash-suspend-ych",
            blocked_lakes=("阳澄湖",),
        )
        intent = self.parser.parse_raw("阳澄湖 公4.0两 母3.0两 8只", "上海")
        batch = self.service.recall(intent, top_k=6, include_suspended=False)
        self.assertEqual(batch.config_hash, "rev2-hash-suspend-ych")
        self.assertGreater(batch.filtered_suspended_count, 0)
        for cand in batch.candidates:
            self.assertNotEqual(cand.pond.lake_origin, "阳澄湖")
            self.assertEqual(cand.config_hash, "rev2-hash-suspend-ych")

    def test_include_suspended_flags_candidates_instead_of_dropping(self) -> None:
        self.service.apply_policy_version(
            revision=3,
            config_hash="rev3-hash-flag",
            blocked_lakes=("太湖",),
        )
        intent = self.parser.parse_raw("太湖 公5.0两 6只", "北京")
        batch = self.service.recall(intent, top_k=6, include_suspended=True)
        tahoe_hits = [c for c in batch.candidates if c.pond.lake_origin == "太湖"]
        self.assertGreater(len(tahoe_hits), 0)
        self.assertTrue(all(hit.lake_suspended for hit in tahoe_hits))

    def test_empty_index_returns_structured_empty_reason(self) -> None:
        empty_svc = LakeOriginRecallService()
        intent = self.parser.parse_raw("阳澄湖 8只", "上海")
        batch = empty_svc.recall(intent, top_k=5)
        self.assertEqual(len(batch.candidates), 0)
        self.assertEqual(batch.empty_reason, "EMPTY_POND_INDEX")

    def test_index_summary_reflects_lake_distribution(self) -> None:
        summary = self.service.get_index_summary()
        self.assertEqual(summary["indexed_ponds"], 12)
        self.assertIn("阳澄湖", summary["lake_distribution"])
        self.assertEqual(summary["config_hash"], "rev1-hash-0001")


if __name__ == "__main__":
    unittest.main()
