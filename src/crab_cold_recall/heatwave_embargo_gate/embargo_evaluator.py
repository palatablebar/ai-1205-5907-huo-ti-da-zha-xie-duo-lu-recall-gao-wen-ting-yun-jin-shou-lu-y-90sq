"""Embargo gate evaluator: explicit priority arbitration & half-open UTC windows."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Iterable

from crab_cold_recall.crab_intent_parser.contracts import CrabQueryIntent
from crab_cold_recall.heatwave_embargo_gate.contracts import (
    BlockOrder,
    CityHeatwaveWindow,
    EmbargoEvaluation,
    EmbargoRuleSpec,
    GateBatchOutcome,
)
from crab_cold_recall.lake_origin_recall.contracts import CrabPondProfile


def parse_utc_timestamp(raw_ts: str) -> datetime:
    """Parse ISO-8601 timestamp and normalize to timezone-aware UTC datetime."""
    cleaned = raw_ts.strip()
    if not cleaned:
        raise ValueError("Empty UTC timestamp string")
    iso_str = cleaned[:-1] + "+00:00" if cleaned.endswith("Z") else cleaned
    dt = datetime.fromisoformat(iso_str)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def is_in_half_open_utc_window(
    eval_ts: str | datetime,
    window_start_utc: str | datetime,
    window_end_utc: str | datetime,
) -> bool:
    """Check half-open UTC interval start <= t < end."""
    eval_dt = parse_utc_timestamp(eval_ts) if isinstance(eval_ts, str) else eval_ts.astimezone(timezone.utc)
    start_dt = (
        parse_utc_timestamp(window_start_utc)
        if isinstance(window_start_utc, str)
        else window_start_utc.astimezone(timezone.utc)
    )
    end_dt = (
        parse_utc_timestamp(window_end_utc)
        if isinstance(window_end_utc, str)
        else window_end_utc.astimezone(timezone.utc)
    )
    if end_dt <= start_dt:
        raise ValueError(
            f"Invalid half-open UTC window: end ({end_dt.isoformat()}) <= start ({start_dt.isoformat()})"
        )
    return start_dt <= eval_dt < end_dt


def arbitrate_matched_rules(matched_rules: Iterable[EmbargoRuleSpec]) -> EmbargoRuleSpec:
    """Select winning rule by explicit (-priority, rule_id) order."""
    ordered = sorted(matched_rules, key=lambda rule: (-rule.priority, rule.rule_id))
    if not ordered:
        raise ValueError("Cannot arbitrate an empty matched_rules collection")
    return ordered[0]


def evaluate_pond_against_policy(
    pond: CrabPondProfile,
    intent: CrabQueryIntent,
    policy: dict[str, Any],
    config_hash: str,
) -> tuple[EmbargoEvaluation, BlockOrder | None]:
    """Evaluate all embargo criteria on a pond and arbitrate conflicts by priority."""
    rules_by_id: dict[str, EmbargoRuleSpec] = {
        spec.rule_id: spec
        for spec in (EmbargoRuleSpec.from_dict(r) for r in policy.get("rules", []))
    }

    heatwave_temp_c = float(policy.get("heatwave_temp_c", 37.0))
    advisory_temp_c = float(policy.get("advisory_temp_c", 33.0))
    max_water_temp_c = float(policy.get("max_water_temp_c", 29.5))
    min_oxygen_mg_l = float(policy.get("min_oxygen_mg_l", 5.0))
    max_transit_hours = float(policy.get("max_live_transit_hours", 36.0))
    circuit_open = bool(policy.get("circuit_open", False))

    city_temps: dict[str, float] = {
        str(k): float(v) for k, v in dict(policy.get("city_ambient_temps_c", {})).items()
    }
    ambient_temp_c = city_temps.get(intent.dest_city, 28.0)

    eval_dt = parse_utc_timestamp(intent.eval_time_utc)
    in_heatwave_window = False
    for raw_win in policy.get("embargo_cities", []):
        win = CityHeatwaveWindow.from_dict(raw_win)
        if win.city != intent.dest_city:
            continue
        if is_in_half_open_utc_window(eval_dt, win.window_start_utc, win.window_end_utc):
            in_heatwave_window = True
            ambient_temp_c = max(ambient_temp_c, win.forecast_temp_c)

    transit_hours = float(pond.transit_hours_by_city.get(intent.dest_city, 30.0))

    matched: list[EmbargoRuleSpec] = []

    def _add_rule(rule_id: str, default_priority: int, default_verdict: str, default_reason: str) -> None:
        spec = rules_by_id.get(rule_id)
        if spec is None:
            spec = EmbargoRuleSpec(
                rule_id=rule_id,
                priority=default_priority,
                verdict=default_verdict,
                block_reason=default_reason,
            )
        matched.append(spec)

    if in_heatwave_window or ambient_temp_c >= heatwave_temp_c:
        _add_rule("P1_EXTREME_HEATWAVE", 100, "BLOCK", "OVERHEAT_EMBARGO")
    if circuit_open:
        _add_rule("P5_CIRCUIT_BREAKER_HOLD", 95, "BLOCK", "CIRCUIT_BREAKER_BLOCK")
    if pond.dissolved_oxygen_mg_l < min_oxygen_mg_l:
        _add_rule("P2_OXYGEN_DEFICIT", 90, "BLOCK", "OXYGEN_STARVATION_BLOCK")
    if pond.water_temp_c > max_water_temp_c:
        _add_rule("P3_WATER_TEMP_SPIKE", 85, "BLOCK", "WATER_TEMP_OVERHEAT_BLOCK")
    if transit_hours > max_transit_hours:
        _add_rule("P4_TRANSIT_DURATION_CAP", 80, "BLOCK", "TRANSIT_TIMEOUT_BLOCK")
    if advisory_temp_c <= ambient_temp_c < heatwave_temp_c:
        _add_rule("P6_HEAT_ADVISORY_ICEPACK", 60, "ALLOW_WITH_ICE_PACK", "HEAT_ADVISORY_ICE_PACK")
    if pond.daily_quota_boxes < intent.requested_boxes:
        _add_rule("P7_QUOTA_SHORTFALL", 50, "BLOCK", "QUOTA_EXCEEDED_BLOCK")

    if not matched:
        eval_record = EmbargoEvaluation(
            pond_id=pond.pond_id,
            verdict="ALLOW",
            shippable=True,
            ice_pack_required=False,
            winning_rule_id="NONE",
            winning_priority=0,
            block_reason="CLEAR",
            matched_rule_ids=(),
            transit_hours=transit_hours,
            ambient_temp_c=ambient_temp_c,
            config_hash=config_hash,
        )
        return eval_record, None

    winner = arbitrate_matched_rules(matched)
    ordered_ids = tuple(
        r.rule_id for r in sorted(matched, key=lambda rule: (-rule.priority, rule.rule_id))
    )
    shippable = winner.verdict != "BLOCK"
    ice_pack_required = winner.verdict == "ALLOW_WITH_ICE_PACK"

    eval_record = EmbargoEvaluation(
        pond_id=pond.pond_id,
        verdict=winner.verdict,
        shippable=shippable,
        ice_pack_required=ice_pack_required,
        winning_rule_id=winner.rule_id,
        winning_priority=winner.priority,
        block_reason=winner.block_reason,
        matched_rule_ids=ordered_ids,
        transit_hours=transit_hours,
        ambient_temp_c=ambient_temp_c,
        config_hash=config_hash,
    )

    if shippable:
        return eval_record, None

    block_order = BlockOrder(
        block_order_id=f"blk-{uuid.uuid4().hex[:10]}",
        trace_id=intent.trace_id,
        pond_id=pond.pond_id,
        dest_city=intent.dest_city,
        winning_rule_id=winner.rule_id,
        winning_priority=winner.priority,
        block_reason=winner.block_reason,
        matched_rule_ids=ordered_ids,
        ambient_temp_c=ambient_temp_c,
        dissolved_oxygen_mg_l=pond.dissolved_oxygen_mg_l,
        water_temp_c=pond.water_temp_c,
        transit_hours=transit_hours,
        config_hash=config_hash,
        created_at_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    return eval_record, block_order


def evaluate_pond_batch(
    ponds: Iterable[CrabPondProfile],
    intent: CrabQueryIntent,
    policy: dict[str, Any],
    config_hash: str,
    policy_revision: int,
    candidate_config_hashes: Iterable[str] = (),
) -> GateBatchOutcome:
    """Evaluate embargo gate across candidate ponds and collect block orders."""
    warnings: list[str] = []
    hash_mismatch = False
    for chash in candidate_config_hashes:
        if chash and chash != "bootstrap-pending" and chash != config_hash:
            hash_mismatch = True
            warnings.append(f"POLICY_HASH_MISMATCH:candidate={chash},gate={config_hash}")

    evaluations: dict[str, EmbargoEvaluation] = {}
    shippable_ids: list[str] = []
    block_orders: list[BlockOrder] = []

    seen_ids: set[str] = set()
    for pond in ponds:
        if pond.pond_id in seen_ids:
            continue
        seen_ids.add(pond.pond_id)
        eval_item, block_order = evaluate_pond_against_policy(
            pond=pond,
            intent=intent,
            policy=policy,
            config_hash=config_hash,
        )
        evaluations[pond.pond_id] = eval_item
        if eval_item.shippable:
            shippable_ids.append(pond.pond_id)
        if block_order is not None:
            block_orders.append(block_order)

    return GateBatchOutcome(
        trace_id=intent.trace_id,
        dest_city=intent.dest_city,
        eval_time_utc=intent.eval_time_utc,
        config_hash=config_hash,
        policy_revision=policy_revision,
        shippable_pond_ids=tuple(shippable_ids),
        evaluations=evaluations,
        block_orders=tuple(block_orders),
        hash_mismatch_detected=hash_mismatch,
        warnings=tuple(dict.fromkeys(warnings)),
    )
