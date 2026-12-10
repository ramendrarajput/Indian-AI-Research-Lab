"""Durable, authorization-gated scientific revalidation work queue.

The queue stores plans only. It never executes models or grants execution authority.
A trusted caller must authorize enqueueing and separately authorize any later
execution attempt at the Runtime/SAEL boundary.
"""
from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping
from uuid import uuid4

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


class SQLiteScientificRevalidationQueue:
    """SQLite-backed idempotent queue with an append-only transition journal."""

    SCHEMA_VERSION = 3

    def __init__(
        self,
        database: str | Path,
        *,
        authorizer: Callable[..., Any],
        principal_id: str,
    ) -> None:
        if not callable(authorizer):
            raise TypeError("authorizer must be callable")
        if not isinstance(principal_id, str) or not principal_id.strip():
            raise ValueError("principal_id must be a non-empty string")
        self.database = str(database)
        self.authorizer = authorizer
        self.principal_id = principal_id
        with self._connect() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS scientific_revalidation_jobs (
                    job_id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    model_id TEXT NOT NULL,
                    priority INTEGER NOT NULL,
                    plan_json TEXT NOT NULL,
                    plan_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS scientific_revalidation_job_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    previous_status TEXT,
                    new_status TEXT NOT NULL,
                    principal_id TEXT NOT NULL,
                    authorization_reason TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    previous_event_hash TEXT,
                    event_hash TEXT,
                    lease_generation INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY(job_id) REFERENCES scientific_revalidation_jobs(job_id)
                );
                CREATE TABLE IF NOT EXISTS scientific_revalidation_schema_metadata (
                    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                    schema_version INTEGER NOT NULL CHECK (schema_version >= 0)
                );
                CREATE TABLE IF NOT EXISTS scientific_revalidation_integrity_checkpoints (
                    checkpoint_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    event_sequence INTEGER NOT NULL,
                    head_hash TEXT NOT NULL,
                    schema_version INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    checkpoint_hash TEXT NOT NULL,
                    UNIQUE(job_id, event_sequence),
                    FOREIGN KEY(job_id) REFERENCES scientific_revalidation_jobs(job_id)
                );
                CREATE TRIGGER IF NOT EXISTS scientific_revalidation_checkpoints_no_update
                BEFORE UPDATE ON scientific_revalidation_integrity_checkpoints
                BEGIN SELECT RAISE(ABORT, 'integrity checkpoints are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS scientific_revalidation_checkpoints_no_delete
                BEFORE DELETE ON scientific_revalidation_integrity_checkpoints
                BEGIN SELECT RAISE(ABORT, 'integrity checkpoints are immutable'); END;
            """)
            # executescript() may leave the connection in an implicit transaction
            # depending on sqlite3 transaction-control mode. End it explicitly before
            # taking the migration lock; all migration writes below remain atomic.
            connection.commit()
            # Serialize schema upgrades. DDL, hash backfill, and version advancement
            # commit together so an interrupted migration can safely be retried.
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "INSERT OR IGNORE INTO scientific_revalidation_schema_metadata "
                "(singleton_id, schema_version) VALUES (1, 0)"
            )
            version_row = connection.execute(
                "SELECT schema_version FROM scientific_revalidation_schema_metadata "
                "WHERE singleton_id=1"
            ).fetchone()
            if version_row is None:
                raise RuntimeError("revalidation schema metadata is missing")
            schema_version = version_row["schema_version"]
            if isinstance(schema_version, bool) or not isinstance(schema_version, int):
                raise RuntimeError("revalidation schema version is invalid")
            if schema_version > self.SCHEMA_VERSION:
                raise RuntimeError(
                    f"revalidation database schema {schema_version} is newer than "
                    f"supported version {self.SCHEMA_VERSION}"
                )
            if schema_version < 0:
                raise RuntimeError("revalidation schema version is invalid")

            event_columns = {row[1] for row in connection.execute(
                "PRAGMA table_info(scientific_revalidation_job_events)"
            )}
            if "previous_event_hash" not in event_columns:
                connection.execute(
                    "ALTER TABLE scientific_revalidation_job_events ADD COLUMN previous_event_hash TEXT"
                )
            if "event_hash" not in event_columns:
                connection.execute(
                    "ALTER TABLE scientific_revalidation_job_events ADD COLUMN event_hash TEXT"
                )
            if "lease_generation" not in event_columns:
                connection.execute(
                    "ALTER TABLE scientific_revalidation_job_events ADD COLUMN lease_generation INTEGER NOT NULL DEFAULT 0"
                )
            self._backfill_event_hashes(connection)
            connection.execute(
                "UPDATE scientific_revalidation_schema_metadata SET schema_version=? "
                "WHERE singleton_id=1",
                (self.SCHEMA_VERSION,),
            )

    @staticmethod
    def _event_digest(event: Mapping[str, Any]) -> str:
        payload = {
            key: event[key] for key in (
                "sequence", "job_id", "event_type", "previous_status",
                "new_status", "principal_id", "authorization_reason",
                "created_at", "previous_event_hash", "lease_generation",
            )
        }
        canonical = json.dumps(
            payload, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _legacy_event_digest(event: Mapping[str, Any]) -> str:
        """Digest format used before lease_generation was added to journal rows."""
        payload = {
            key: event[key] for key in (
                "sequence", "job_id", "event_type", "previous_status",
                "new_status", "principal_id", "authorization_reason",
                "created_at", "previous_event_hash",
            )
        }
        canonical = json.dumps(
            payload, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @classmethod
    def _backfill_event_hashes(cls, connection) -> None:
        rows = connection.execute(
            "SELECT * FROM scientific_revalidation_job_events ORDER BY sequence"
        ).fetchall()
        previous_by_job = {}
        for row in rows:
            if row["event_hash"]:
                previous_by_job[row["job_id"]] = row["event_hash"]
                continue
            previous = previous_by_job.get(row["job_id"])
            event = dict(row)
            event["previous_event_hash"] = previous
            digest = cls._event_digest(event)
            connection.execute(
                "UPDATE scientific_revalidation_job_events SET previous_event_hash=?, event_hash=? WHERE sequence=?",
                (previous, digest, row["sequence"]),
            )
            previous_by_job[row["job_id"]] = digest

    @classmethod
    def _verify_event_chain_in_connection(cls, connection, *, job_id: str) -> dict[str, Any]:
        rows = connection.execute(
            "SELECT * FROM scientific_revalidation_job_events WHERE job_id=? ORDER BY sequence",
            (job_id,),
        ).fetchall()
        previous = None
        for row in rows:
            event = dict(row)
            if event["previous_event_hash"] != previous:
                return {"valid": False, "verified_events": 0, "failed_sequence": row["sequence"]}
            current_digest = cls._event_digest(event)
            # Before lease_generation was introduced, generation-zero events were
            # hashed without that field. Accept that legacy digest unchanged;
            # all non-zero generations must use the current fenced-event format.
            legacy_digest = cls._legacy_event_digest(event) if event["lease_generation"] == 0 else None
            if not event["event_hash"] or event["event_hash"] not in {
                current_digest, legacy_digest
            }:
                return {"valid": False, "verified_events": 0, "failed_sequence": row["sequence"]}
            previous = event["event_hash"]
        return {"valid": True, "verified_events": len(rows), "head_hash": previous}

    @classmethod
    def append_event(cls, connection, *, job_id: str, event_type: str,
                     previous_status: str | None, new_status: str,
                     principal_id: str, authorization_reason: str,
                     created_at: str, lease_generation: int = 0) -> None:
        integrity = cls._verify_event_chain_in_connection(connection, job_id=job_id)
        if not integrity["valid"]:
            raise RuntimeError(
                "revalidation event journal integrity check failed at sequence "
                f"{integrity.get('failed_sequence')}"
            )
        previous = connection.execute(
            "SELECT event_hash FROM scientific_revalidation_job_events WHERE job_id=? ORDER BY sequence DESC LIMIT 1",
            (job_id,),
        ).fetchone()
        previous_hash = previous["event_hash"] if previous else None
        cursor = connection.execute(
            """INSERT INTO scientific_revalidation_job_events
            (job_id,event_type,previous_status,new_status,principal_id,authorization_reason,
             created_at,previous_event_hash,event_hash,lease_generation)
            VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (job_id,event_type,previous_status,new_status,principal_id,
             authorization_reason,created_at,previous_hash,"pending",lease_generation),
        )
        sequence = cursor.lastrowid
        event = {
            "sequence": sequence, "job_id": job_id, "event_type": event_type,
            "previous_status": previous_status, "new_status": new_status,
            "principal_id": principal_id, "authorization_reason": authorization_reason,
            "created_at": created_at, "previous_event_hash": previous_hash,
            "lease_generation": lease_generation,
        }
        digest = cls._event_digest(event)
        connection.execute(
            "UPDATE scientific_revalidation_job_events SET event_hash=? WHERE sequence=?",
            (digest, sequence),
        )

    @staticmethod
    def _checkpoint_digest(*, job_id: str, event_sequence: int, head_hash: str,
                            schema_version: int, created_at: str) -> str:
        payload = {
            "job_id": job_id,
            "event_sequence": event_sequence,
            "head_hash": head_hash,
            "schema_version": schema_version,
            "created_at": created_at,
        }
        return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()

    def create_integrity_checkpoint(self, *, job_id: str) -> dict[str, Any]:
        """Persist an immutable checkpoint for the currently verified journal head."""
        if not isinstance(job_id, str) or not job_id.strip():
            raise ValueError("job_id must be a non-empty string")
        self._authorize(
            action="scientific_validation.revalidation.queue.checkpoint",
            resource=f"scientific-validation/revalidation-job/{job_id}",
        )
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            integrity = self._verify_event_chain_in_connection(connection, job_id=job_id)
            if not integrity["valid"]:
                raise RuntimeError(
                    "cannot checkpoint an invalid event journal at sequence "
                    f"{integrity.get('failed_sequence')}"
                )
            if integrity["verified_events"] == 0 or not integrity.get("head_hash"):
                raise ValueError("cannot checkpoint an empty event journal")
            event = connection.execute(
                "SELECT sequence FROM scientific_revalidation_job_events "
                "WHERE job_id=? ORDER BY sequence DESC LIMIT 1",
                (job_id,),
            ).fetchone()
            sequence = event["sequence"]
            head_hash = integrity["head_hash"]
            existing = connection.execute(
                "SELECT * FROM scientific_revalidation_integrity_checkpoints "
                "WHERE job_id=? AND event_sequence=?",
                (job_id, sequence),
            ).fetchone()
            if existing is not None:
                existing = dict(existing)
                expected_existing = self._checkpoint_digest(
                    job_id=existing["job_id"],
                    event_sequence=existing["event_sequence"],
                    head_hash=existing["head_hash"],
                    schema_version=existing["schema_version"],
                    created_at=existing["created_at"],
                )
                if (existing["head_hash"] != head_hash
                        or existing["checkpoint_hash"] != expected_existing):
                    raise RuntimeError("existing integrity checkpoint failed verification")
                return existing
            created_at = datetime.now(timezone.utc).isoformat()
            digest = self._checkpoint_digest(
                job_id=job_id, event_sequence=sequence, head_hash=head_hash,
                schema_version=self.SCHEMA_VERSION, created_at=created_at,
            )
            connection.execute(
                """INSERT OR IGNORE INTO scientific_revalidation_integrity_checkpoints
                (job_id,event_sequence,head_hash,schema_version,created_at,checkpoint_hash)
                VALUES (?,?,?,?,?,?)""",
                (job_id, sequence, head_hash, self.SCHEMA_VERSION, created_at, digest),
            )
            row = connection.execute(
                "SELECT * FROM scientific_revalidation_integrity_checkpoints "
                "WHERE job_id=? AND event_sequence=?",
                (job_id, sequence),
            ).fetchone()
            if row["head_hash"] != head_hash or row["checkpoint_hash"] != digest:
                raise RuntimeError("conflicting integrity checkpoint exists for journal head")
            return dict(row)

    @staticmethod
    def _external_anchor_payload(checkpoint: Mapping[str, Any]) -> dict[str, Any]:
        job_id = checkpoint["job_id"]
        sequence = checkpoint["event_sequence"]
        payload = {
            "record_version": 1,
            "anchor_key": f"brahma:scientific-revalidation:{job_id}:{sequence}",
            "job_id": job_id,
            "event_sequence": sequence,
            "head_hash": checkpoint["head_hash"],
            "checkpoint_hash": checkpoint["checkpoint_hash"],
            "schema_version": checkpoint["schema_version"],
            "created_at": checkpoint["created_at"],
        }
        payload["record_sha256"] = hashlib.sha256(
            _canonical(payload).encode("utf-8")
        ).hexdigest()
        return payload

    def publish_external_integrity_anchor(
        self, *, job_id: str, anchor_writer: Callable[[Mapping[str, Any]], Any]
    ) -> dict[str, Any]:
        """Publish a verified checkpoint to an independently operated append-only store.

        The adapter must durably store the exact record under anchor_key and return
        a receipt containing anchor_id and the matching record_sha256.
        """
        if not callable(anchor_writer):
            raise TypeError("anchor_writer must be callable")
        self._authorize(
            action="scientific_validation.revalidation.queue.anchor.publish",
            resource=f"scientific-validation/revalidation-job/{job_id}",
        )
        checkpoint = self.create_integrity_checkpoint(job_id=job_id)
        record = self._external_anchor_payload(checkpoint)
        receipt = anchor_writer(dict(record))
        if not isinstance(receipt, Mapping):
            raise RuntimeError("external anchor writer returned an invalid receipt")
        anchor_id = receipt.get("anchor_id")
        if not isinstance(anchor_id, str) or not anchor_id.strip():
            raise RuntimeError("external anchor receipt is missing anchor_id")
        if receipt.get("record_sha256") != record["record_sha256"]:
            raise RuntimeError("external anchor receipt digest does not match published record")
        return {"record": record, "receipt": dict(receipt)}

    def publish_signed_external_integrity_anchor(
        self, *, job_id: str, key_id: str, signing_key: Ed25519PrivateKey,
        anchor_writer: Callable[[Mapping[str, Any]], Any],
    ) -> dict[str, Any]:
        """Sign the canonical checkpoint record with Ed25519 before external publication.

        Private key custody remains with the caller (preferably KMS/HSM-backed).
        The private key is never serialized or stored by this queue.
        """
        if not isinstance(key_id, str) or not key_id.strip():
            raise ValueError("key_id must be a non-empty string")
        if not callable(getattr(signing_key, "sign", None)):
            raise TypeError("signing_key must provide Ed25519 sign(bytes)")
        if not callable(anchor_writer):
            raise TypeError("anchor_writer must be callable")
        self._authorize(
            action="scientific_validation.revalidation.queue.anchor.sign",
            resource=f"scientific-validation/revalidation-job/{job_id}",
        )
        checkpoint = self.create_integrity_checkpoint(job_id=job_id)
        record = self._external_anchor_payload(checkpoint)
        signed_bytes = _canonical(record).encode("utf-8")
        signature = signing_key.sign(signed_bytes)
        signed_record = {
            **record,
            "signature_algorithm": "Ed25519",
            "key_id": key_id,
            "signature": base64.b64encode(signature).decode("ascii"),
        }
        receipt = anchor_writer(dict(signed_record))
        if not isinstance(receipt, Mapping):
            raise RuntimeError("external anchor writer returned an invalid receipt")
        anchor_id = receipt.get("anchor_id")
        if not isinstance(anchor_id, str) or not anchor_id.strip():
            raise RuntimeError("external anchor receipt is missing anchor_id")
        if receipt.get("record_sha256") != record["record_sha256"]:
            raise RuntimeError("external anchor receipt digest does not match published record")
        return {"record": signed_record, "receipt": dict(receipt)}

    def verify_signed_external_integrity_anchor(
        self, *, job_id: str, event_sequence: int,
        anchor_reader: Callable[[str], Any],
        public_key_resolver: Callable[[str], bytes],
    ) -> dict[str, Any]:
        """Verify external record digest, Ed25519 publisher signature, and local binding."""
        if not callable(anchor_reader) or not callable(public_key_resolver):
            raise TypeError("anchor_reader and public_key_resolver must be callable")
        self._authorize(
            action="scientific_validation.revalidation.queue.anchor.verify",
            resource=f"scientific-validation/revalidation-job/{job_id}",
        )
        if isinstance(event_sequence, bool) or not isinstance(event_sequence, int) or event_sequence < 1:
            raise ValueError("event_sequence must be a positive integer")
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM scientific_revalidation_integrity_checkpoints "
                "WHERE job_id=? AND event_sequence=?",
                (job_id, event_sequence),
            ).fetchone()
        if row is None:
            return {"valid": False, "reason": "local_checkpoint_missing"}
        local_record = self._external_anchor_payload(dict(row))
        external = anchor_reader(local_record["anchor_key"])
        if not isinstance(external, Mapping):
            return {"valid": False, "reason": "external_anchor_missing"}
        external = dict(external)
        if external.get("signature_algorithm") != "Ed25519":
            return {"valid": False, "reason": "signature_algorithm_unsupported"}
        key_id = external.get("key_id")
        if not isinstance(key_id, str) or not key_id.strip():
            return {"valid": False, "reason": "signing_key_id_missing"}
        signature_text = external.get("signature")
        if not isinstance(signature_text, str):
            return {"valid": False, "reason": "signature_missing"}
        unsigned_record = {
            key: value for key, value in external.items()
            if key not in {"signature_algorithm", "key_id", "signature"}
        }
        supplied_digest = unsigned_record.get("record_sha256")
        digest_payload = {
            key: value for key, value in unsigned_record.items()
            if key != "record_sha256"
        }
        calculated_digest = hashlib.sha256(
            _canonical(digest_payload).encode("utf-8")
        ).hexdigest()
        if supplied_digest != calculated_digest:
            return {"valid": False, "reason": "external_anchor_digest_invalid"}
        try:
            signature = base64.b64decode(signature_text, validate=True)
        except (ValueError, TypeError):
            return {"valid": False, "reason": "signature_encoding_invalid"}
        try:
            public_key_bytes = public_key_resolver(key_id)
        except (KeyError, LookupError):
            return {"valid": False, "reason": "signing_key_not_found"}
        if not isinstance(public_key_bytes, bytes):
            return {"valid": False, "reason": "public_key_encoding_invalid"}
        try:
            public_key = Ed25519PublicKey.from_public_bytes(public_key_bytes)
            public_key.verify(signature, _canonical(unsigned_record).encode("utf-8"))
        except (InvalidSignature, ValueError, TypeError):
            return {"valid": False, "reason": "signature_invalid"}
        if unsigned_record != local_record:
            return {"valid": False, "reason": "external_anchor_mismatch"}
        return {
            "valid": True,
            "anchor_key": local_record["anchor_key"],
            "record_sha256": local_record["record_sha256"],
            "event_sequence": event_sequence,
            "signature_algorithm": "Ed25519",
            "key_id": key_id,
        }

    def verify_external_integrity_anchor(
        self, *, job_id: str, event_sequence: int,
        anchor_reader: Callable[[str], Any],
    ) -> dict[str, Any]:
        """Compare an independently retrieved anchor record with the local checkpoint."""
        if not callable(anchor_reader):
            raise TypeError("anchor_reader must be callable")
        self._authorize(
            action="scientific_validation.revalidation.queue.anchor.verify",
            resource=f"scientific-validation/revalidation-job/{job_id}",
        )
        if isinstance(event_sequence, bool) or not isinstance(event_sequence, int) or event_sequence < 1:
            raise ValueError("event_sequence must be a positive integer")
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM scientific_revalidation_integrity_checkpoints "
                "WHERE job_id=? AND event_sequence=?",
                (job_id, event_sequence),
            ).fetchone()
        if row is None:
            return {"valid": False, "reason": "local_checkpoint_missing"}
        local_record = self._external_anchor_payload(dict(row))
        external_record = anchor_reader(local_record["anchor_key"])
        if not isinstance(external_record, Mapping):
            return {"valid": False, "reason": "external_anchor_missing"}
        external_record = dict(external_record)
        supplied_digest = external_record.get("record_sha256")
        unsigned = {key: value for key, value in external_record.items()
                    if key != "record_sha256"}
        calculated_digest = hashlib.sha256(
            _canonical(unsigned).encode("utf-8")
        ).hexdigest()
        if supplied_digest != calculated_digest:
            return {"valid": False, "reason": "external_anchor_digest_invalid"}
        if external_record != local_record:
            return {"valid": False, "reason": "external_anchor_mismatch"}
        return {
            "valid": True,
            "anchor_key": local_record["anchor_key"],
            "record_sha256": local_record["record_sha256"],
            "event_sequence": event_sequence,
        }

    def verify_integrity_checkpoints(self, *, job_id: str) -> dict[str, Any]:
        """Verify the event chain and every retained immutable head checkpoint."""
        if not isinstance(job_id, str) or not job_id.strip():
            raise ValueError("job_id must be a non-empty string")
        self._authorize(
            action="scientific_validation.revalidation.queue.read",
            resource=f"scientific-validation/revalidation-job/{job_id}",
        )
        with self._connect() as connection:
            chain = self._verify_event_chain_in_connection(connection, job_id=job_id)
            if not chain["valid"]:
                return {"valid": False, "reason": "event_chain_invalid", "chain": chain,
                        "verified_checkpoints": 0}
            checkpoints = connection.execute(
                "SELECT * FROM scientific_revalidation_integrity_checkpoints "
                "WHERE job_id=? ORDER BY event_sequence, checkpoint_id",
                (job_id,),
            ).fetchall()
            previous_sequence = 0
            for row in checkpoints:
                checkpoint = dict(row)
                if checkpoint["event_sequence"] <= previous_sequence:
                    return {"valid": False, "reason": "checkpoint_order_invalid",
                            "failed_checkpoint_id": checkpoint["checkpoint_id"],
                            "verified_checkpoints": 0, "chain": chain}
                if checkpoint["schema_version"] < 1 or checkpoint["schema_version"] > self.SCHEMA_VERSION:
                    return {"valid": False, "reason": "checkpoint_schema_unsupported",
                            "failed_checkpoint_id": checkpoint["checkpoint_id"],
                            "verified_checkpoints": 0, "chain": chain}
                event = connection.execute(
                    "SELECT event_hash FROM scientific_revalidation_job_events "
                    "WHERE job_id=? AND sequence=?",
                    (job_id, checkpoint["event_sequence"]),
                ).fetchone()
                expected = self._checkpoint_digest(
                    job_id=checkpoint["job_id"],
                    event_sequence=checkpoint["event_sequence"],
                    head_hash=checkpoint["head_hash"],
                    schema_version=checkpoint["schema_version"],
                    created_at=checkpoint["created_at"],
                )
                if (event is None or event["event_hash"] != checkpoint["head_hash"]
                        or expected != checkpoint["checkpoint_hash"]):
                    return {"valid": False, "reason": "checkpoint_mismatch",
                            "failed_checkpoint_id": checkpoint["checkpoint_id"],
                            "verified_checkpoints": 0, "chain": chain}
                previous_sequence = checkpoint["event_sequence"]
            return {
                "valid": True,
                "verified_checkpoints": len(checkpoints),
                "checkpointed_sequence": previous_sequence or None,
                "head_hash": chain.get("head_hash"),
                "chain": chain,
            }

    def verify_event_chain(self, *, job_id: str) -> dict[str, Any]:
        if not isinstance(job_id, str) or not job_id.strip():
            raise ValueError("job_id must be a non-empty string")
        self._authorize(
            action="scientific_validation.revalidation.queue.read",
            resource=f"scientific-validation/revalidation-job/{job_id}",
        )
        with self._connect() as connection:
            return self._verify_event_chain_in_connection(connection, job_id=job_id)

    def _connect(self):
        connection = sqlite3.connect(self.database, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        return connection

    def _authorize(self, *, action: str, resource: str) -> None:
        decision = self.authorizer(
            principal_id=self.principal_id, action=action, resource=resource
        )
        if not bool(getattr(decision, "allowed", decision)):
            raise PermissionError(f"SAEL denied {action} on {resource}")

    @staticmethod
    def _job_resource(model_id: str) -> str:
        return f"scientific-validation/model/{model_id}/revalidation-queue"

    def enqueue_plan(self, impact_plan: Mapping[str, Any], *, idempotency_key: str) -> dict[str, Any]:
        if not isinstance(impact_plan, Mapping):
            raise TypeError("impact_plan must be a mapping")
        if impact_plan.get("execution_started") is not False:
            raise ValueError("impact plan must explicitly state execution_started=false")
        plan = impact_plan.get("revalidation_plan")
        if not isinstance(plan, list):
            raise ValueError("impact plan revalidation_plan must be a list")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key must be a non-empty string")

        prepared = []
        seen_models = set()
        for item in plan:
            if not isinstance(item, Mapping):
                raise TypeError("each revalidation plan entry must be a mapping")
            model_id = item.get("model_id")
            priority = item.get("priority")
            if not isinstance(model_id, str) or not model_id.strip():
                raise ValueError("plan model_id must be a non-empty string")
            if model_id in seen_models:
                raise ValueError(f"duplicate model_id in revalidation plan: {model_id}")
            seen_models.add(model_id)
            if isinstance(priority, bool) or not isinstance(priority, int) or priority < 0:
                raise ValueError("plan priority must be a non-negative integer")
            if item.get("execution_authorized") is not False:
                raise ValueError("impact plan entries must not claim execution authorization")
            plan_json = _canonical(dict(item))
            prepared.append({
                "model_id": model_id,
                "priority": priority,
                "plan_json": plan_json,
                "plan_hash": hashlib.sha256(plan_json.encode("utf-8")).hexdigest(),
                "idempotency_key": hashlib.sha256(
                    f"{idempotency_key}:{model_id}".encode()
                ).hexdigest(),
            })

        prepared.sort(key=lambda value: (value["priority"], value["model_id"]))
        # Authorize the complete batch before opening a write transaction. A denied
        # model therefore cannot leave earlier models partially enqueued.
        for item in prepared:
            self._authorize(
                action="scientific_validation.revalidation.enqueue",
                resource=self._job_resource(item["model_id"]),
            )

        results = []
        # One transaction covers every model and journal row. Any conflict or
        # database error rolls the entire batch back.
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            for item in prepared:
                existing = connection.execute(
                    "SELECT * FROM scientific_revalidation_jobs WHERE idempotency_key=?",
                    (item["idempotency_key"],),
                ).fetchone()
                if existing:
                    if existing["plan_sha256"] != item["plan_hash"]:
                        raise ValueError("idempotency key reused with a different plan")
                    results.append(dict(existing) | {"created": False})
                    continue

                job_id = str(uuid4())
                now = datetime.now(timezone.utc).isoformat()
                connection.execute(
                    """INSERT INTO scientific_revalidation_jobs
                    (job_id,idempotency_key,model_id,priority,plan_json,plan_sha256,status,created_at)
                    VALUES (?,?,?,?,?,?,?,?)""",
                    (job_id, item["idempotency_key"], item["model_id"],
                     item["priority"], item["plan_json"], item["plan_hash"],
                     "queued", now),
                )
                self.append_event(
                    connection, job_id=job_id, event_type="enqueued",
                    previous_status=None, new_status="queued",
                    principal_id=self.principal_id,
                    authorization_reason="sael_authorized", created_at=now,
                )
                row = connection.execute(
                    "SELECT * FROM scientific_revalidation_jobs WHERE job_id=?",
                    (job_id,),
                ).fetchone()
                results.append(dict(row) | {"created": True})

        return {
            "status": "queued" if results else "empty_plan",
            "jobs": results,
            "execution_started": False,
            "requires_separate_sael_execution_authorization": True,
        }

    def list_jobs(self, *, status: str | None = None) -> list[dict[str, Any]]:
        self._authorize(action="scientific_validation.revalidation.queue.read",
                        resource="scientific-validation/revalidation-queue")
        with self._connect() as connection:
            if status is None:
                rows = connection.execute(
                    "SELECT * FROM scientific_revalidation_jobs ORDER BY priority,created_at,job_id"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM scientific_revalidation_jobs WHERE status=? ORDER BY priority,created_at,job_id",
                    (status,),
                ).fetchall()
            return [dict(row) for row in rows]

    def list_events(self, *, job_id: str) -> list[dict[str, Any]]:
        if not isinstance(job_id, str) or not job_id.strip():
            raise ValueError("job_id must be a non-empty string")
        self._authorize(action="scientific_validation.revalidation.queue.read",
                        resource=f"scientific-validation/revalidation-job/{job_id}")
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM scientific_revalidation_job_events WHERE job_id=? ORDER BY sequence",
                (job_id,),
            ).fetchall()
            return [dict(row) for row in rows]
