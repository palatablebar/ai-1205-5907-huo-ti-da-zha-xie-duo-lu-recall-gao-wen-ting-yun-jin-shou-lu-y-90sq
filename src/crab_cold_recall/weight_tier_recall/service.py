"""Service facade for M3 crab weight-tier specification vector recall."""

from __future__ import annotations

from typing import Any, Iterable

from crab_cold_recall.crab_intent_parser.contracts import CrabQueryIntent
from crab_cold_recall.lake_origin_recall.contracts import CrabPondProfile
from crab_cold_recall.weight_tier_recall.contracts import WeightRecallBatch
from crab_cold_recall.weight_tier_recall.spec_vec_recall import SpecVectorIndex


class WeightTierRecallService:
    """Provides specification vector similarity recall across pond weight tiers."""

    def __init__(
        self,
        male_weight_dim: float = 1.25,
        female_weight_dim: float = 1.25,
        box_count_dim: float = 0.90,
        cold_chain_dim: float = 1.00,
    ) -> None:
        self._index = SpecVectorIndex(
            male_weight_dim=male_weight_dim,
            female_weight_dim=female_weight_dim,
            box_count_dim=box_count_dim,
            cold_chain_dim=cold_chain_dim,
        )
        self._pond_count = 0
        self._tier_distribution: dict[str, int] = {}

    def load_ponds(self, ponds: Iterable[CrabPondProfile]) -> int:
        """Load pond profiles into the dense specification vector index."""
        pond_list = list(ponds)
        self._pond_count = self._index.rebuild(pond_list)
        tiers: dict[str, int] = {}
        for pond in pond_list:
            tiers[pond.gift_tier] = tiers.get(pond.gift_tier, 0) + 1
        self._tier_distribution = tiers
        return self._pond_count

    @property
    def indexed_count(self) -> int:
        """Return number of ponds currently loaded in the vector index."""
        return self._pond_count

    def get_vector_index_stats(self) -> dict[str, Any]:
        """Return indexed pond count and gift-tier distribution."""
        return {
            "indexed_ponds": self._pond_count,
            "gift_tier_distribution": dict(self._tier_distribution),
            "dimensions": {
                "male_weight_dim": self._index.male_weight_dim,
                "female_weight_dim": self._index.female_weight_dim,
                "box_count_dim": self._index.box_count_dim,
                "cold_chain_dim": self._index.cold_chain_dim,
            },
        }

    def recall(self, intent: CrabQueryIntent, top_k: int = 10) -> WeightRecallBatch:
        """Recall top-K ponds aligned with male/female liang and box count specs."""
        return self._index.search(intent=intent, top_k=top_k)
