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
    InvalidEmbargoWindowError,
    PolicyRollbackCommand,
    PolicyUpdateCommand,
)
from crab_cold_recall.heatwave_embargo_gate.embargo_evaluator import (
    parse_utc_timestamp,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def window_identity(entry: dict[str, Any]) -> tuple[str, str, str]:
    """Composite key (city, window_start_utc, window_end_utc) so same-city windows coexist."""
    return (
        str(entry.get("city", "")),
        str(entry.get("window_start_utc", "")),
        str(entry.get("window_end_utc", "")),
    )


def validate_heatwave_window(entry: dict[str, Any]) -> None:
    """Reject malformed/inverted half-open UTC windows before any policy revision is written."""
    city = str(entry.get("city", "")).strip()
    start_raw = str(entry.get("window_start_utc", "")).strip()
    end_raw = str(entry.get("window_end_utc", "")).strip()
    if not city:
        raise InvalidEmbargoWindowError("missing city", city=city, window_start_utc=start_raw, window_end_utc=end_raw)
    if not start_raw or not end_raw:
        raise InvalidEmbargoWindowError(
            "missing window boundary", city=city, window_start_utc=start_raw, window_end_utc=end_raw
        )
    try:
        start_dt = parse_utc_timestamp(start_raw)
        end_dt = parse_utc_timestamp(end_raw)
    except ValueError as exc:
        raise InvalidEmbargoWindowError(
            f"unparseable UTC timestamp: {exc}",
            city=city,
            window_start_utc=start_raw,
            window_end_utc=end_raw,
        ) from exc
    if end_dt <= start_dt:
        raise InvalidEmbargoWindowError(
            "inverted window: window_end_utc must be strictly after window_start_utc",
            city=city,
            window_start_utc=start_raw,
            window_end_utc=end_raw,
        )


def normalize_embargo_windows(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Validate every window and deterministically order them without dropping any."""
    validated: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for raw_entry in entries:
        entry = dict(raw_entry)
        validate_heatwave_window(entry)
        identity = window_identity(entry)
        if identity in seen:
            raise InvalidEmbargoWindowError(
                "duplicate window for same city and interval",
                city=identity[0],
                window_start_utc=identity[1],
                window_end_utc=identity[2],
            )
        seen.add(identity)
        validated.append(entry)
    validated.sort(key=window_identity)
    return validated


def compute_policy_config_hash(revision: int, payload: dict[str, Any]) -> str:
    """Compute deterministic 16-char SHA-256 hash over canonical policy payload + revision.

    Every heatwave window of a city is folded into the fingerprint (composite key
    city + start + end plus forecast temperature and note), so adding a second
    window to a city always changes the hash and invalidates subscriber caches.
    """
    canonical_windows = [
        {
            "city": str(item.get("city", "")),
            "window_start_utc": str(item.get("window_start_utc", "")),
            "window_end_utc": str(item.get("window_end_utc", "")),
            "forecast_temp_c": float(item.get("forecast_temp_c", 0.0)),
            "reason_note": str(item.get("reason_note", "")),
        }
        for item in payload.get("embargo_cities", [])
    ]
    canonical_windows.sort(key=window_identity)
    canonical_body = {
        "revision": revision,
        "heatwave_temp_c": float(payload.get("heatwave_temp_c", 37.0)),
        "advisory_temp_c": float(payload.get("advisory_temp_c", 33.0)),
        "max_water_temp_c": float(payload.get("max_water_temp_c", 29.5)),
        "min_oxygen_mg_l": float(payload.get("min_oxygen_mg_l", 5.0)),
        "max_live_transit_hours": float(payload.get("max_live_transit_hours", 36.0)),
        "new_city_default_temp_c": float(payload.get("new_city_default_temp_c", 28.0)),
        "new_city_default_transit_hours": float(
            payload.get("new_city_default_transit_hours", 30.0)
        ),
        "dead_crab_claim_threshold": float(payload.get("dead_crab_claim_threshold", 0.035)),
        "circuit_open": bool(payload.get("circuit_open", False)),
        "blocked_lakes": sorted(str(x) for x in payload.get("blocked_lakes", [])),
        "embargo_cities": canonical_windows,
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
            payload["embargo_cities"] = normalize_embargo_windows(
                list(payload.get("embargo_cities", []))
            )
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

            # Validate every incoming window BEFORE mutating persisted state: an invalid
            # (inverted/malformed/duplicate) window rejects the whole publish and the
            # surrounding BEGIN IMMEDIATE transaction rolls back, leaving the old revision
            # and all subscriber config_hash fingerprints untouched.
            incoming_entries = [dict(item) for item in cmd.add_embargo_cities]
            for entry in incoming_entries:
                validate_heatwave_window(entry)

            # Same-city multi-window coexistence: key by (city, start, end) instead of
            # city alone, so publishing a second window never overwrites the first.
            existing_windows = {
                window_identity(item): dict(item)
                for item in next_payload.get("embargo_cities", [])
            }
            removed_cities = {str(city) for city in cmd.remove_embargo_cities}
            if removed_cities:
                existing_windows = {
                    identity: item
                    for identity, item in existing_windows.items()
                    if identity[0] not in removed_cities
                }
            for new_entry in incoming_entries:
                identity = window_identity(new_entry)
                if identity in existing_windows:
                    raise InvalidEmbargoWindowError(
                        "duplicate window for same city and interval",
                        city=identity[0],
                        window_start_utc=identity[1],
                        window_end_utc=identity[2],
                    )
                existing_windows[identity] = new_entry
            next_payload["embargo_cities"] = normalize_embargo_windows(
                list(existing_windows.values())
            )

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
            restored_payload["embargo_cities"] = normalize_embargo_windows(
                list(restored_payload.get("embargo_cities", []))
            )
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
