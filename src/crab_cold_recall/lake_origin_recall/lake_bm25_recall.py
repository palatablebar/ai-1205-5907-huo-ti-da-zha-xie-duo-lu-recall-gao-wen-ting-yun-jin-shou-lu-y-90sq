"""Okapi BM25 lexical recall engine over crab lake origins and pond attributes."""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Iterable

from crab_cold_recall.crab_intent_parser.contracts import CrabQueryIntent
from crab_cold_recall.lake_origin_recall.contracts import (
    CrabPondProfile,
    LakeRecallBatch,
    LakeRecallCandidate,
    PolicyBindingState,
)

_SPLIT_RE = re.compile(r"[\s,，、/|;；]+")


def tokenize_pond_document(pond: CrabPondProfile) -> list[str]:
    """Build searchable lexical token list for a crab pond record."""
    parts: list[str] = [
        pond.lake_origin,
        pond.sub_area,
        pond.gift_tier,
        f"{pond.box_count}只",
        *pond.tags,
    ]
    if pond.male_liang > 0:
        parts.append(f"公{pond.male_liang:.1f}两")
    if pond.female_liang > 0:
        parts.append(f"母{pond.female_liang:.1f}两")
    combined = " ".join(parts + [pond.title]).lower()

    tokens: list[str] = []
    for chunk in _SPLIT_RE.split(combined):
        item = chunk.strip()
        if not item:
            continue
        tokens.append(item)
        if len(item) >= 2 and any("\u4e00" <= ch <= "\u9fff" for ch in item):
            for idx in range(len(item) - 1):
                tokens.append(item[idx : idx + 2])
    return tokens


class LakeBm25Index:
    """In-memory Okapi BM25 index bound to active embargo policy hash."""

    def __init__(self, k1: float = 1.4, b: float = 0.65) -> None:
        self.k1 = k1
        self.b = b
        self._ponds: list[CrabPondProfile] = []
        self._doc_tf: list[Counter[str]] = []
        self._doc_len: list[int] = []
        self._df: Counter[str] = Counter()
        self._avg_dl: float = 0.0

    def rebuild(self, ponds: Iterable[CrabPondProfile]) -> int:
        """Index pond inventory and compute corpus DF statistics."""
        self._ponds = list(ponds)
        self._doc_tf = []
        self._doc_len = []
        self._df = Counter()

        for pond in self._ponds:
            tokens = tokenize_pond_document(pond)
            tf = Counter(tokens)
            self._doc_tf.append(tf)
            self._doc_len.append(len(tokens))
            for term in tf.keys():
                self._df[term] += 1

        total_len = sum(self._doc_len)
        self._avg_dl = (total_len / len(self._ponds)) if self._ponds else 0.0
        return len(self._ponds)

    def _idf(self, term: str) -> float:
        n_docs = len(self._ponds)
        df = self._df.get(term, 0)
        if n_docs == 0 or df == 0:
            return 0.0
        return math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))

    def search(
        self,
        intent: CrabQueryIntent,
        binding: PolicyBindingState,
        top_k: int = 10,
        include_suspended: bool = False,
    ) -> LakeRecallBatch:
        """Score ponds with BM25 and tag/filter suspended lakes under  binding."""
        if not self._ponds or top_k <= 0:
            return LakeRecallBatch(
                trace_id=intent.trace_id,
                candidates=(),
                config_hash=binding.config_hash,
                policy_revision=binding.policy_revision,
                empty_reason="EMPTY_POND_INDEX",
            )

        query_terms = list(intent.normalized_tokens)
        if intent.lake_preference and intent.lake_preference not in query_terms:
            query_terms.append(intent.lake_preference)

        if not query_terms:
            return LakeRecallBatch(
                trace_id=intent.trace_id,
                candidates=(),
                config_hash=binding.config_hash,
                policy_revision=binding.policy_revision,
                empty_reason="EMPTY_QUERY_TOKENS",
            )

        blocked_set = set(binding.blocked_lakes)
        scored: list[tuple[float, CrabPondProfile, tuple[str, ...], bool]] = []
        suspended_filtered = 0

        for idx, pond in enumerate(self._ponds):
            is_suspended = pond.lake_origin in blocked_set
            if is_suspended and not include_suspended:
                suspended_filtered += 1
                continue

            tf = self._doc_tf[idx]
            dl = self._doc_len[idx]
            norm_dl = dl / self._avg_dl if self._avg_dl > 0 else 1.0
            score = 0.0
            matched: list[str] = []

            for term in query_terms:
                freq = tf.get(term, 0)
                if freq <= 0:
                    continue
                matched.append(term)
                idf = self._idf(term)
                denom = freq + self.k1 * (1.0 - self.b + self.b * norm_dl)
                score += idf * ((freq * (self.k1 + 1.0)) / max(denom, 1e-9))

            if intent.lake_preference and pond.lake_origin == intent.lake_preference and score > 0:
                score += 1.25

            if score > 0.0:
                scored.append((score, pond, tuple(dict.fromkeys(matched)), is_suspended))

        scored.sort(key=lambda item: (-item[0], item[1].pond_id))
        top_hits = scored[:top_k]

        candidates = tuple(
            LakeRecallCandidate(
                pond=pond,
                bm25_score=score,
                rank=rank,
                matched_terms=matched,
                config_hash=binding.config_hash,
                policy_revision=binding.policy_revision,
                lake_suspended=is_suspended,
            )
            for rank, (score, pond, matched, is_suspended) in enumerate(top_hits, start=1)
        )

        empty_reason = ""
        if not candidates:
            empty_reason = (
                "ALL_MATCHES_LAKE_SUSPENDED"
                if suspended_filtered > 0
                else "NO_LEXICAL_MATCH"
            )

        return LakeRecallBatch(
            trace_id=intent.trace_id,
            candidates=candidates,
            config_hash=binding.config_hash,
            policy_revision=binding.policy_revision,
            filtered_suspended_count=suspended_filtered,
            empty_reason=empty_reason,
        )
