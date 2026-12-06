"""End-to-end integration tests for crab_cold_recall pipeline, CLI, and HTTP server."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from crab_cold_recall.cli import (
    build_crab_runtime,
    execute_recall_pipeline,
    main as cli_main,
)
from crab_cold_recall.embargo_policy_store import (
    PolicyRollbackCommand,
    PolicyUpdateCommand,
)
from crab_cold_recall.server import create_crab_http_server


class TestEndToEndWorkflow(unittest.TestCase):
    """Full workflow, >=3-module config_hash propagation, CLI, and live HTTP server tests."""

    def setUp(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp_dir.name)
        self.db_path = self.tmp_path / "e2e_crab.db"

    def tearDown(self) -> None:
        self._tmp_dir.cleanup()

    def test_full_pipeline_shippable_advisory_blocked_and_ood(self) -> None:
        runtime = build_crab_runtime(db_path=self.db_path)

        sh_res = execute_recall_pipeline(
            runtime,
            query_text="阳澄湖 公4.0两 母3.0两 8只 中秋礼盒",
            dest_city="上海",
            requested_boxes=2,
            eval_time_utc="2026-09-14T08:00:00Z",
        )
        self.assertEqual(sh_res["fusion"]["status"], "SHIPPABLE")
        self.assertEqual(sh_res["fusion"]["ranked_ponds"][0]["pond_id"], "YCH-EAST-01")
        self.assertFalse(sh_res["fusion"]["ranked_ponds"][0]["ice_pack_required"])

        gz_res = execute_recall_pipeline(
            runtime,
            query_text="固城湖 公4.0两 母3.0两 8只",
            dest_city="广州",
            requested_boxes=1,
            eval_time_utc="2026-09-14T10:00:00Z",
        )
        self.assertEqual(gz_res["fusion"]["status"], "SHIPPABLE")
        self.assertTrue(gz_res["fusion"]["ranked_ponds"][0]["ice_pack_required"])

        cq_res = execute_recall_pipeline(
            runtime,
            query_text="阳澄湖 公4.0两 母3.0两 8只",
            dest_city="重庆",
            requested_boxes=1,
            eval_time_utc="2026-09-14T12:00:00Z",
        )
        self.assertEqual(cq_res["fusion"]["status"], "ALL_EMBARGO_BLOCKED")
        self.assertGreater(len(cq_res["fusion"]["block_orders"]), 0)

        ood_res = execute_recall_pipeline(
            runtime,
            query_text="iPhone 16 磁吸防摔手机壳",
            dest_city="上海",
            requested_boxes=1,
            eval_time_utc="2026-09-14T08:00:00Z",
        )
        self.assertTrue(ood_res["fusion"]["ood_rejected"])
        self.assertEqual(ood_res["fusion"]["status"], "OOD_REJECTED")

    def test_cross_module_config_hash_propagation_publish_and_rollback(self) -> None:
        runtime = build_crab_runtime(db_path=self.db_path)
        rev1_hash = runtime.initial_receipt.config_hash

        # Publish revision 2: suspend 阳澄湖 + escalate 南京 to heatwave
        upd_receipt = runtime.policy_store.update_embargo_policy(
            PolicyUpdateCommand(
                expected_revision=1,
                blocked_lakes=("阳澄湖",),
                city_temp_overrides={"南京": 38.0},
                note="e2e_propagate_rev2",
            )
        )
        self.assertTrue(upd_receipt.all_synchronized())
        self.assertEqual(len(upd_receipt.subscriber_hashes), 3)
        self.assertNotEqual(upd_receipt.config_hash, rev1_hash)
        self.assertEqual(runtime.lake_recall.get_policy_binding().config_hash, upd_receipt.config_hash)
        self.assertEqual(runtime.embargo_gate.bound_config_hash, upd_receipt.config_hash)
        self.assertEqual(runtime.ledger.bound_config_hash, upd_receipt.config_hash)

        # Rollback to revision 1
        rb_receipt = runtime.policy_store.rollback_embargo_policy(
            PolicyRollbackCommand(expected_revision=2, target_revision=1, note="e2e_rollback")
        )
        self.assertTrue(rb_receipt.all_synchronized())
        self.assertEqual(runtime.lake_recall.get_policy_binding().blocked_lakes, ())
        self.assertEqual(runtime.ledger.bound_config_hash, rb_receipt.config_hash)

    def test_cli_demo_subcommand_exits_zero_and_emits_valid_json(self) -> None:
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli_main(["--db-path", str(self.tmp_path / "cli_demo.db"), "demo"])
        self.assertEqual(code, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["mode"], "demo")
        self.assertEqual(parsed["journal_mode"], "wal")
        self.assertTrue(parsed["policy_update_receipt"]["all_synchronized"])

    def test_cli_degraded_subcommand_exits_zero_and_covers_dirty_cases(self) -> None:
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli_main(["--db-path", str(self.tmp_path / "cli_deg.db"), "degraded"])
        self.assertEqual(code, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["mode"], "degraded")
        self.assertTrue(parsed["optimistic_lock_conflict_caught"])
        self.assertTrue(parsed["circuit_breaker_tripped"])
        self.assertEqual(len(parsed["dirty_cases"]), 6)

    def test_live_http_server_recall_embargo_update_and_ledger(self) -> None:
        server = create_crab_http_server(
            host="127.0.0.1",
            port=0,
            db_path=self.tmp_path / "http_e2e.db",
        )
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as resp:
                health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(resp.status, 200)
                self.assertEqual(health["status"], "ok")
                self.assertEqual(health["journal_mode"], "wal")

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/routes", timeout=3) as resp:
                routes = json.loads(resp.read().decode("utf-8"))
                paths = {r["path"] for r in routes["routes"]}
                self.assertIn("/api/v1/crab/recall", paths)
                self.assertIn("/api/v1/crab/embargo/update", paths)

            req_recall = urllib.request.Request(
                url=f"http://127.0.0.1:{port}/api/v1/crab/recall",
                data=json.dumps(
                    {
                        "query": "阳澄湖 公4.0两 母3.0两 8只 中秋礼盒",
                        "dest_city": "上海",
                        "requested_boxes": 2,
                        "eval_time_utc": "2026-09-14T08:00:00Z",
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_recall, timeout=3) as resp:
                recall_body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(recall_body["fusion"]["status"], "SHIPPABLE")

            req_upd = urllib.request.Request(
                url=f"http://127.0.0.1:{port}/api/v1/crab/embargo/update",
                data=json.dumps(
                    {
                        "expected_revision": 1,
                        "city_temp_overrides": {"上海": 38.5},
                        "note": "http_heatwave_test",
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_upd, timeout=3) as resp:
                upd_body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(upd_body["revision"], 2)
                self.assertTrue(upd_body["all_synchronized"])

            # Stale revision must return HTTP 409 Conflict
            req_conflict = urllib.request.Request(
                url=f"http://127.0.0.1:{port}/api/v1/crab/embargo/update",
                data=json.dumps({"expected_revision": 1, "note": "stale"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as err_ctx:
                urllib.request.urlopen(req_conflict, timeout=3)
            self.assertEqual(err_ctx.exception.code, 409)

            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/v1/crab/ledger/recent?limit=5",
                timeout=3,
            ) as resp:
                ledger_body = json.loads(resp.read().decode("utf-8"))
                self.assertGreaterEqual(ledger_body["entry_count"], 1)
                self.assertEqual(ledger_body["policy_revision"], 2)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_http_server_rollback_endpoint_restores_revision(self) -> None:
        server = create_crab_http_server(
            host="127.0.0.1",
            port=0,
            db_path=self.tmp_path / "http_rb.db",
        )
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            req_upd = urllib.request.Request(
                url=f"http://127.0.0.1:{port}/api/v1/crab/embargo/update",
                data=json.dumps({"expected_revision": 1, "heatwave_temp_c": 34.0}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_upd, timeout=3) as resp:
                self.assertEqual(resp.status, 200)

            req_rb = urllib.request.Request(
                url=f"http://127.0.0.1:{port}/api/v1/crab/embargo/rollback",
                data=json.dumps(
                    {"expected_revision": 2, "target_revision": 1, "note": "http_rb"}
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_rb, timeout=3) as resp:
                rb_body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(rb_body["revision"], 3)
                self.assertEqual(rb_body["status"], "ROLLED_BACK")
                self.assertTrue(rb_body["all_synchronized"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_http_inverted_window_returns_422_and_keeps_old_fingerprint(self) -> None:
        """Publishing an inverted window over HTTP yields 422 and preserves revision/hash."""
        server = create_crab_http_server(
            host="127.0.0.1",
            port=0,
            db_path=self.tmp_path / "http_inverted.db",
        )
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as resp:
                before = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(before["policy_revision"], 1)

            bad_payload = {
                "expected_revision": 1,
                "add_embargo_cities": [
                    {
                        "city": "西安",
                        "window_start_utc": "2026-09-25T00:00:00Z",
                        "window_end_utc": "2026-09-24T00:00:00Z",
                        "forecast_temp_c": 38.0,
                        "reason_note": "倒置窗",
                    }
                ],
                "note": "inverted_http_probe",
            }
            req_bad = urllib.request.Request(
                url=f"http://127.0.0.1:{port}/api/v1/crab/embargo/update",
                data=json.dumps(bad_payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as err_ctx:
                urllib.request.urlopen(req_bad, timeout=3)
            self.assertEqual(err_ctx.exception.code, 422)
            err_body = json.loads(err_ctx.exception.read().decode("utf-8"))
            self.assertEqual(err_body["error_code"], "INVALID_EMBARGO_WINDOW")
            self.assertEqual(err_body["city"], "西安")

            # Old revision and config_hash remain active; no broadcast happened.
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as resp:
                after = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(after["policy_revision"], 1)
            self.assertEqual(after["config_hash"], before["config_hash"])

            # A valid second window for an existing city publishes successfully.
            good_payload = {
                "expected_revision": 1,
                "add_embargo_cities": [
                    {
                        "city": "重庆",
                        "window_start_utc": "2026-09-20T00:00:00Z",
                        "window_end_utc": "2026-09-22T00:00:00Z",
                        "forecast_temp_c": 38.6,
                        "reason_note": "追加停运窗",
                    }
                ],
                "note": "second_cq_window",
            }
            req_good = urllib.request.Request(
                url=f"http://127.0.0.1:{port}/api/v1/crab/embargo/update",
                data=json.dumps(good_payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_good, timeout=3) as resp:
                good_body = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(good_body["revision"], 2)
            self.assertTrue(good_body["all_synchronized"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_pipeline_multi_window_coexistence_and_new_city_conservative_block(self) -> None:
        """End-to-end: second same-city window intercepts; unknown city defaults + P8 block."""
        runtime = build_crab_runtime(db_path=self.tmp_path / "e2e_multiwindow.db")

        # Publish a second Chongqing window alongside the original one.
        receipt = runtime.policy_store.update_embargo_policy(
            PolicyUpdateCommand(
                expected_revision=1,
                add_embargo_cities=(
                    {
                        "city": "重庆",
                        "window_start_utc": "2026-09-20T00:00:00Z",
                        "window_end_utc": "2026-09-22T00:00:00Z",
                        "forecast_temp_c": 38.6,
                        "reason_note": "追加停运窗",
                    },
                ),
                note="e2e_second_cq_window",
            )
        )
        active = runtime.policy_store.get_active_policy()
        self.assertEqual(
            len([w for w in active.payload["embargo_cities"] if w["city"] == "重庆"]),
            2,
        )

        # A query inside the second window is blocked; risk flag reaches fusion + ledger.
        second_window_res = execute_recall_pipeline(
            runtime,
            query_text="阳澄湖 公4.0两 母3.0两 8只",
            dest_city="重庆",
            requested_boxes=1,
            eval_time_utc="2026-09-21T10:00:00Z",
        )
        self.assertEqual(second_window_res["fusion"]["status"], "ALL_EMBARGO_BLOCKED")
        self.assertIn("HEATWAVE_WINDOW_HIT", second_window_res["fusion"]["city_risk_flags"])
        self.assertEqual(
            second_window_res["fusion"]["block_orders"][0]["block_reason"],
            "OVERHEAT_EMBARGO",
        )

        # Unknown city (no forecast, no transit): 28C/30h defaults + conservative P8 block.
        new_city_res = execute_recall_pipeline(
            runtime,
            query_text="阳澄湖 公4.0两 母3.0两 8只",
            dest_city="兰州",
            requested_boxes=1,
            eval_time_utc="2026-09-14T08:00:00Z",
        )
        self.assertTrue(new_city_res["fusion"]["is_new_city"])
        self.assertEqual(new_city_res["fusion"]["status"], "ALL_EMBARGO_BLOCKED")
        block_reasons = {
            bo["block_reason"] for bo in new_city_res["fusion"]["block_orders"]
        }
        self.assertIn("NEW_CITY_DATA_GAP_BLOCK", block_reasons)

        # Ledger block orders carry the same risk flags as the gate/fusion output.
        stored_blocks = runtime.ledger.list_block_orders(limit=20)
        lanzhou_blocks = [b for b in stored_blocks if b["dest_city"] == "兰州"]
        self.assertTrue(lanzhou_blocks)
        self.assertIn("NEW_CITY_DEFAULT_PROFILE", lanzhou_blocks[0]["risk_flags"])


if __name__ == "__main__":
    unittest.main()
