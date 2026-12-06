"""Deterministic regex and lexicon extractor for Mid-Autumn crab queries."""

from __future__ import annotations

import re
import unicodedata
import uuid
from datetime import datetime, timezone

from crab_cold_recall.crab_intent_parser.contracts import (
    CrabQueryIntent,
    CrabQueryRequest,
    IntentAnomaly,
)

KNOWN_LAKES: tuple[str, ...] = (
    "阳澄湖",
    "固城湖",
    "兴化",
    "太湖",
    "洪泽湖",
    "高邮湖",
)

GIFT_TIER_KEYWORDS: dict[str, str] = {
    "商务": "商务礼盒",
    "黑金": "商务礼盒",
    "尊享": "尊享礼盒",
    "礼盒": "尊享礼盒",
    "品蟹": "尊享礼盒",
    "尝鲜": "家常尝鲜",
    "家常": "家常尝鲜",
    "实惠": "家常尝鲜",
    "聚餐": "家常尝鲜",
}

FRESH_DOMAIN_KEYWORDS: tuple[str, ...] = (
    "大闸蟹",
    "螃蟹",
    "蟹",
    "公蟹",
    "母蟹",
    "全公",
    "全母",
    "黄满",
    "膏肥",
    "红膏",
    "礼盒",
    "中秋",
    "阳澄湖",
    "固城湖",
    "兴化",
    "太湖",
    "洪泽湖",
    "高邮湖",
    "活蟹",
    "冷链",
)

NON_FRESH_OOD_KEYWORDS: tuple[str, ...] = (
    "手机壳",
    "iphone",
    "蓝牙",
    "耳机",
    "乙醇",
    "硫酸",
    "机械键盘",
    "磁吸",
    "充电宝",
    "电脑",
    "路由器",
    "桶装",
)

_MALE_PREFIX_RE = re.compile(r"(?<!两)公\s*(-?\d+(?:\.\d+)?)\s*两")
_MALE_SUFFIX_RE = re.compile(r"(?<![公母\d.])(-?\d+(?:\.\d+)?)\s*两公")
_FEMALE_PREFIX_RE = re.compile(r"(?<!两)母\s*(-?\d+(?:\.\d+)?)\s*两")
_FEMALE_SUFFIX_RE = re.compile(r"(?<![公母\d.])(-?\d+(?:\.\d+)?)\s*两母")
_BOX_COUNT_RE = re.compile(r"(\d+)\s*(只|对)")
_TOKEN_SPLIT_RE = re.compile(r"[\s,，、/|;；]+")

MIN_VALID_LIANG = 1.5
MAX_VALID_LIANG = 7.0
MIN_VALID_BOX_COUNT = 2
MAX_VALID_BOX_COUNT = 24


def tokenize_crab_text(text: str) -> tuple[str, ...]:
    """Produce normalized lexical tokens combining domain phrases and character bigrams."""
    normalized = unicodedata.normalize("NFKC", text).strip().lower()
    if not normalized:
        return ()
    tokens: list[str] = []
    for lake in KNOWN_LAKES:
        if lake in normalized:
            tokens.append(lake)
    for kw in FRESH_DOMAIN_KEYWORDS:
        if kw.lower() in normalized:
            tokens.append(kw.lower())
    for raw_part in _TOKEN_SPLIT_RE.split(normalized):
        part = raw_part.strip()
        if not part:
            continue
        tokens.append(part)
        if len(part) >= 2 and any("\u4e00" <= ch <= "\u9fff" for ch in part):
            for idx in range(len(part) - 1):
                tokens.append(part[idx : idx + 2])
    deduped = list(dict.fromkeys(tokens))
    return tuple(deduped)


def _extract_weight(
    prefix_pattern: re.Pattern[str],
    suffix_pattern: re.Pattern[str],
    text: str,
    field_name: str,
    anomalies: list[IntentAnomaly],
) -> float | None:
    match = prefix_pattern.search(text) or suffix_pattern.search(text)
    if not match:
        return None
    raw_num = match.group(1)
    try:
        value = float(raw_num)
    except (TypeError, ValueError):
        anomalies.append(
            IntentAnomaly(
                code="UNPARSEABLE_WEIGHT",
                field_name=field_name,
                raw_value=str(raw_num),
                detail="Weight token cannot be converted to float",
            )
        )
        return None
    if value < MIN_VALID_LIANG or value > MAX_VALID_LIANG:
        anomalies.append(
            IntentAnomaly(
                code="INVALID_WEIGHT_SPEC",
                field_name=field_name,
                raw_value=f"{value}两",
                detail=f"Weight must be within [{MIN_VALID_LIANG}, {MAX_VALID_LIANG}] liang",
            )
        )
        return None
    return round(value, 2)


def _normalize_eval_timestamp(
    raw_ts: str,
    anomalies: list[IntentAnomaly],
) -> str:
    cleaned = raw_ts.strip()
    if not cleaned:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    candidate = cleaned[:-1] + "+00:00" if cleaned.endswith("Z") else cleaned
    try:
        dt = datetime.fromisoformat(candidate)
    except ValueError:
        anomalies.append(
            IntentAnomaly(
                code="INVALID_TIMESTAMP",
                field_name="eval_time_utc",
                raw_value=cleaned,
                detail="Malformed ISO-8601 timestamp; fell back to current UTC",
            )
        )
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _compute_domain_signal(normalized_text: str, has_spec: bool) -> float:
    lower_text = normalized_text.lower()
    fresh_hits = sum(1 for kw in FRESH_DOMAIN_KEYWORDS if kw.lower() in lower_text)
    ood_hits = sum(1 for kw in NON_FRESH_OOD_KEYWORDS if kw.lower() in lower_text)
    raw_score = 0.22 * fresh_hits + (0.25 if has_spec else 0.0) - 0.55 * ood_hits
    return max(0.0, min(1.0, raw_score))


def extract_crab_intent(request: CrabQueryRequest) -> CrabQueryIntent:
    """Parse raw Mid-Autumn crab query into structured intent with anomaly flags."""
    anomalies: list[IntentAnomaly] = []
    for issue in request.validate_basic():
        anomalies.append(
            IntentAnomaly(
                code=issue,
                field_name="request",
                raw_value=request.query_text,
                detail=f"Structural request validation warning: {issue}",
            )
        )

    normalized_text = unicodedata.normalize("NFKC", request.query_text).strip()
    lake_pref = next((lake for lake in KNOWN_LAKES if lake in normalized_text), None)

    male_liang = _extract_weight(
        _MALE_PREFIX_RE, _MALE_SUFFIX_RE, normalized_text, "male_liang", anomalies
    )
    female_liang = _extract_weight(
        _FEMALE_PREFIX_RE, _FEMALE_SUFFIX_RE, normalized_text, "female_liang", anomalies
    )

    box_count: int | None = None
    box_match = _BOX_COUNT_RE.search(normalized_text)
    if box_match:
        raw_count = int(box_match.group(1))
        unit = box_match.group(2)
        computed = raw_count * 2 if unit == "对" else raw_count
        if MIN_VALID_BOX_COUNT <= computed <= MAX_VALID_BOX_COUNT:
            box_count = computed
        else:
            anomalies.append(
                IntentAnomaly(
                    code="INVALID_BOX_COUNT",
                    field_name="box_count",
                    raw_value=box_match.group(0),
                    detail=f"Box crab count {computed} outside [{MIN_VALID_BOX_COUNT}, {MAX_VALID_BOX_COUNT}]",
                )
            )

    gift_tier = next(
        (tier for kw, tier in GIFT_TIER_KEYWORDS.items() if kw in normalized_text),
        None,
    )

    eval_time_utc = _normalize_eval_timestamp(request.eval_time_utc, anomalies)
    requested_boxes = request.requested_boxes if request.requested_boxes > 0 else 1
    if request.requested_boxes <= 0:
        anomalies.append(
            IntentAnomaly(
                code="INVALID_REQUESTED_BOXES",
                field_name="requested_boxes",
                raw_value=str(request.requested_boxes),
                detail="Requested boxes <= 0; defaulted to 1",
            )
        )

    has_spec = any(v is not None for v in (lake_pref, male_liang, female_liang, box_count))
    domain_signal = _compute_domain_signal(normalized_text, has_spec)
    trace_id = request.trace_id.strip() or f"crab-{uuid.uuid4().hex[:12]}"
    tokens = tokenize_crab_text(normalized_text)

    return CrabQueryIntent(
        trace_id=trace_id,
        raw_query=normalized_text,
        normalized_tokens=tokens,
        lake_preference=lake_pref,
        male_liang=male_liang,
        female_liang=female_liang,
        box_count=box_count,
        gift_tier=gift_tier,
        dest_city=request.dest_city.strip() or "上海",
        requested_boxes=requested_boxes,
        eval_time_utc=eval_time_utc,
        domain_signal_strength=domain_signal,
        degraded=len(anomalies) > 0,
        anomalies=tuple(anomalies),
    )
