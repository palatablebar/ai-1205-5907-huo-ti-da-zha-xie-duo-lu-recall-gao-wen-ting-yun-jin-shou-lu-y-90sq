"""Z-Score/RRF calibrated fusion, IPS debiasing, max-shift Softmax, and Free-Energy OOD."""

from __future__ import annotations

import math
from typing import Sequence

from crab_cold_recall.crab_intent_parser.contracts import CrabQueryIntent
from crab_cold_recall.crab_rank_fusion.contracts import (
    FusedPondItem,
    FusionConfig,
    FusionOutcome,
)
from crab_cold_recall.heatwave_embargo_gate.contracts import GateBatchOutcome
from crab_cold_recall.lake_origin_recall.contracts import CrabPondProfile, LakeRecallBatch
from crab_cold_recall.weight_tier_recall.contracts import WeightRecallBatch


def zscore_normalize(values: Sequence[float]) -> list[float]:
    """Standardize scores per recall channel; safely return zeros for constant/tiny sets."""
    n = len(values)
    if n == 0:
        return []
    if n == 1:
        return [0.0]
    mean_val = sum(values) / n
    variance = sum((v - mean_val) ** 2 for v in values) / n
    std_val = math.sqrt(variance)
    if std_val <= 1e-9:
        return [0.0 for _ in values]
    return [(v - mean_val) / std_val for v in values]


def compute_ips_weight(
    hist_pos: int,
    eta: float = 0.65,
    min_propensity: float = 0.20,
) -> float:
    """Compute clipped Inverse Propensity Scoring weight to debias display position."""
    safe_pos = max(1, hist_pos)
    raw_propensity = 1.0 / (float(safe_pos) ** eta)
    clipped_propensity = max(raw_propensity, min_propensity)
    return 1.0 / clipped_propensity


def max_shift_softmax(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    """Numerically stable Softmax using max-shift subtraction."""
    if not logits:
        return []
    safe_temp = max(temperature, 1e-6)
    max_logit = max(logits)
    exps = [math.exp((val - max_logit) / safe_temp) for val in logits]
    denom = sum(exps)
    if denom <= 0.0:
        uniform = 1.0 / len(logits)
        return [uniform for _ in logits]
    return [val / denom for val in exps]


def helmholtz_free_energy(logits: Sequence[float], temperature: float = 1.0) -> float:
    """Compute Helmholtz free energy E(x) = -T * logsumexp(logits / T)."""
    if not logits:
        return 0.0
    safe_temp = max(temperature, 1e-6)
    max_scaled = max(val / safe_temp for val in logits)
    sum_exp = sum(math.exp((val / safe_temp) - max_scaled) for val in logits)
    logsumexp = max_scaled + math.log(max(sum_exp, 1e-300))
    return -safe_temp * logsumexp


def fuse_calibrated_candidates(
    intent: CrabQueryIntent,
    lake_batch: LakeRecallBatch,
    weight_batch: WeightRecallBatch,
    gate_outcome: GateBatchOutcome,
    config: FusionConfig,
) -> FusionOutcome:
    """Fuse heterogeneous channels with Z-Score/RRF/IPS, empty guard, and OOD rejection."""
    ponds_by_id: dict[str, CrabPondProfile] = {}
    bm25_raw: dict[str, float] = {}
    bm25_rank: dict[str, int] = {}
    vec_raw: dict[str, float] = {}
    vec_rank: dict[str, int] = {}

    for cand in lake_batch.candidates:
        pid = cand.pond.pond_id
        ponds_by_id[pid] = cand.pond
        bm25_raw[pid] = cand.bm25_score
        bm25_rank[pid] = cand.rank

    for cand in weight_batch.candidates:
        pid = cand.pond.pond_id
        ponds_by_id[pid] = cand.pond
        vec_raw[pid] = cand.combined_vec_score
        vec_rank[pid] = cand.rank

    all_ids = sorted(ponds_by_id.keys())

    # Compute raw domain-alignment logits for Free-Energy OOD detection
    ood_logits: list[float] = []
    for pid in all_ids:
        b_score = bm25_raw.get(pid, 0.0)
        v_score = max(0.0, vec_raw.get(pid, 0.0))
        domain_logit = (
            1.8 * v_score
            + 0.35 * min(b_score, 12.0)
            + 1.4 * intent.domain_signal_strength
        )
        ood_logits.append(domain_logit)

    free_energy = helmholtz_free_energy(ood_logits, temperature=config.softmax_temperature)

    # OOD rejection for non-fresh queries or energy above threshold
    is_low_domain = intent.domain_signal_strength < config.ood_min_domain_signal
    is_high_energy = bool(ood_logits) and (free_energy > config.ood_energy_threshold)
    if is_low_domain or is_high_energy:
        return FusionOutcome(
            trace_id=intent.trace_id,
            status="OOD_REJECTED",
            ood_rejected=True,
            free_energy=free_energy,
            config_hash=gate_outcome.config_hash,
            policy_revision=gate_outcome.policy_revision,
            ranked_ponds=(),
            probabilities=(),
            block_orders=gate_outcome.block_orders,
            fallback_action="REJECT_NON_FRESH_QUERY",
            warnings=("FREE_ENERGY_OOD_THRESHOLD_EXCEEDED",),
            city_risk_flags=gate_outcome.city_risk_flags,
            is_new_city=gate_outcome.is_new_city,
        )

    # Empty recall set protection
    if not all_ids:
        return FusionOutcome(
            trace_id=intent.trace_id,
            status="EMPTY_RECALL",
            ood_rejected=False,
            free_energy=free_energy,
            config_hash=gate_outcome.config_hash,
            policy_revision=gate_outcome.policy_revision,
            ranked_ponds=(),
            probabilities=(),
            block_orders=gate_outcome.block_orders,
            fallback_action="SUGGEST_ALTERNATIVE_LAKE_OR_BOX_SPEC",
            warnings=("EMPTY_RECALL_CANDIDATE_POOL",),
            city_risk_flags=gate_outcome.city_risk_flags,
            is_new_city=gate_outcome.is_new_city,
        )

    shippable_set = set(gate_outcome.shippable_pond_ids)
    shippable_ids = [pid for pid in all_ids if pid in shippable_set]

    # All recalled candidates blocked by heatwave/oxygen embargo gate
    if not shippable_ids:
        return FusionOutcome(
            trace_id=intent.trace_id,
            status="ALL_EMBARGO_BLOCKED",
            ood_rejected=False,
            free_energy=free_energy,
            config_hash=gate_outcome.config_hash,
            policy_revision=gate_outcome.policy_revision,
            ranked_ponds=(),
            probabilities=(),
            block_orders=gate_outcome.block_orders,
            fallback_action="SUGGEST_FROZEN_OR_DEFERRED_DELIVERY",
            warnings=("ALL_CANDIDATES_BLOCKED_BY_EMBARGO_GATE",),
            city_risk_flags=gate_outcome.city_risk_flags,
            is_new_city=gate_outcome.is_new_city,
        )

    # Channel-wise Z-Score standardization over shippable pool
    bm25_vec = [bm25_raw.get(pid, 0.0) for pid in shippable_ids]
    cos_vec = [vec_raw.get(pid, 0.0) for pid in shippable_ids]
    z_bm25_list = zscore_normalize(bm25_vec)
    z_cos_list = zscore_normalize(cos_vec)

    scored_rows: list[tuple[float, FusedPondItem]] = []
    for idx, pid in enumerate(shippable_ids):
        pond = ponds_by_id[pid]
        z_bm25 = z_bm25_list[idx]
        z_cos = z_cos_list[idx]

        rrf_bm25 = 1.0 / (config.rrf_k + bm25_rank[pid]) if pid in bm25_rank else 0.0
        rrf_vec = 1.0 / (config.rrf_k + vec_rank[pid]) if pid in vec_rank else 0.0
        rrf_total = rrf_bm25 + rrf_vec

        ips_weight = compute_ips_weight(
            hist_pos=pond.hist_pos,
            eta=config.ips_eta,
            min_propensity=config.ips_min_propensity,
        )
        raw_ctr = pond.hist_clicks / max(1, pond.hist_impressions)
        ips_debiased_ctr = min(1.5, raw_ctr * ips_weight)

        fused_logit = (
            config.zscore_bm25_weight * z_bm25
            + config.zscore_vec_weight * z_cos
            + config.rrf_weight * (rrf_total * 20.0)
            + config.ips_blend * ips_debiased_ctr
        )

        gate_eval = gate_outcome.evaluations.get(pid)
        ice_pack = gate_eval.ice_pack_required if gate_eval else False
        verdict = gate_eval.verdict if gate_eval else "ALLOW"
        risk_flags = gate_eval.risk_flags if gate_eval else ()

        placeholder = FusedPondItem(
            pond_id=pid,
            title=pond.title,
            lake_origin=pond.lake_origin,
            male_liang=pond.male_liang,
            female_liang=pond.female_liang,
            box_count=pond.box_count,
            raw_bm25=bm25_raw.get(pid, 0.0),
            raw_vec_score=vec_raw.get(pid, 0.0),
            zscore_bm25=z_bm25,
            zscore_vec=z_cos,
            rrf_score=rrf_total,
            ips_weight=ips_weight,
            ips_debiased_ctr=ips_debiased_ctr,
            fused_logit=fused_logit,
            selection_probability=0.0,
            rank=0,
            ice_pack_required=ice_pack,
            gate_verdict=verdict,
            config_hash=gate_outcome.config_hash,
            risk_flags=risk_flags,
        )
        scored_rows.append((fused_logit, placeholder))

    scored_rows.sort(key=lambda row: (-row[0], row[1].pond_id))
    ordered_logits = [row[0] for row in scored_rows]
    # Numerically stable max-shift Softmax
    probs = max_shift_softmax(ordered_logits, temperature=config.softmax_temperature)

    final_items = tuple(
        FusedPondItem(
            pond_id=item.pond_id,
            title=item.title,
            lake_origin=item.lake_origin,
            male_liang=item.male_liang,
            female_liang=item.female_liang,
            box_count=item.box_count,
            raw_bm25=item.raw_bm25,
            raw_vec_score=item.raw_vec_score,
            zscore_bm25=item.zscore_bm25,
            zscore_vec=item.zscore_vec,
            rrf_score=item.rrf_score,
            ips_weight=item.ips_weight,
            ips_debiased_ctr=item.ips_debiased_ctr,
            fused_logit=item.fused_logit,
            selection_probability=prob,
            rank=rank,
            ice_pack_required=item.ice_pack_required,
            gate_verdict=item.gate_verdict,
            config_hash=item.config_hash,
            risk_flags=item.risk_flags,
        )
        for rank, ((_, item), prob) in enumerate(zip(scored_rows, probs), start=1)
    )

    return FusionOutcome(
        trace_id=intent.trace_id,
        status="SHIPPABLE",
        ood_rejected=False,
        free_energy=free_energy,
        config_hash=gate_outcome.config_hash,
        policy_revision=gate_outcome.policy_revision,
        ranked_ponds=final_items,
        probabilities=tuple(probs),
        block_orders=gate_outcome.block_orders,
        fallback_action="",
        warnings=gate_outcome.warnings,
        city_risk_flags=gate_outcome.city_risk_flags,
        is_new_city=gate_outcome.is_new_city,
    )
