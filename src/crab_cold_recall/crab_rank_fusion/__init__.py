"""M5: Calibrated multi-path rank fusion with IPS debiasing and OOD free-energy rejection."""

from crab_cold_recall.crab_rank_fusion.contracts import (
    FusedPondItem,
    FusionConfig,
    FusionOutcome,
)
from crab_cold_recall.crab_rank_fusion.service import CrabRankFusionService

__all__ = [
    "CrabRankFusionService",
    "FusedPondItem",
    "FusionConfig",
    "FusionOutcome",
]
