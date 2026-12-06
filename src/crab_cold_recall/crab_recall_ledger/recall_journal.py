"""SQLite WAL journal writer, query layer, and atomic JSON snapshot exporter."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from crab_cold_recall.core.crab_wal_db import CrabWalDatabase, atomic_write_json
from crab_cold_recall.crab_intent_parser.contracts import CrabQueryIntent
from crab_cold_recall.crab_rank_fusion.contracts import FusionOutcome
from crab_cold_recall.crab_recall_ledger.contracts import (
    LedgerExportReport,
    PolicySyncAudit,
    RecallLedgerRecord,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class RecallJournalStore:
    """Persists recall outcomes, block orders, and policy hash sync events in WAL."""

    def __init__(self, db: CrabWalDatabase) -> None:
        self._db = db

    def record_policy_sync(
        self,
        subscriber_name: str,
        revision: int,
        config_hash: str,
    ) -> PolicySyncAudit:
        """Append a policy config_hash synchronization event."""
        synced_at = _utc_now()
        with self._db.immediate_transaction() as conn:
            conn.execute(
                """
                INSERT INTO crab_policy_sync_events (
                    subscriber_name, revision, config_hash, synced_at_utc
                ) VALUES (?, ?, ?, ?);
                """,
                (subscriber_name, revision, config_hash, synced_at),
            )
        return PolicySyncAudit(
            subscriber_name=subscriber_name,
            revision=revision,
            config_hash=config_hash,
            synced_at_utc=synced_at,
        )

    def write_outcome(
        self,
        intent: CrabQueryIntent,
        outcome: FusionOutcome,
    ) -> RecallLedgerRecord:
        """Persist fusion outcome and associated block orders atomically in SQLite WAL."""
        created_at = _utc_now()
        payload = {
            "intent": intent.to_dict(),
            "outcome": outcome.to_dict(),
        }
        payload_json = json.dumps(payload, ensure_ascii=False)
        shippable_count = len(outcome.ranked_ponds)
        blocked_count = len(outcome.block_orders)

        with self._db.immediate_transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO crab_recall_ledger_entries (
                    trace_id, query_text, dest_city, config_hash, policy_revision,
                    fusion_status, shippable_count, blocked_count, free_energy,
                    payload_json, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    outcome.trace_id,
                    intent.raw_query,
                    intent.dest_city,
                    outcome.config_hash,
                    outcome.policy_revision,
                    outcome.status,
                    shippable_count,
                    blocked_count,
                    float(outcome.free_energy),
                    payload_json,
                    created_at,
                ),
            )
            for bo in outcome.block_orders:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO crab_block_orders (
                        block_order_id, trace_id, pond_id, dest_city, winning_rule_id,
                        winning_priority, block_reason, config_hash, risk_flags_json,
                        created_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        bo.block_order_id,
                        bo.trace_id,
                        bo.pond_id,
                        bo.dest_city,
                        bo.winning_rule_id,
                        bo.winning_priority,
                        bo.block_reason,
                        bo.config_hash,
                        json.dumps(list(bo.risk_flags), ensure_ascii=False),
                        bo.created_at_utc,
                    ),
                )

        return RecallLedgerRecord(
            trace_id=outcome.trace_id,
            query_text=intent.raw_query,
            dest_city=intent.dest_city,
            config_hash=outcome.config_hash,
            policy_revision=outcome.policy_revision,
            fusion_status=outcome.status,
            shippable_count=shippable_count,
            blocked_count=blocked_count,
            free_energy=outcome.free_energy,
            payload=payload,
            created_at_utc=created_at,
        )

    def fetch_recent_entries(self, limit: int = 20) -> list[RecallLedgerRecord]:
        """Query most recent recall ledger entries ordered newest-first."""
        safe_limit = max(1, min(limit, 500))
        with self._db.read_session() as conn:
            rows = conn.execute(
                """
                SELECT trace_id, query_text, dest_city, config_hash, policy_revision,
                       fusion_status, shippable_count, blocked_count, free_energy,
                       payload_json, created_at_utc
                FROM crab_recall_ledger_entries
                ORDER BY rowid DESC
                LIMIT ?;
                """,
                (safe_limit,),
            ).fetchall()
        return [
            RecallLedgerRecord(
                trace_id=str(row["trace_id"]),
                query_text=str(row["query_text"]),
                dest_city=str(row["dest_city"]),
                config_hash=str(row["config_hash"]),
                policy_revision=int(row["policy_revision"]),
                fusion_status=str(row["fusion_status"]),
                shippable_count=int(row["shippable_count"]),
                blocked_count=int(row["blocked_count"]),
                free_energy=float(row["free_energy"]),
                payload=json.loads(str(row["payload_json"])),
                created_at_utc=str(row["created_at_utc"]),
            )
            for row in rows
        ]

    def fetch_recent_block_orders(self, limit: int = 50) -> list[dict[str, Any]]:
        """Query recent embargo block orders."""
        safe_limit = max(1, min(limit, 500))
        with self._db.read_session() as conn:
            rows = conn.execute(
                """
                SELECT block_order_id, trace_id, pond_id, dest_city, winning_rule_id,
                       winning_priority, block_reason, config_hash, risk_flags_json,
                       created_at_utc
                FROM crab_block_orders
                ORDER BY rowid DESC
                LIMIT ?;
                """,
                (safe_limit,),
            ).fetchall()
        orders: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            raw_flags = item.pop("risk_flags_json", "[]")
            try:
                parsed = json.loads(raw_flags) if raw_flags else []
            except json.JSONDecodeError:
                parsed = []
            # Same口径 as the gate: ledger rows expose risk_flags alongside block reason.
            item["risk_flags"] = [str(flag) for flag in parsed]
            orders.append(item)
        return orders

    def fetch_policy_sync_events(self, limit: int = 30) -> list[PolicySyncAudit]:
        """Query policy config_hash broadcast audit events."""
        safe_limit = max(1, min(limit, 200))
        with self._db.read_session() as conn:
            rows = conn.execute(
                """
                SELECT subscriber_name, revision, config_hash, synced_at_utc
                FROM crab_policy_sync_events
                ORDER BY event_id DESC
                LIMIT ?;
                """,
                (safe_limit,),
            ).fetchall()
        return [
            PolicySyncAudit(
                subscriber_name=str(row["subscriber_name"]),
                revision=int(row["revision"]),
                config_hash=str(row["config_hash"]),
                synced_at_utc=str(row["synced_at_utc"]),
            )
            for row in rows
        ]

    def export_atomic_snapshot(
        self,
        snapshot_path: str | Path,
        bound_config_hash: str,
        bound_revision: int,
        limit: int = 200,
    ) -> LedgerExportReport:
        """Atomically export ledger records and block orders via tempfile + os.replace."""
        entries = self.fetch_recent_entries(limit=limit)
        block_orders = self.fetch_recent_block_orders(limit=limit)
        sync_events = self.fetch_policy_sync_events(limit=50)
        exported_at = _utc_now()
        snapshot_payload = {
            "exported_at_utc": exported_at,
            "bound_config_hash": bound_config_hash,
            "bound_revision": bound_revision,
            "entry_count": len(entries),
            "block_order_count": len(block_orders),
            "entries": [entry.to_dict() for entry in entries],
            "block_orders": block_orders,
            "policy_sync_events": [ev.to_dict() for ev in sync_events],
        }
        dest = atomic_write_json(snapshot_path, snapshot_payload)
        return LedgerExportReport(
            snapshot_path=str(dest),
            entry_count=len(entries),
            block_order_count=len(block_orders),
            bound_config_hash=bound_config_hash,
            bound_revision=bound_revision,
            exported_at_utc=exported_at,
        )
