"""Data contracts for specification vector similarity recall."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from crab_cold_recall.lake_origin_recall.contracts import CrabPondProfile


@dataclass(frozen=True)
class WeightSpecVector:
    """Dense 8-dimensional specification embedding for crab pond or query."""

    dims: tuple[float, float, float, float, float, float, float, float]
    norm: float

    def to_list(self) -> list[float]:
        """Return rounded embedding coordinates for inspection."""
        return [round(v, 5) for v in self.dims]


@dataclass(frozen=True)
class WeightRecallCandidate:
    """Single pond hit returned by specification vector similarity recall."""

    pond: CrabPondProfile
    cosine_score: float
    spec_distance: float
    combined_vec_score: float
    rank: int

    def to_dict(self) -> dict[str, Any]:
        """Serialize vector recall candidate summary."""
        return {
            "pond_id": self.pond.pond_id,
            "male_liang": self.pond.male_liang,
            "female_liang": self.pond.female_liang,
            "box_count": self.pond.box_count,
            "cosine_score": round(self.cosine_score, 6),
            "spec_distance": round(self.spec_distance, 6),
            "combined_vec_score": round(self.combined_vec_score, 6),
            "rank": self.rank,
        }


@dataclass(frozen=True)
class WeightRecallBatch:
    """Batch result emitted by weight-tier specification vector recall."""

    trace_id: str
    candidates: tuple[WeightRecallCandidate, ...]
    query_vector: WeightSpecVector
    empty_reason: str = ""
