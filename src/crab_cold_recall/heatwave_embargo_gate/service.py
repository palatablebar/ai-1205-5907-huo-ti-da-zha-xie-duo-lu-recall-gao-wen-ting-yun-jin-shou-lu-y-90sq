"""Service facade for M4 heatwave embargo gate."""

from __future__ import annotations

from typing import Any, Iterable

from crab_cold_recall.crab_intent_parser.contracts import CrabQueryIntent
from crab_cold_recall.heatwave_embargo_gate.contracts import GateBatchOutcome
from crab_cold_recall.heatwave_embargo_gate.embargo_evaluator import evaluate_pond_batch
from crab_cold_recall.lake_origin_recall.contracts import (
    CrabPondProfile,
    LakeRecallBatch,
)
from crab_cold_recall.weight_tier_recall.contracts import WeightRecallBatch


class HeatwaveEmbargoGateService:
    """Evaluates live-crab fulfillment safety and tracks policy config_hash."""

    subscriber_name = "heatwave_embargo_gate"

    def __init__(
        self,
        initial_policy: dict[str, Any] | None = None,
        initial_revision: int = 1,
        initial_config_hash: str = "bootstrap-pending",
    ) -> None:
        self._policy: dict[str, Any] = dict(initial_policy or {})
        self._policy_revision = initial_revision
        self._config_hash = initial_config_hash

    def apply_policy_version(
        self,
        revision: int,
        config_hash: str,
        policy_payload: dict[str, Any],
    ) -> str:
        """Apply propagated embargo policy snapshot and config_hash."""
        self._policy_revision = revision
        self._config_hash = config_hash
        self._policy = dict(policy_payload)
        return self._config_hash

    @property
    def bound_config_hash(self) -> str:
        """Return currently bound embargo policy hash."""
        return self._config_hash

    @property
    def policy_revision(self) -> int:
        """Return currently bound embargo policy revision."""
        return self._policy_revision

    def get_active_policy(self) -> dict[str, Any]:
        """Return a shallow copy of the active embargo policy rules and windows."""
        return dict(self._policy)

    def evaluate_recall_batches(
        self,
        intent: CrabQueryIntent,
        lake_batch: LakeRecallBatch,
        weight_batch: WeightRecallBatch,
    ) -> GateBatchOutcome:
        """Merge unique ponds from M2+M3 recall batches and run embargo gate."""
        ponds: list[CrabPondProfile] = [c.pond for c in lake_batch.candidates]
        ponds.extend(c.pond for c in weight_batch.candidates)
        candidate_hashes = [lake_batch.config_hash]
        candidate_hashes.extend(c.config_hash for c in lake_batch.candidates)
        return evaluate_pond_batch(
            ponds=ponds,
            intent=intent,
            policy=self._policy,
            config_hash=self._config_hash,
            policy_revision=self._policy_revision,
            candidate_config_hashes=candidate_hashes,
        )

    def evaluate_ponds(
        self,
        ponds: Iterable[CrabPondProfile],
        intent: CrabQueryIntent,
    ) -> GateBatchOutcome:
        """Directly evaluate an arbitrary pond collection against active embargo policy."""
        return evaluate_pond_batch(
            ponds=ponds,
            intent=intent,
            policy=self._policy,
            config_hash=self._config_hash,
            policy_revision=self._policy_revision,
        )
