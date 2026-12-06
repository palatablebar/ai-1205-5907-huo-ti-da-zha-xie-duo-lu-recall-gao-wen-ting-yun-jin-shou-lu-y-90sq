"""Data contracts for lake-origin lexical BM25 crab pond recall."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class CrabPondProfile:
    """Normalized inventory record for a live hairy crab aquaculture pond."""

    pond_id: str
    title: str
    lake_origin: str
    sub_area: str
    male_liang: float
    female_liang: float
    box_count: int
    gift_tier: str
    cold_chain_grade: float
    dissolved_oxygen_mg_l: float
    water_temp_c: float
    daily_quota_boxes: int
    transit_hours_by_city: dict[str, float]
    hist_clicks: int
    hist_impressions: int
    hist_pos: int
    tags: tuple[str, ...] = field(default_factory=tuple)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> CrabPondProfile:
        """Construct a CrabPondProfile from inventory JSON dictionary."""
        return cls(
            pond_id=str(raw["pond_id"]),
            title=str(raw["title"]),
            lake_origin=str(raw["lake_origin"]),
            sub_area=str(raw.get("sub_area", "")),
            male_liang=float(raw.get("male_liang", 0.0)),
            female_liang=float(raw.get("female_liang", 0.0)),
            box_count=int(raw.get("box_count", 8)),
            gift_tier=str(raw.get("gift_tier", "尊享礼盒")),
            cold_chain_grade=float(raw.get("cold_chain_grade", 0.9)),
            dissolved_oxygen_mg_l=float(raw.get("dissolved_oxygen_mg_l", 6.0)),
            water_temp_c=float(raw.get("water_temp_c", 25.0)),
            daily_quota_boxes=int(raw.get("daily_quota_boxes", 100)),
            transit_hours_by_city={
                str(k): float(v)
                for k, v in dict(raw.get("transit_hours_by_city", {})).items()
            },
            hist_clicks=int(raw.get("hist_clicks", 0)),
            hist_impressions=int(raw.get("hist_impressions", 1)),
            hist_pos=max(1, int(raw.get("hist_pos", 1))),
            tags=tuple(str(t) for t in raw.get("tags", ())),
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize pond profile back into JSON-compatible dictionary."""
        return {
            "pond_id": self.pond_id,
            "title": self.title,
            "lake_origin": self.lake_origin,
            "sub_area": self.sub_area,
            "male_liang": self.male_liang,
            "female_liang": self.female_liang,
            "box_count": self.box_count,
            "gift_tier": self.gift_tier,
            "cold_chain_grade": self.cold_chain_grade,
            "dissolved_oxygen_mg_l": self.dissolved_oxygen_mg_l,
            "water_temp_c": self.water_temp_c,
            "daily_quota_boxes": self.daily_quota_boxes,
            "transit_hours_by_city": dict(self.transit_hours_by_city),
            "hist_clicks": self.hist_clicks,
            "hist_impressions": self.hist_impressions,
            "hist_pos": self.hist_pos,
            "tags": list(self.tags),
        }


@dataclass(frozen=True)
class PolicyBindingState:
    """Bound embargo policy version metadata tracked by recall channel."""

    policy_revision: int
    config_hash: str
    blocked_lakes: tuple[str, ...] = field(default_factory=tuple)
    circuit_open: bool = False


@dataclass(frozen=True)
class LakeRecallCandidate:
    """Single pond hit returned by lexical BM25 lake-origin recall."""

    pond: CrabPondProfile
    bm25_score: float
    rank: int
    matched_terms: tuple[str, ...]
    config_hash: str
    policy_revision: int
    lake_suspended: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize candidate summary for telemetry and debugging."""
        return {
            "pond_id": self.pond.pond_id,
            "lake_origin": self.pond.lake_origin,
            "title": self.pond.title,
            "bm25_score": round(self.bm25_score, 6),
            "rank": self.rank,
            "matched_terms": list(self.matched_terms),
            "config_hash": self.config_hash,
            "policy_revision": self.policy_revision,
            "lake_suspended": self.lake_suspended,
        }


@dataclass(frozen=True)
class LakeRecallBatch:
    """Batch output from lake-origin BM25 recall bound to active config_hash."""

    trace_id: str
    candidates: tuple[LakeRecallCandidate, ...]
    config_hash: str
    policy_revision: int
    filtered_suspended_count: int = 0
    empty_reason: str = ""
