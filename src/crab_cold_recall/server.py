"""Stdlib ThreadingHTTPServer exposing crab recall, embargo updates, and ledger APIs."""

from __future__ import annotations

import json
import os
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from crab_cold_recall.cli import (
    CrabRuntime,
    build_crab_runtime,
    execute_recall_pipeline,
)
from crab_cold_recall.core.crab_wal_db import OptimisticLockConflictError
from crab_cold_recall.embargo_policy_store.contracts import (
    InvalidEmbargoWindowError,
    PolicyRollbackCommand,
    PolicyUpdateCommand,
)

ROUTE_TABLE: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "summary": "Liveness and active policy hash"},
    {"method": "GET", "path": "/routes", "summary": "Registered HTTP API routes"},
    {"method": "POST", "path": "/api/v1/crab/recall", "summary": "Multi-path recall & embargo gate"},
    {"method": "POST", "path": "/api/v1/crab/embargo/update", "summary": "WAL optimistic embargo update"},
    {"method": "POST", "path": "/api/v1/crab/embargo/rollback", "summary": "WAL optimistic embargo rollback"},
    {"method": "GET", "path": "/api/v1/crab/ledger/recent", "summary": "Recent recall & block-order ledger"},
)


class CrabRecallHttpHandler(BaseHTTPRequestHandler):
    """HTTP request handler backed by a shared ThreadingHTTPServer CrabRuntime."""

    server_version = "CrabColdRecallHTTP/0.1"

    @property
    def runtime(self) -> CrabRuntime:
        return self.server.crab_runtime  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON request body must be an object")
        return data

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/healthz":
            active = self.runtime.policy_store.get_active_policy()
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "service": "crab-cold-recall",
                    "journal_mode": self.runtime.db.journal_mode(),
                    "policy_revision": active.revision,
                    "config_hash": active.config_hash,
                },
            )
            return

        if parsed.path == "/routes":
            self._send_json(HTTPStatus.OK, {"routes": list(ROUTE_TABLE)})
            return

        if parsed.path == "/api/v1/crab/ledger/recent":
            params = parse_qs(parsed.query)
            try:
                limit = int(params.get("limit", ["20"])[0])
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid limit parameter"})
                return
            entries = [rec.to_dict() for rec in self.runtime.ledger.list_recent(limit=limit)]
            blocks = self.runtime.ledger.list_block_orders(limit=limit)
            self._send_json(
                HTTPStatus.OK,
                {
                    "bound_config_hash": self.runtime.ledger.bound_config_hash,
                    "policy_revision": self.runtime.ledger.policy_revision,
                    "entry_count": len(entries),
                    "entries": entries,
                    "block_orders": blocks,
                },
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {parsed.path}"})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        try:
            body = self._read_json_body()
        except (ValueError, json.JSONDecodeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid JSON body: {exc}"})
            return

        if parsed.path == "/api/v1/crab/recall":
            query_text = str(body.get("query", ""))
            dest_city = str(body.get("dest_city", "上海"))
            requested_boxes = int(body.get("requested_boxes", 1))
            eval_time_utc = str(body.get("eval_time_utc", ""))
            trace_id = str(body.get("trace_id", ""))
            top_k = int(body.get("top_k", 10))
            result = execute_recall_pipeline(
                runtime=self.runtime,
                query_text=query_text,
                dest_city=dest_city,
                requested_boxes=requested_boxes,
                eval_time_utc=eval_time_utc,
                trace_id=trace_id,
                top_k=top_k,
            )
            self._send_json(HTTPStatus.OK, result)
            return

        if parsed.path == "/api/v1/crab/embargo/update":
            if "expected_revision" not in body:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Missing required field: expected_revision"},
                )
                return
            try:
                cmd = PolicyUpdateCommand(
                    expected_revision=int(body["expected_revision"]),
                    add_embargo_cities=tuple(body.get("add_embargo_cities", ())),
                    remove_embargo_cities=tuple(body.get("remove_embargo_cities", ())),
                    city_temp_overrides={
                        str(k): float(v)
                        for k, v in dict(body.get("city_temp_overrides", {})).items()
                    },
                    blocked_lakes=(
                        tuple(str(x) for x in body["blocked_lakes"])
                        if "blocked_lakes" in body and body["blocked_lakes"] is not None
                        else None
                    ),
                    heatwave_temp_c=(
                        float(body["heatwave_temp_c"])
                        if body.get("heatwave_temp_c") is not None
                        else None
                    ),
                    min_oxygen_mg_l=(
                        float(body["min_oxygen_mg_l"])
                        if body.get("min_oxygen_mg_l") is not None
                        else None
                    ),
                    dead_crab_claim_threshold=(
                        float(body["dead_crab_claim_threshold"])
                        if body.get("dead_crab_claim_threshold") is not None
                        else None
                    ),
                    circuit_open=(
                        bool(body["circuit_open"])
                        if body.get("circuit_open") is not None
                        else None
                    ),
                    note=str(body.get("note", "http_api_update")),
                )
                receipt = self.runtime.policy_store.update_embargo_policy(cmd)
                self._send_json(HTTPStatus.OK, receipt.to_dict())
            except InvalidEmbargoWindowError as exc:
                # Whole publish rejected: WAL tx rolled back, old revision and subscriber
                # config_hash fingerprints remain unchanged.
                self._send_json(
                    HTTPStatus.UNPROCESSABLE_ENTITY,
                    {
                        "error": str(exc),
                        "error_code": "INVALID_EMBARGO_WINDOW",
                        "reason": exc.reason,
                        "city": exc.city,
                        "window_start_utc": exc.window_start_utc,
                        "window_end_utc": exc.window_end_utc,
                    },
                )
            except OptimisticLockConflictError as exc:
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {
                        "error": str(exc),
                        "expected_revision": exc.expected_revision,
                        "actual_revision": exc.actual_revision,
                    },
                )
            except (TypeError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        if parsed.path == "/api/v1/crab/embargo/rollback":
            if "expected_revision" not in body or "target_revision" not in body:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Missing expected_revision or target_revision"},
                )
                return
            try:
                cmd = PolicyRollbackCommand(
                    expected_revision=int(body["expected_revision"]),
                    target_revision=int(body["target_revision"]),
                    note=str(body.get("note", "http_api_rollback")),
                )
                receipt = self.runtime.policy_store.rollback_embargo_policy(cmd)
                self._send_json(HTTPStatus.OK, receipt.to_dict())
            except OptimisticLockConflictError as exc:
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {
                        "error": str(exc),
                        "expected_revision": exc.expected_revision,
                        "actual_revision": exc.actual_revision,
                    },
                )
            except KeyError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {parsed.path}"})


def create_crab_http_server(
    host: str = "0.0.0.0",
    port: int = 8000,
    db_path: str | Path | None = None,
) -> ThreadingHTTPServer:
    """Instantiate ThreadingHTTPServer wired to an initialized CrabRuntime."""
    resolved_db = Path(
        db_path
        or os.environ.get("CRAB_DB_PATH", "")
        or "/tmp/crab_recall_server.db"
    )
    runtime = build_crab_runtime(db_path=resolved_db)
    httpd = ThreadingHTTPServer((host, port), CrabRecallHttpHandler)
    httpd.crab_runtime = runtime  # type: ignore[attr-defined]
    return httpd


def main() -> None:
    """Start blocking HTTP server using CRAB_HOST / CRAB_PORT / CRAB_DB_PATH."""
    host = os.environ.get("CRAB_HOST", "0.0.0.0")
    port = int(os.environ.get("CRAB_PORT", "8000"))
    server = create_crab_http_server(host=host, port=port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
