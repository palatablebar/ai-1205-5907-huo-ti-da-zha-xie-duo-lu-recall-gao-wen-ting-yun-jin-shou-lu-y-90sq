"""Dense specification vectorization and cosine recall for crab weight tiers."""

from __future__ import annotations

import math
from typing import Iterable

from crab_cold_recall.crab_intent_parser.contracts import CrabQueryIntent
from crab_cold_recall.lake_origin_recall.contracts import CrabPondProfile
from crab_cold_recall.weight_tier_recall.contracts import (
    WeightRecallBatch,
    WeightRecallCandidate,
    WeightSpecVector,
)

GIFT_TIER_SCORE_MAP: dict[str, float] = {
    "家常尝鲜": 0.35,
    "尊享礼盒": 0.72,
    "商务礼盒": 1.00,
}

MAX_LIANG_REF = 6.0
MAX_BOX_REF = 12.0


def _l2_norm(values: tuple[float, ...]) -> float:
    return math.sqrt(sum(v * v for v in values))


def encode_pond_vector(
    pond: CrabPondProfile,
    male_weight_dim: float = 1.25,
    female_weight_dim: float = 1.25,
    box_count_dim: float = 0.90,
    cold_chain_dim: float = 1.00,
) -> WeightSpecVector:
    """Encode a crab pond's physical weight, box count, and cold-chain grade into a vector."""
    male_norm = min(1.0, max(0.0, pond.male_liang / MAX_LIANG_REF)) * male_weight_dim
    female_norm = min(1.0, max(0.0, pond.female_liang / MAX_LIANG_REF)) * female_weight_dim
    has_male = 0.65 if pond.male_liang > 0 else 0.0
    has_female = 0.65 if pond.female_liang > 0 else 0.0
    box_norm = min(1.0, max(0.0, pond.box_count / MAX_BOX_REF)) * box_count_dim
    tier_score = GIFT_TIER_SCORE_MAP.get(pond.gift_tier, 0.60)
    cold_score = min(1.0, max(0.0, pond.cold_chain_grade)) * cold_chain_dim
    domain_flag = 1.0

    dims = (
        male_norm,
        female_norm,
        has_male,
        has_female,
        box_norm,
        tier_score,
        cold_score,
        domain_flag,
    )
    return WeightSpecVector(dims=dims, norm=_l2_norm(dims))


def encode_intent_vector(
    intent: CrabQueryIntent,
    male_weight_dim: float = 1.25,
    female_weight_dim: float = 1.25,
    box_count_dim: float = 0.90,
    cold_chain_dim: float = 1.00,
) -> WeightSpecVector:
    """Encode parsed crab query intent into the shared 8D specification embedding space."""
    if (
        intent.domain_signal_strength <= 0.05
        and intent.male_liang is None
        and intent.female_liang is None
        and intent.box_count is None
        and intent.lake_preference is None
    ):
        zero_dims = (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        return WeightSpecVector(dims=zero_dims, norm=0.0)

    male_val = intent.male_liang if intent.male_liang is not None else 3.8
    female_val = intent.female_liang if intent.female_liang is not None else 2.8
    has_male = 0.65 if (intent.male_liang is not None or intent.female_liang is None) else 0.0
    has_female = 0.65 if (intent.female_liang is not None or intent.male_liang is None) else 0.0
    if intent.male_liang is not None and intent.female_liang is None and "全公" in intent.raw_query:
        female_val = 0.0
        has_female = 0.0
    if intent.female_liang is not None and intent.male_liang is None and "全母" in intent.raw_query:
        male_val = 0.0
        has_male = 0.0

    box_val = float(intent.box_count) if intent.box_count is not None else 8.0
    tier_score = GIFT_TIER_SCORE_MAP.get(intent.gift_tier or "尊享礼盒", 0.72)

    dims = (
        min(1.0, max(0.0, male_val / MAX_LIANG_REF)) * male_weight_dim,
        min(1.0, max(0.0, female_val / MAX_LIANG_REF)) * female_weight_dim,
        has_male,
        has_female,
        min(1.0, max(0.0, box_val / MAX_BOX_REF)) * box_count_dim,
        tier_score,
        0.95 * cold_chain_dim,
        max(0.25, intent.domain_signal_strength),
    )
    return WeightSpecVector(dims=dims, norm=_l2_norm(dims))


def cosine_similarity(vec_a: WeightSpecVector, vec_b: WeightSpecVector) -> float:
    """Compute bounded cosine similarity between two specification vectors."""
    if vec_a.norm <= 1e-12 or vec_b.norm <= 1e-12:
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a.dims, vec_b.dims))
    return max(-1.0, min(1.0, dot / (vec_a.norm * vec_b.norm)))


class SpecVectorIndex:
    """Dense vector index matching crab weight tiers, gender pairs, and box specs."""

    def __init__(
        self,
        male_weight_dim: float = 1.25,
        female_weight_dim: float = 1.25,
        box_count_dim: float = 0.90,
        cold_chain_dim: float = 1.00,
    ) -> None:
        self.male_weight_dim = male_weight_dim
        self.female_weight_dim = female_weight_dim
        self.box_count_dim = box_count_dim
        self.cold_chain_dim = cold_chain_dim
        self._entries: list[tuple[CrabPondProfile, WeightSpecVector]] = []

    def rebuild(self, ponds: Iterable[CrabPondProfile]) -> int:
        """Vectorize and store all ponds in memory."""
        self._entries = [
            (
                pond,
                encode_pond_vector(
                    pond,
                    male_weight_dim=self.male_weight_dim,
                    female_weight_dim=self.female_weight_dim,
                    box_count_dim=self.box_count_dim,
                    cold_chain_dim=self.cold_chain_dim,
                ),
            )
            for pond in ponds
        ]
        return len(self._entries)

    def search(self, intent: CrabQueryIntent, top_k: int = 10) -> WeightRecallBatch:
        """Rank ponds by cosine similarity minus explicit weight-tier deviation penalty."""
        q_vec = encode_intent_vector(
            intent,
            male_weight_dim=self.male_weight_dim,
            female_weight_dim=self.female_weight_dim,
            box_count_dim=self.box_count_dim,
            cold_chain_dim=self.cold_chain_dim,
        )
        if not self._entries or top_k <= 0:
            return WeightRecallBatch(
                trace_id=intent.trace_id,
                candidates=(),
                query_vector=q_vec,
                empty_reason="EMPTY_VECTOR_INDEX",
            )
        if q_vec.norm <= 1e-12:
            return WeightRecallBatch(
                trace_id=intent.trace_id,
                candidates=(),
                query_vector=q_vec,
                empty_reason="ZERO_DOMAIN_QUERY_VECTOR",
            )

        scored: list[tuple[float, float, float, CrabPondProfile]] = []
        for pond, p_vec in self._entries:
            cos_sim = cosine_similarity(q_vec, p_vec)
            dist = 0.0
            if intent.male_liang is not None:
                dist += abs(pond.male_liang - intent.male_liang)
            if intent.female_liang is not None:
                dist += abs(pond.female_liang - intent.female_liang)
            if intent.box_count is not None:
                dist += 0.15 * abs(pond.box_count - intent.box_count)
            combined = cos_sim - 0.08 * dist
            scored.append((combined, cos_sim, dist, pond))

        scored.sort(key=lambda row: (-row[0], row[3].pond_id))
        candidates = tuple(
            WeightRecallCandidate(
                pond=pond,
                cosine_score=cos_sim,
                spec_distance=dist,
                combined_vec_score=combined,
                rank=rank,
            )
            for rank, (combined, cos_sim, dist, pond) in enumerate(scored[:top_k], start=1)
        )
        return WeightRecallBatch(
            trace_id=intent.trace_id,
            candidates=candidates,
            query_vector=q_vec,
            empty_reason="" if candidates else "NO_VECTOR_CANDIDATES",
        )
