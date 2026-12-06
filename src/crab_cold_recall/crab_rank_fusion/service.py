"""Service facade for M5 calibrated rank fusion and OOD gating."""

from __future__ import annotations

from typing import Sequence

from crab_cold_recall.crab_intent_parser.contracts import CrabQueryIntent
from crab_cold_recall.crab_rank_fusion.calibrated_fusion import (
    compute_ips_weight,
    fuse_calibrated_candidates,
    helmholtz_free_energy,
    max_shift_softmax,
)
from crab_cold_recall.crab_rank_fusion.contracts import FusionConfig, FusionOutcome
from crab_cold_recall.heatwave_embargo_gate.contracts import GateBatchOutcome
from crab_cold_recall.lake_origin_recall.contracts import LakeRecallBatch
from crab_cold_recall.weight_tier_recall.contracts import WeightRecallBatch


class CrabRankFusionService:
    """Orchestrates heterogeneous recall fusion, IPS debiasing, and OOD detection."""

    def __init__(self, config: FusionConfig | None = None) -> None:
        self._config = config or FusionConfig()

    @property
    def config(self) -> FusionConfig:
        """Return active fusion hyperparameter configuration."""
        return self._config

    def fuse(
        self,
        intent: CrabQueryIntent,
        lake_batch: LakeRecallBatch,
        weight_batch: WeightRecallBatch,
        gate_outcome: GateBatchOutcome,
    ) -> FusionOutcome:
        """Run calibrated fusion across M2+M3 candidates filtered by M4 embargo gate."""
        return fuse_calibrated_candidates(
            intent=intent,
            lake_batch=lake_batch,
            weight_batch=weight_batch,
            gate_outcome=gate_outcome,
            config=self._config,
        )

    def stable_softmax(self, logits: Sequence[float]) -> list[float]:
        """Expose max-shift Softmax utility for diagnostics and calibration checks."""
        return max_shift_softmax(logits, temperature=self._config.softmax_temperature)

    def compute_free_energy(self, logits: Sequence[float]) -> float:
        """Expose Helmholtz free-energy scorer for OOD threshold verification."""
        return helmholtz_free_energy(logits, temperature=self._config.softmax_temperature)

    def ips_weight_for_position(self, hist_pos: int) -> float:
        """Expose clipped IPS weight calculation for position debiasing audits."""
        return compute_ips_weight(
            hist_pos=hist_pos,
            eta=self._config.ips_eta,
            min_propensity=self._config.ips_min_propensity,
        )
