"""SQLite WAL BEGIN IMMEDIATE optimistic-locking policy store."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from crab_cold_recall.core.crab_wal_db import (
    CrabWalDatabase,
    OptimisticLockConflictError,
    atomic_write_json,
)
from crab_cold_recall.embargo_policy_store.contracts import (
    EmbargoPolicySnapshot,
    PolicyRollbackCommand,
    PolicyUpdateCommand,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compute_policy_config_hash(revision: int, payload: dict[str, Any]) -> str:
    """Compute deterministic 16-char SHA-256 hash over canonical policy payload + revision."""
    canonical_body = {
        "revision": revision,
        "heatwave_temp_c": float(payload.get("heatwave_temp_c", 37.0)),
        "advisory_temp_c": float(payload.get("advisory_temp_c", 33.0)),
        "max_water_temp_c": float(payload.get("max_water_temp_c", 29.5)),
        "min_oxygen_mg_l": float(payload.get("min_oxygen_mg_l", 5.0)),
        "max_live_transit_hours": float(payload.get("max_live_transit_hours", 36.0)),
        "dead_crab_claim_threshold": float(payload.get("dead_crab_claim_threshold", 0.035)),
        "circuit_open": bool(payload.get("circuit_open", False)),
        "blocked_lakes": sorted(str(x) for x in payload.get("blocked_lakes", [])),
        "embargo_cities": sorted(
            payload.get("embargo_cities", []),
            key=lambda item: (str(item.get("city", "")), str(item.get("window_start_utc", ""))),
        ),
        "city_ambient_temps_c": dict(sorted(dict(payload.get("city_ambient_temps_c", {})).items())),
    }
    encoded = json.dumps(canonical_body, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


class PolicyWalStore:
    """Manages versioned embargo policy snapshots using SQLite WAL BEGIN IMMEDIATE."""

    def __init__(
        self,
        db: CrabWalDatabase,
        snapshot_path: str | Path | None = None,
    ) -> None:
        self._db = db
        self._snapshot_path = (
            Path(snapshot_path)
            if snapshot_path is not None
            else db.db_path.parent / "crab_embargo_policy_snapshot.json"
        )

    @property
    def snapshot_path(self) -> Path:
        """Return path of atomic JSON policy snapshot."""
        return self._snapshot_path

    def bootstrap(self, initial_policy: dict[str, Any]) -> EmbargoPolicySnapshot:
        """Ensure revision 1 exists in WAL DB or return current active head."""
        with self._db.immediate_transaction() as conn:
            head = conn.execute(
                "SELECT active_revision FROM crab_policy_active_head WHERE singleton_id = 1;"
            ).fetchone()
            if head is not None:
                return self._fetch_revision_in_conn(conn, int(head["active_revision"]))

            revision = int(initial_policy.get("revision", 1))
            payload = deepcopy(initial_policy)
            payload["revision"] = revision
            config_hash = compute_policy_config_hash(revision, payload)
            now = _utc_now()
            conn.execute(
                """
                INSERT INTO crab_policy_revisions (
                    revision, config_hash, payload_json, status, created_at_utc, note
                ) VALUES (?, ?, ?, ?, ?, ?);
                """,
                (
                    revision,
                    config_hash,
                    json.dumps(payload, ensure_ascii=False),
                    "ACTIVE",
                    now,
                    "initial_bootstrap",
                ),
            )
            conn.execute(
                """
                INSERT INTO crab_policy_active_head (
                    singleton_id, active_revision, config_hash, updated_at_utc
                ) VALUES (1, ?, ?, ?);
                """,
                (revision, config_hash, now),
            )
            snapshot = EmbargoPolicySnapshot(
                revision=revision,
                config_hash=config_hash,
                status="ACTIVE",
                created_at_utc=now,
                note="initial_bootstrap",
                payload=payload,
            )
        atomic_write_json(self._snapshot_path, snapshot.to_dict())
        return snapshot

    def get_active(self) -> EmbargoPolicySnapshot:
        """Fetch currently active embargo policy snapshot."""
        with self._db.read_session() as conn:
            head = conn.execute(
                "SELECT active_revision FROM crab_policy_active_head WHERE singleton_id = 1;"
            ).fetchone()
            if head is None:
                raise RuntimeError("Policy store has not been bootstrapped")
            return self._fetch_revision_in_conn(conn, int(head["active_revision"]))

    def list_history(self, limit: int = 20) -> list[EmbargoPolicySnapshot]:
        """List stored policy revisions newest-first."""
        safe_limit = max(1, min(limit, 100))
        with self._db.read_session() as conn:
            rows = conn.execute(
                """
                SELECT revision, config_hash, payload_json, status, created_at_utc, note
                FROM crab_policy_revisions
                ORDER BY revision DESC
                LIMIT ?;
                """,
                (safe_limit,),
            ).fetchall()
        return [
            EmbargoPolicySnapshot(
                revision=int(row["revision"]),
                config_hash=str(row["config_hash"]),
                status=str(row["status"]),
                created_at_utc=str(row["created_at_utc"]),
                note=str(row["note"]),
                payload=json.loads(str(row["payload_json"])),
            )
            for row in rows
        ]

    def update_policy(self, cmd: PolicyUpdateCommand) -> EmbargoPolicySnapshot:
        """Apply policy update inside BEGIN IMMEDIATE optimistic lock."""
        with self._db.immediate_transaction() as conn:
            head = conn.execute(
                "SELECT active_revision FROM crab_policy_active_head WHERE singleton_id = 1;"
            ).fetchone()
            if head is None:
                raise RuntimeError("Policy store has not been bootstrapped")
            actual_rev = int(head["active_revision"])
            if actual_rev != cmd.expected_revision:
                raise OptimisticLockConflictError(
                    expected_revision=cmd.expected_revision,
                    actual_revision=actual_rev,
                )

            current = self._fetch_revision_in_conn(conn, actual_rev)
            next_payload = deepcopy(current.payload)
            next_rev = actual_rev + 1
            next_payload["revision"] = next_rev

            existing_cities = {
                str(item["city"]): dict(item)
                for item in next_payload.get("embargo_cities", [])
            }
            for city_name in cmd.remove_embargo_cities:
                existing_cities.pop(city_name, None)
            for new_entry in cmd.add_embargo_cities:
                existing_cities[str(new_entry["city"])] = dict(new_entry)
            next_payload["embargo_cities"] = list(existing_cities.values())

            if cmd.city_temp_overrides:
                temps = dict(next_payload.get("city_ambient_temps_c", {}))
                for city_name, temp_val in cmd.city_temp_overrides.items():
                    temps[str(city_name)] = float(temp_val)
                next_payload["city_ambient_temps_c"] = temps

            if cmd.blocked_lakes is not None:
                next_payload["blocked_lakes"] = sorted(set(cmd.blocked_lakes))
            if cmd.heatwave_temp_c is not None:
                next_payload["heatwave_temp_c"] = float(cmd.heatwave_temp_c)
            if cmd.min_oxygen_mg_l is not None:
                next_payload["min_oxygen_mg_l"] = float(cmd.min_oxygen_mg_l)
            if cmd.dead_crab_claim_threshold is not None:
                if not 0.0 < cmd.dead_crab_claim_threshold <= 1.0:
                    raise ValueError("dead_crab_claim_threshold must be within (0, 1]")
                next_payload["dead_crab_claim_threshold"] = float(cmd.dead_crab_claim_threshold)
            if cmd.circuit_open is not None:
                next_payload["circuit_open"] = bool(cmd.circuit_open)

            new_hash = compute_policy_config_hash(next_rev, next_payload)
            now = _utc_now()
            conn.execute(
                """
                INSERT INTO crab_policy_revisions (
                    revision, config_hash, payload_json, status, created_at_utc, note
                ) VALUES (?, ?, ?, ?, ?, ?);
                """,
                (
                    next_rev,
                    new_hash,
                    json.dumps(next_payload, ensure_ascii=False),
                    "CIRCUIT_OPEN" if next_payload.get("circuit_open") else "ACTIVE",
                    now,
                    cmd.note,
                ),
            )
            conn.execute(
                """
                UPDATE crab_policy_active_head
                SET active_revision = ?, config_hash = ?, updated_at_utc = ?
                WHERE singleton_id = 1;
                """,
                (next_rev, new_hash, now),
            )
            snapshot = EmbargoPolicySnapshot(
                revision=next_rev,
                config_hash=new_hash,
                status="CIRCUIT_OPEN" if next_payload.get("circuit_open") else "ACTIVE",
                created_at_utc=now,
                note=cmd.note,
                payload=next_payload,
            )

        atomic_write_json(self._snapshot_path, snapshot.to_dict())
        return snapshot

    def rollback_policy(self, cmd: PolicyRollbackCommand) -> EmbargoPolicySnapshot:
        """Restore a historical policy revision inside BEGIN IMMEDIATE optimistic lock."""
        with self._db.immediate_transaction() as conn:
            head = conn.execute(
                "SELECT active_revision FROM crab_policy_active_head WHERE singleton_id = 1;"
            ).fetchone()
            if head is None:
                raise RuntimeError("Policy store has not been bootstrapped")
            actual_rev = int(head["active_revision"])
            if actual_rev != cmd.expected_revision:
                raise OptimisticLockConflictError(
                    expected_revision=cmd.expected_revision,
                    actual_revision=actual_rev,
                )

            target = self._fetch_revision_in_conn(conn, cmd.target_revision)
            next_rev = actual_rev + 1
            restored_payload = deepcopy(target.payload)
            restored_payload["revision"] = next_rev
            new_hash = compute_policy_config_hash(next_rev, restored_payload)
            now = _utc_now()
            conn.execute(
                """
                INSERT INTO crab_policy_revisions (
                    revision, config_hash, payload_json, status, created_at_utc, note
                ) VALUES (?, ?, ?, ?, ?, ?);
                """,
                (
                    next_rev,
                    new_hash,
                    json.dumps(restored_payload, ensure_ascii=False),
                    "ROLLED_BACK",
                    now,
                    f"{cmd.note} (from rev {cmd.target_revision})",
                ),
            )
            conn.execute(
                """
                UPDATE crab_policy_active_head
                SET active_revision = ?, config_hash = ?, updated_at_utc = ?
                WHERE singleton_id = 1;
                """,
                (next_rev, new_hash, now),
            )
            snapshot = EmbargoPolicySnapshot(
                revision=next_rev,
                config_hash=new_hash,
                status="ROLLED_BACK",
                created_at_utc=now,
                note=f"{cmd.note} (from rev {cmd.target_revision})",
                payload=restored_payload,
            )

        atomic_write_json(self._snapshot_path, snapshot.to_dict())
        return snapshot

    def _fetch_revision_in_conn(self, conn: Any, revision: int) -> EmbargoPolicySnapshot:
        row = conn.execute(
            """
            SELECT revision, config_hash, payload_json, status, created_at_utc, note
            FROM crab_policy_revisions
            WHERE revision = ?;
            """,
            (revision,),
        ).fetchone()
        if row is None:
            raise KeyError(f"Embargo policy revision {revision} not found")
        return EmbargoPolicySnapshot(
            revision=int(row["revision"]),
            config_hash=str(row["config_hash"]),
            status=str(row["status"]),
            created_at_utc=str(row["created_at_utc"]),
            note=str(row["note"]),
            payload=json.loads(str(row["payload_json"])),
        )
