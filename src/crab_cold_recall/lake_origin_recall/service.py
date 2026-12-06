"""Service facade for M2 lake-origin lexical BM25 recall."""

from __future__ import annotations

from typing import Any, Iterable

from crab_cold_recall.crab_intent_parser.contracts import CrabQueryIntent
from crab_cold_recall.lake_origin_recall.contracts import (
    CrabPondProfile,
    LakeRecallBatch,
    PolicyBindingState,
)
from crab_cold_recall.lake_origin_recall.lake_bm25_recall import LakeBm25Index


class LakeOriginRecallService:
    """Manages pond BM25 index and active embargo policy hash binding."""

    subscriber_name = "lake_origin_recall"

    def __init__(
        self,
        k1: float = 1.4,
        b: float = 0.65,
        initial_revision: int = 1,
        initial_config_hash: str = "bootstrap-pending",
    ) -> None:
        self._index = LakeBm25Index(k1=k1, b=b)
        self._pond_count = 0
        self._lake_distribution: dict[str, int] = {}
        self._binding = PolicyBindingState(
            policy_revision=initial_revision,
            config_hash=initial_config_hash,
            blocked_lakes=(),
            circuit_open=False,
        )

    def index_ponds(self, ponds: Iterable[CrabPondProfile]) -> int:
        """Load and index live crab pond inventory."""
        pond_list = list(ponds)
        self._pond_count = self._index.rebuild(pond_list)
        dist: dict[str, int] = {}
        for pond in pond_list:
            dist[pond.lake_origin] = dist.get(pond.lake_origin, 0) + 1
        self._lake_distribution = dist
        return self._pond_count

    def apply_policy_version(
        self,
        revision: int,
        config_hash: str,
        blocked_lakes: Iterable[str] = (),
        circuit_open: bool = False,
    ) -> PolicyBindingState:
        """Receive propagated embargo config_hash and suspended lakes."""
        self._binding = PolicyBindingState(
            policy_revision=revision,
            config_hash=config_hash,
            blocked_lakes=tuple(sorted(set(blocked_lakes))),
            circuit_open=circuit_open,
        )
        return self._binding

    def get_policy_binding(self) -> PolicyBindingState:
        """Return currently bound policy revision and config_hash."""
        return self._binding

    def get_index_summary(self) -> dict[str, Any]:
        """Return pond count, lake coverage, and bound policy hash."""
        return {
            "indexed_ponds": self._pond_count,
            "lake_distribution": dict(self._lake_distribution),
            "policy_revision": self._binding.policy_revision,
            "config_hash": self._binding.config_hash,
            "blocked_lakes": list(self._binding.blocked_lakes),
        }

    def recall(
        self,
        intent: CrabQueryIntent,
        top_k: int = 10,
        include_suspended: bool = False,
    ) -> LakeRecallBatch:
        """Execute lexical BM25 recall stamped with active config_hash."""
        return self._index.search(
            intent=intent,
            binding=self._binding,
            top_k=top_k,
            include_suspended=include_suspended,
        )
