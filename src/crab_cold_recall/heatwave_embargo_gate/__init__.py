"""M4: Heatwave embargo gate with priority arbitration and half-open UTC windows."""

from crab_cold_recall.heatwave_embargo_gate.contracts import (
    BlockOrder,
    CityHeatwaveWindow,
    EmbargoEvaluation,
    EmbargoRuleSpec,
    GateBatchOutcome,
)
from crab_cold_recall.heatwave_embargo_gate.service import HeatwaveEmbargoGateService

__all__ = [
    "BlockOrder",
    "CityHeatwaveWindow",
    "EmbargoEvaluation",
    "EmbargoRuleSpec",
    "GateBatchOutcome",
    "HeatwaveEmbargoGateService",
]
