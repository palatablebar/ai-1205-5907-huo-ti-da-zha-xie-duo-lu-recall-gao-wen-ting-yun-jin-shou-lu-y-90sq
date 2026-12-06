"""Data contracts for heterogeneous recall fusion, IPS debiasing, and OOD gating."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from crab_cold_recall.heatwave_embargo_gate.contracts import BlockOrder


@dataclass(frozen=True)
class FusionConfig:
    """Calibration, IPS debiasing, Softmax, and Free-Energy OOD hyperparameters."""

    zscore_bm25_weight: float = 0.42
    zscore_vec_weight: float = 0.38
    rrf_weight: float = 0.20
    rrf_k: int = 60
    ips_eta: float = 0.65
    ips_min_propensity: float = 0.20
    ips_blend: float = 0.25
    softmax_temperature: float = 1.0
    ood_energy_threshold: float = -0.85
    ood_min_domain_signal: float = 0.25

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> FusionConfig:
        """Create FusionConfig from defaults JSON section."""
        return cls(
            zscore_bm25_weight=float(raw.get("zscore_bm25_weight", 0.42)),
            zscore_vec_weight=float(raw.get("zscore_vec_weight", 0.38)),
            rrf_weight=float(raw.get("rrf_weight", 0.20)),
            rrf_k=int(raw.get("rrf_k", 60)),
            ips_eta=float(raw.get("ips_eta", 0.65)),
            ips_min_propensity=float(raw.get("ips_min_propensity", 0.20)),
            ips_blend=float(raw.get("ips_blend", 0.25)),
            softmax_temperature=float(raw.get("softmax_temperature", 1.0)),
            ood_energy_threshold=float(raw.get("ood_energy_threshold", -0.85)),
            ood_min_domain_signal=float(raw.get("ood_min_domain_signal", 0.25)),
        )


@dataclass(frozen=True)
class FusedPondItem:
    """Final ranked shippable pond with calibrated channel breakdown and probability."""

    pond_id: str
    title: str
    lake_origin: str
    male_liang: float
    female_liang: float
    box_count: int
    raw_bm25: float
    raw_vec_score: float
    zscore_bm25: float
    zscore_vec: float
    rrf_score: float
    ips_weight: float
    ips_debiased_ctr: float
    fused_logit: float
    selection_probability: float
    rank: int
    ice_pack_required: bool
    gate_verdict: str
    config_hash: str
    risk_flags: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize fused candidate item into JSON dictionary."""
        return {
            "pond_id": self.pond_id,
            "title": self.title,
            "lake_origin": self.lake_origin,
            "male_liang": self.male_liang,
            "female_liang": self.female_liang,
            "box_count": self.box_count,
            "raw_bm25": round(self.raw_bm25, 5),
            "raw_vec_score": round(self.raw_vec_score, 5),
            "zscore_bm25": round(self.zscore_bm25, 5),
            "zscore_vec": round(self.zscore_vec, 5),
            "rrf_score": round(self.rrf_score, 6),
            "ips_weight": round(self.ips_weight, 5),
            "ips_debiased_ctr": round(self.ips_debiased_ctr, 5),
            "fused_logit": round(self.fused_logit, 5),
            "selection_probability": round(self.selection_probability, 6),
            "rank": self.rank,
            "ice_pack_required": self.ice_pack_required,
            "gate_verdict": self.gate_verdict,
            "config_hash": self.config_hash,
            "risk_flags": list(self.risk_flags),
        }


@dataclass(frozen=True)
class FusionOutcome:
    """Complete output of M5 rank fusion including OOD and empty-recall protections."""

    trace_id: str
    status: str
    ood_rejected: bool
    free_energy: float
    config_hash: str
    policy_revision: int
    ranked_ponds: tuple[FusedPondItem, ...]
    probabilities: tuple[float, ...]
    block_orders: tuple[BlockOrder, ...]
    fallback_action: str = ""
    warnings: tuple[str, ...] = field(default_factory=tuple)
    city_risk_flags: tuple[str, ...] = field(default_factory=tuple)
    is_new_city: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize fusion outcome for ledger persistence and API response."""
        return {
            "trace_id": self.trace_id,
            "status": self.status,
            "ood_rejected": self.ood_rejected,
            "free_energy": round(self.free_energy, 6),
            "config_hash": self.config_hash,
            "policy_revision": self.policy_revision,
            "ranked_ponds": [item.to_dict() for item in self.ranked_ponds],
            "probabilities": [round(p, 6) for p in self.probabilities],
            "block_orders": [bo.to_dict() for bo in self.block_orders],
            "fallback_action": self.fallback_action,
            "warnings": list(self.warnings),
            "city_risk_flags": list(self.city_risk_flags),
            "is_new_city": self.is_new_city,
        }
