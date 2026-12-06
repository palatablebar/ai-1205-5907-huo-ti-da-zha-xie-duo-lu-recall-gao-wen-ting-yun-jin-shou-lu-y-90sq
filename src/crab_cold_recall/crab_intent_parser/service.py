"""Service facade for M1 crab query intent extraction."""

from __future__ import annotations

from typing import Any, Iterable

from crab_cold_recall.crab_intent_parser.contracts import (
    CrabQueryIntent,
    CrabQueryRequest,
)
from crab_cold_recall.crab_intent_parser.intent_extractor import extract_crab_intent


class CrabIntentParserService:
    """Stateless query intent parser with batch anomaly reporting."""

    def parse_request(self, request: CrabQueryRequest) -> CrabQueryIntent:
        """Parse a typed CrabQueryRequest into CrabQueryIntent."""
        return extract_crab_intent(request)

    def parse_raw(
        self,
        query_text: str,
        dest_city: str,
        requested_boxes: int = 1,
        eval_time_utc: str = "",
        trace_id: str = "",
    ) -> CrabQueryIntent:
        """Convenience entrypoint accepting primitive query fields."""
        req = CrabQueryRequest(
            query_text=query_text,
            dest_city=dest_city,
            requested_boxes=requested_boxes,
            eval_time_utc=eval_time_utc,
            trace_id=trace_id,
        )
        return self.parse_request(req)

    def parse_batch(
        self,
        requests: Iterable[CrabQueryRequest],
    ) -> dict[str, Any]:
        """Parse a sequence of requests and summarize degraded anomaly counts."""
        intents: list[CrabQueryIntent] = []
        degraded_count = 0
        anomaly_codes: dict[str, int] = {}
        for req in requests:
            intent = self.parse_request(req)
            intents.append(intent)
            if intent.degraded:
                degraded_count += 1
            for anomaly in intent.anomalies:
                anomaly_codes[anomaly.code] = anomaly_codes.get(anomaly.code, 0) + 1
        return {
            "total_queries": len(intents),
            "degraded_count": degraded_count,
            "anomaly_codes": anomaly_codes,
            "intents": intents,
        }
