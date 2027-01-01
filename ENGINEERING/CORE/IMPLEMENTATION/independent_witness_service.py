"""SQLite-backed core for an independent BRAHMA recovery witness service.

This module is transport-agnostic. Deploy behind an authenticated service boundary;
keep the Ed25519 private key outside the recovery database (prefer HSM/KMS custody).
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import json
import secrets
import sqlite3
import time
from pathlib import Path
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.exceptions import InvalidSignature


def _canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _bundle_digest(bundle: dict) -> str:
    if not isinstance(bundle, dict):
        raise ValueError("Recovery bundle must be an object.")
    return hashlib.sha256(_canonical(bundle)).hexdigest()


class SQLiteExternalCheckpointStore:
    """Reference CAS store for development or single-host deployments.

    Use a separately administered database and filesystem from the witness
    service database. This adapter is not a substitute for remote WORM storage
    or independently protected backup/sequence custody.
    """

    def __init__(self, *, database: str | Path):
        self.database = str(database)
        Path(self.database).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.database) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS external_audit_checkpoints (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    event_count INTEGER NOT NULL,
                    head_hash TEXT NOT NULL,
                    checkpoint_json TEXT NOT NULL
                )
            """)

    def put_if_newer(self, checkpoint: dict) -> bool:
        if not isinstance(checkpoint, dict):
            raise ValueError("External checkpoint must be an object.")
        event_count = checkpoint.get("event_count")
        head_hash = checkpoint.get("head_hash")
        if (isinstance(event_count, bool) or not isinstance(event_count, int)
                or event_count < 0 or not isinstance(head_hash, str)
                or len(head_hash) != 64
                or any(char not in "0123456789abcdef" for char in head_hash)):
            raise ValueError("External checkpoint sequence or head hash is invalid.")
        encoded = _canonical(checkpoint).decode("utf-8")
        with sqlite3.connect(self.database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                "SELECT event_count,head_hash,checkpoint_json "
                "FROM external_audit_checkpoints WHERE singleton=1"
            ).fetchone()
            if previous is not None:
                old_count, old_hash, old_json = previous
                if event_count < old_count:
                    return False
                if event_count == old_count:
                    if head_hash != old_hash:
                        raise ValueError("External checkpoint equivocation detected.")
                    return encoded == old_json
                if head_hash == old_hash:
                    raise ValueError(
                        "External checkpoint sequence advanced without a new audit head."
                    )
            db.execute("""
                INSERT INTO external_audit_checkpoints
                    (singleton,event_count,head_hash,checkpoint_json)
                VALUES (1,?,?,?)
                ON CONFLICT(singleton) DO UPDATE SET
                    event_count=excluded.event_count,
                    head_hash=excluded.head_hash,
                    checkpoint_json=excluded.checkpoint_json
            """, (event_count, head_hash, encoded))
        return True

    def get_latest(self) -> dict | None:
        with sqlite3.connect(self.database, timeout=10.0) as db:
            row = db.execute(
                "SELECT checkpoint_json FROM external_audit_checkpoints WHERE singleton=1"
            ).fetchone()
        return None if row is None else json.loads(row[0])


class PostgreSQLExternalCheckpointStore:
    """Remote monotonic checkpoint store backed by PostgreSQL.

    The table is provisioned by a separate migration identity. Runtime callers
    supply a trusted DB-API connection factory (for example psycopg.connect
    with TLS certificate verification). A single atomic UPSERT arbitrates
    concurrent writers; the subsequent read classifies stale, idempotent, and
    equivocation attempts.
    """

    def __init__(self, *, connection_factory, table_name: str = "brahma_external_audit_checkpoints"):
        if not callable(connection_factory):
            raise TypeError("connection_factory must be callable.")
        if not isinstance(table_name, str) or not table_name.isidentifier():
            raise ValueError("table_name must be a simple SQL identifier.")
        self._connect = connection_factory
        self._table = table_name

    @staticmethod
    def _validate_checkpoint(checkpoint: dict) -> tuple[int, str, str]:
        if not isinstance(checkpoint, dict):
            raise ValueError("External checkpoint must be an object.")
        event_count = checkpoint.get("event_count")
        head_hash = checkpoint.get("head_hash")
        if (isinstance(event_count, bool) or not isinstance(event_count, int)
                or event_count < 0 or not isinstance(head_hash, str)
                or len(head_hash) != 64
                or any(char not in "0123456789abcdef" for char in head_hash)):
            raise ValueError("External checkpoint sequence or head hash is invalid.")
        return event_count, head_hash, _canonical(checkpoint).decode("utf-8")

    def put_if_newer(self, checkpoint: dict) -> bool:
        event_count, head_hash, encoded = self._validate_checkpoint(checkpoint)
        connection = self._connect()
        try:
            cursor = connection.cursor()
            cursor.execute(
                f"INSERT INTO {self._table} "
                "(singleton,event_count,head_hash,checkpoint_json) "
                "VALUES (1,%s,%s,%s) "
                "ON CONFLICT (singleton) DO UPDATE SET "
                "event_count=EXCLUDED.event_count, head_hash=EXCLUDED.head_hash, "
                "checkpoint_json=EXCLUDED.checkpoint_json "
                f"WHERE {self._table}.event_count < EXCLUDED.event_count "
                f"AND {self._table}.head_hash <> EXCLUDED.head_hash "
                "RETURNING event_count",
                (event_count, head_hash, encoded),
            )
            if cursor.fetchone() is not None:
                connection.commit()
                return True

            cursor.execute(
                f"SELECT event_count,head_hash,checkpoint_json "
                f"FROM {self._table} WHERE singleton=1"
            )
            previous = cursor.fetchone()
            if previous is None:
                raise RuntimeError("PostgreSQL checkpoint upsert returned no row and no retained checkpoint exists.")
            old_count, old_hash, old_json = previous
            if event_count < old_count:
                connection.commit()
                return False
            if event_count == old_count:
                if head_hash != old_hash:
                    raise ValueError("External checkpoint equivocation detected.")
                connection.commit()
                return encoded == old_json
            if head_hash == old_hash:
                raise ValueError(
                    "External checkpoint sequence advanced without a new audit head."
                )
            raise RuntimeError("PostgreSQL checkpoint upsert was not accepted.")
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def get_latest(self) -> dict | None:
        connection = self._connect()
        try:
            cursor = connection.cursor()
            cursor.execute(
                f"SELECT checkpoint_json FROM {self._table} WHERE singleton=1"
            )
            row = cursor.fetchone()
            connection.commit()
            return None if row is None else json.loads(row[0])
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()


class IndependentWitnessService:
    """Issues one-time challenges and signs monotonic recovery checkpoints."""

    def __init__(self, *, database: str | Path, key_id: str,
                 signing_key: Ed25519PrivateKey, challenge_ttl_seconds: int = 120,
                 key_version: int = 1, key_registry=None):
        if not isinstance(key_id, str) or not key_id or len(key_id) > 128:
            raise ValueError("Witness key id is invalid.")
        if (isinstance(challenge_ttl_seconds, bool)
                or not isinstance(challenge_ttl_seconds, int)
                or not 1 <= challenge_ttl_seconds <= 3600):
            raise ValueError("Challenge TTL must be between 1 and 3600 seconds.")
        if isinstance(key_version, bool) or not isinstance(key_version, int) or key_version < 1:
            raise ValueError("Witness key version must be a positive integer.")
        if key_registry is not None and not callable(getattr(key_registry, "resolve_public_key", None)):
            raise ValueError("Witness key registry must expose resolve_public_key().")
        self.database = str(database)
        self.key_id = key_id
        self.key_version = key_version
        self.key_registry = key_registry
        self.signing_key = signing_key
        self.challenge_ttl_seconds = challenge_ttl_seconds
        Path(self.database).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.database) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS witness_challenges (
                    nonce TEXT PRIMARY KEY, issued_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL, consumed_at INTEGER
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS witness_checkpoints (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    root_sequence INTEGER NOT NULL, bundle_sha256 TEXT NOT NULL,
                    witnessed_at INTEGER NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS consumed_recovery_authorizations (
                    authorization_id TEXT PRIMARY KEY,
                    bundle_sha256 TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    consumed_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL,
                    approval_set_sha256 TEXT
                )
            """)
            authorization_columns = {
                row[1] for row in db.execute(
                    "PRAGMA table_info(consumed_recovery_authorizations)"
                ).fetchall()
            }
            if "approval_set_sha256" not in authorization_columns:
                db.execute(
                    "ALTER TABLE consumed_recovery_authorizations "
                    "ADD COLUMN approval_set_sha256 TEXT"
                )
            db.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS
                    idx_consumed_recovery_approval_set
                ON consumed_recovery_authorizations(approval_set_sha256)
                WHERE approval_set_sha256 IS NOT NULL
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS recovery_authorization_audit (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    authorization_id TEXT NOT NULL UNIQUE,
                    event_json TEXT NOT NULL,
                    previous_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL UNIQUE
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS recovery_execution_states (
                    authorization_id TEXT PRIMARY KEY,
                    bundle_sha256 TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    state TEXT NOT NULL CHECK(state IN (
                        'EXECUTION_STARTED', 'EXECUTED', 'REQUIRES_RECONCILIATION'
                    )),
                    started_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    result_digest TEXT,
                    reconciliation_reason TEXT
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS recovery_execution_reconciliation_audit (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    authorization_id TEXT NOT NULL,
                    event_json TEXT NOT NULL,
                    previous_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL UNIQUE
                )
            """)
            execution_columns = {
                row[1] for row in db.execute(
                    "PRAGMA table_info(recovery_execution_states)"
                ).fetchall()
            }
            if "reconciliation_reason" not in execution_columns:
                db.execute(
                    "ALTER TABLE recovery_execution_states "
                    "ADD COLUMN reconciliation_reason TEXT"
                )


    def public_key_bytes(self) -> bytes:
        return self.signing_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )

    def issue_challenge(self, *, now: int | None = None) -> dict:
        issued_at = int(time.time()) if now is None else now
        if isinstance(issued_at, bool) or not isinstance(issued_at, int):
            raise ValueError("Challenge issue time must be an integer.")
        nonce = secrets.token_urlsafe(32)
        expires_at = issued_at + self.challenge_ttl_seconds
        with sqlite3.connect(self.database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO witness_challenges(nonce,issued_at,expires_at) VALUES(?,?,?)",
                (nonce, issued_at, expires_at),
            )
        return {"nonce": nonce, "issued_at": issued_at, "expires_at": expires_at}

    def attest_bundle(self, *, bundle: dict, nonce: str,
                      now: int | None = None) -> dict:
        witnessed_at = int(time.time()) if now is None else now
        if isinstance(witnessed_at, bool) or not isinstance(witnessed_at, int):
            raise ValueError("Witness timestamp must be an integer.")
        digest = _bundle_digest(bundle)
        try:
            root_sequence = bundle["checkpoint"]["sequence"]
        except (KeyError, TypeError) as error:
            raise ValueError("Recovery bundle checkpoint is missing.") from error
        if (isinstance(root_sequence, bool) or not isinstance(root_sequence, int)
                or root_sequence < 0):
            raise ValueError("Recovery bundle sequence is invalid.")
        if self.key_registry is not None:
            registered_public_key = self.key_registry.resolve_public_key(
                key_id=self.key_id, now=witnessed_at,
            )
            if registered_public_key != self.public_key_bytes():
                raise ValueError("Witness signing key does not match the active registered key.")
        with sqlite3.connect(self.database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            challenge = db.execute(
                "SELECT issued_at,expires_at,consumed_at FROM witness_challenges WHERE nonce=?",
                (nonce,),
            ).fetchone()
            if challenge is None:
                raise ValueError("Witness challenge is unknown.")
            issued_at, expires_at, consumed_at = challenge
            if consumed_at is not None:
                raise ValueError("Witness challenge has already been consumed.")
            if witnessed_at < issued_at or witnessed_at > expires_at:
                raise ValueError("Witness challenge has expired or timestamp is invalid.")
            previous = db.execute(
                "SELECT root_sequence,bundle_sha256,witnessed_at "
                "FROM witness_checkpoints WHERE singleton=1"
            ).fetchone()
            if previous is not None:
                previous_sequence, previous_digest, previous_time = previous
                if root_sequence < previous_sequence:
                    raise ValueError("Recovery checkpoint sequence rollback detected.")
                if root_sequence == previous_sequence and digest != previous_digest:
                    raise ValueError("Checkpoint equivocation detected for existing sequence.")
                if witnessed_at < previous_time:
                    raise ValueError("Witness timestamp rollback detected.")
            db.execute(
                "UPDATE witness_challenges SET consumed_at=? WHERE nonce=? AND consumed_at IS NULL",
                (witnessed_at, nonce),
            )
            payload = {
                "schema_version": 1, "bundle_sha256": digest,
                "sequence": root_sequence, "witnessed_at": witnessed_at,
                "nonce": nonce, "key_id": self.key_id,
                "key_version": self.key_version,
            }
            signature = self.signing_key.sign(_canonical(payload))
            db.execute("""
                INSERT INTO witness_checkpoints(singleton,root_sequence,bundle_sha256,witnessed_at)
                VALUES(1,?,?,?)
                ON CONFLICT(singleton) DO UPDATE SET
                    root_sequence=excluded.root_sequence,
                    bundle_sha256=excluded.bundle_sha256,
                    witnessed_at=excluded.witnessed_at
            """, (root_sequence, digest, witnessed_at))
        return {
            **payload, "signature": base64.b64encode(signature).decode("ascii"),
        }


    @staticmethod
    def verify_dual_control_recovery_authorization(
        *, authorization: dict, bundle: dict, approval_verifier, now: int,
    ) -> dict:
        """Require two distinct authority approvals over the exact recovery bundle."""
        if not isinstance(authorization, dict) or not isinstance(bundle, dict):
            raise ValueError("Recovery authorization and bundle must be objects.")
        if isinstance(now, bool) or not isinstance(now, int):
            raise ValueError("Recovery authorization verification time is invalid.")
        if not callable(approval_verifier):
            raise ValueError("Recovery approval verifier is unavailable.")
        try:
            digest = _bundle_digest(bundle)
            sequence = bundle["checkpoint"]["sequence"]
            expires_at = authorization["expires_at"]
            approvals = authorization["approvals"]
        except (KeyError, TypeError) as error:
            raise ValueError("Recovery authorization is incomplete.") from error
        if (isinstance(sequence, bool) or not isinstance(sequence, int)
                or isinstance(expires_at, bool) or not isinstance(expires_at, int)
                or now > expires_at or not isinstance(approvals, list)
                or len(approvals) != 2):
            raise ValueError("Recovery authorization is expired or must contain exactly two approvals.")
        authorities = set()
        for approval in approvals:
            if not isinstance(approval, dict):
                raise ValueError("Recovery approval record is invalid.")
            authority_id = approval.get("authority_id")
            if not isinstance(authority_id, str) or not authority_id or authority_id in authorities:
                raise ValueError("Dual-control approvals must come from distinct authorities.")
            if approval.get("bundle_sha256") != digest or approval.get("sequence") != sequence:
                raise ValueError("Recovery approval does not bind this exact bundle and sequence.")
            if approval.get("expires_at") != expires_at:
                raise ValueError("Recovery approval expiry does not match authorization.")
            approved_at = approval.get("approved_at")
            if (isinstance(approved_at, bool) or not isinstance(approved_at, int)
                    or approved_at < 0 or approved_at > expires_at or approved_at > now):
                raise ValueError("Recovery approval timestamp is invalid.")
            if approval_verifier(approval) is not True:
                raise ValueError("Recovery authority signature is invalid.")
            authorities.add(authority_id)
        return {"authorized": True, "bundle_sha256": digest,
                "sequence": sequence, "authorities": sorted(authorities),
                "expires_at": expires_at}


    def consume_dual_control_recovery_authorization(
        self, *, authorization: dict, bundle: dict, approval_verifier, now: int,
    ) -> dict:
        """Verify and atomically consume a dual-control authorization exactly once."""
        if not isinstance(authorization, dict):
            raise ValueError("Recovery authorization must be an object.")
        authorization_id = authorization.get("authorization_id")
        if (not isinstance(authorization_id, str) or not authorization_id.strip()
                or authorization_id != authorization_id.strip() or len(authorization_id) > 256):
            raise ValueError("Recovery authorization_id is invalid.")
        verified = self.verify_dual_control_recovery_authorization(
            authorization=authorization, bundle=bundle,
            approval_verifier=approval_verifier, now=now,
        )
        # Consume the exact signed approval set only once, even if a caller
        # attempts to replay it under a different authorization_id. Sorting by
        # authority makes the digest independent of list ordering.
        ordered_approvals = sorted(
            authorization["approvals"], key=lambda item: item["authority_id"],
        )
        approval_set_sha256 = hashlib.sha256(_canonical({
            "approvals": ordered_approvals,
            "bundle_sha256": verified["bundle_sha256"],
            "sequence": verified["sequence"],
            "expires_at": verified["expires_at"],
        })).hexdigest()
        try:
            with sqlite3.connect(self.database, timeout=10.0) as db:
                db.execute("BEGIN IMMEDIATE")
                previous = db.execute(
                    "SELECT event_hash FROM recovery_authorization_audit "
                    "ORDER BY event_id DESC LIMIT 1"
                ).fetchone()
                previous_hash = previous[0] if previous else "0" * 64
                event = {
                    "event_type": "RECOVERY_AUTHORIZATION_CONSUMED",
                    "authorization_id": authorization_id,
                    "bundle_sha256": verified["bundle_sha256"],
                    "sequence": verified["sequence"],
                    "authorities": verified["authorities"],
                    "approval_set_sha256": approval_set_sha256,
                    "consumed_at": now,
                    "expires_at": verified["expires_at"],
                }
                event_json = _canonical(event).decode("utf-8")
                event_hash = hashlib.sha256(
                    previous_hash.encode("ascii") + event_json.encode("utf-8")
                ).hexdigest()
                db.execute(
                    """INSERT INTO consumed_recovery_authorizations
                       (authorization_id,bundle_sha256,sequence,consumed_at,expires_at,
                        approval_set_sha256)
                       VALUES(?,?,?,?,?,?)""",
                    (authorization_id, verified["bundle_sha256"], verified["sequence"],
                     now, verified["expires_at"], approval_set_sha256),
                )
                db.execute(
                    """INSERT INTO recovery_authorization_audit
                       (authorization_id,event_json,previous_hash,event_hash)
                       VALUES(?,?,?,?)""",
                    (authorization_id, event_json, previous_hash, event_hash),
                )
        except sqlite3.IntegrityError as error:
            raise PermissionError(
                "Recovery authorization or its dual-control approval set has already been consumed."
            ) from error
        return {**verified, "authorization_id": authorization_id,
                "consumed_at": now, "consumed": True}

    def begin_recovery_execution(
        self, *, authorization_id: str, bundle: dict,
        idempotency_key: str, now: int,
    ) -> dict:
        """Durably move a consumed authorization into EXECUTION_STARTED exactly once.

        This method deliberately does not execute the restore operation. A caller
        must complete all witness, external-checkpoint and TSA gates before calling
        it, then invoke the executor only after this transaction commits.
        """
        if (not isinstance(authorization_id, str) or not authorization_id.strip()
                or authorization_id != authorization_id.strip()):
            raise ValueError("Recovery authorization_id is invalid.")
        if (not isinstance(idempotency_key, str) or not idempotency_key.strip()
                or idempotency_key != idempotency_key.strip()
                or len(idempotency_key) > 256):
            raise ValueError("Recovery execution idempotency_key is invalid.")
        if isinstance(now, bool) or not isinstance(now, int):
            raise ValueError("Recovery execution timestamp is invalid.")
        if not isinstance(bundle, dict):
            raise ValueError("Recovery execution bundle must be an object.")
        digest = _bundle_digest(bundle)
        with sqlite3.connect(self.database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            consumed = db.execute(
                "SELECT bundle_sha256,expires_at FROM consumed_recovery_authorizations "
                "WHERE authorization_id=?", (authorization_id,),
            ).fetchone()
            if consumed is None or consumed[0] != digest:
                raise PermissionError(
                    "Recovery execution requires a consumed authorization for this exact bundle."
                )
            if now > consumed[1]:
                raise PermissionError("Consumed recovery authorization has expired before execution start.")
            db.execute(
                """INSERT INTO recovery_execution_states
                   (authorization_id,bundle_sha256,idempotency_key,state,started_at,updated_at)
                   VALUES(?,?,?,'EXECUTION_STARTED',?,?)""",
                (authorization_id, digest, idempotency_key, now, now),
            )
        return {
            "authorization_id": authorization_id, "bundle_sha256": digest,
            "idempotency_key": idempotency_key, "state": "EXECUTION_STARTED",
            "started_at": now, "updated_at": now,
        }

    def execute_protected_recovery(
        self, *, authorization_id: str, bundle: dict, idempotency_key: str,
        now: int, attestation: dict, witness_key_registry,
        external_checkpoint_verifier, tsa_freshness_verifier,
        joint_security_reconciliation_verifier, executor,
    ) -> dict:
        """Verify all recovery gates, persist start, execute once, and persist result.

        External checkpoint and TSA verifiers must return exactly True. The joint
        security verifier must return a mapping with status exactly READY. Missing,
        ambiguous, or non-ready results fail closed before execution is persisted.
        An executor exception quarantines the started operation for reconciliation.
        """
        for name, callback in (
            ("external_checkpoint_verifier", external_checkpoint_verifier),
            ("tsa_freshness_verifier", tsa_freshness_verifier),
            ("joint_security_reconciliation_verifier", joint_security_reconciliation_verifier),
            ("executor", executor),
        ):
            if not callable(callback):
                raise TypeError(f"{name} must be callable.")
        digest = _bundle_digest(bundle)
        if not isinstance(attestation, dict):
            raise ValueError("Witness attestation must be an object.")
        if attestation.get("bundle_sha256") != digest:
            raise PermissionError("Witness attestation does not bind the exact recovery bundle.")
        try:
            sequence = bundle["checkpoint"]["sequence"]
        except (KeyError, TypeError) as error:
            raise ValueError("Recovery bundle checkpoint sequence is missing.") from error
        if attestation.get("sequence") != sequence:
            raise PermissionError("Witness attestation sequence does not match the recovery bundle.")
        witnessed_at = attestation.get("witnessed_at")
        if (isinstance(witnessed_at, bool) or not isinstance(witnessed_at, int)
                or witnessed_at < 0 or witnessed_at > now):
            raise PermissionError("Witness attestation timestamp is invalid or in the future.")
        self.verify_attestation(
            attestation=attestation, key_registry=witness_key_registry,
        )
        if external_checkpoint_verifier(bundle, attestation, now) is not True:
            raise PermissionError("External recovery checkpoint verification failed.")
        if tsa_freshness_verifier(bundle, attestation, now) is not True:
            raise PermissionError("TSA freshness verification failed.")
        readiness = joint_security_reconciliation_verifier(bundle, attestation, now)
        if not isinstance(readiness, dict) or readiness.get("status") != "READY":
            status = readiness.get("status") if isinstance(readiness, dict) else "INVALID"
            raise PermissionError(
                f"Joint recovery security reconciliation is not READY (status={status})."
            )

        started = self.begin_recovery_execution(
            authorization_id=authorization_id, bundle=bundle,
            idempotency_key=idempotency_key, now=now,
        )
        try:
            result = executor(bundle=bundle, idempotency_key=idempotency_key)
            if not isinstance(result, dict):
                raise TypeError("Recovery executor must return a result object.")
            result_digest = hashlib.sha256(_canonical(result)).hexdigest()
            return self.complete_recovery_execution(
                authorization_id=authorization_id, bundle=bundle,
                result_digest=result_digest, now=now,
            )
        except Exception as error:
            current = self.get_recovery_execution_state(
                authorization_id=authorization_id,
            )
            if current is not None and current["state"] == "EXECUTION_STARTED":
                self.require_recovery_reconciliation(
                    authorization_id=authorization_id,
                    reason=f"protected recovery executor failed: {type(error).__name__}",
                    now=now,
                )
            raise

    def complete_recovery_execution(
        self, *, authorization_id: str, bundle: dict,
        result_digest: str, now: int,
    ) -> dict:
        """Mark a started restore complete; never create or restart execution."""
        if isinstance(now, bool) or not isinstance(now, int):
            raise ValueError("Recovery execution timestamp is invalid.")
        if (not isinstance(result_digest, str) or len(result_digest) != 64
                or any(ch not in "0123456789abcdef" for ch in result_digest)):
            raise ValueError("Recovery execution result digest is invalid.")
        digest = _bundle_digest(bundle)
        with sqlite3.connect(self.database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT bundle_sha256,state FROM recovery_execution_states "
                "WHERE authorization_id=?", (authorization_id,),
            ).fetchone()
            if row is None or row[0] != digest:
                raise PermissionError("No matching started recovery execution exists.")
            if row[1] != "EXECUTION_STARTED":
                raise PermissionError("Recovery execution is not in EXECUTION_STARTED state.")
            changed = db.execute(
                """UPDATE recovery_execution_states
                   SET state='EXECUTED',updated_at=?,result_digest=?
                   WHERE authorization_id=? AND state='EXECUTION_STARTED'""",
                (now, result_digest, authorization_id),
            ).rowcount
            if changed != 1:
                raise PermissionError("Recovery execution state changed concurrently.")
        return {
            "authorization_id": authorization_id, "bundle_sha256": digest,
            "state": "EXECUTED", "updated_at": now,
            "result_digest": result_digest,
        }

    def require_recovery_reconciliation(
        self, *, authorization_id: str, reason: str, now: int,
    ) -> dict:
        """Quarantine an interrupted/uncertain restore; it cannot be retried in place."""
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 1024:
            raise ValueError("Recovery reconciliation reason is invalid.")
        if isinstance(now, bool) or not isinstance(now, int):
            raise ValueError("Recovery execution timestamp is invalid.")
        with sqlite3.connect(self.database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT bundle_sha256,state FROM recovery_execution_states "
                "WHERE authorization_id=?", (authorization_id,),
            ).fetchone()
            if row is None or row[1] != "EXECUTION_STARTED":
                raise PermissionError("Only a started recovery can require reconciliation.")
            db.execute(
                """UPDATE recovery_execution_states
                   SET state='REQUIRES_RECONCILIATION',updated_at=?,reconciliation_reason=?
                   WHERE authorization_id=? AND state='EXECUTION_STARTED'""",
                (now, reason.strip(), authorization_id),
            )
        return {
            "authorization_id": authorization_id, "bundle_sha256": row[0],
            "state": "REQUIRES_RECONCILIATION", "updated_at": now,
            "reason": reason,
        }

    def reconcile_recovery_execution_with_dual_control(
        self, *, authorization_id: str, receipt: dict, operator_approval: dict,
        receipt_verifier, approval_verifier: Ed25519DualControlApprovalVerifier,
        now: int,
    ) -> dict:
        """Reconcile only after receipt validation and receipt-bound Ed25519 approval.

        This is the production-oriented entry point for the signed dual-control
        path. The trusted approver key set must be provisioned independently.
        """
        if not isinstance(approval_verifier, Ed25519DualControlApprovalVerifier):
            raise TypeError("A trusted Ed25519 dual-control approval verifier is required.")
        if not isinstance(receipt, dict):
            raise ValueError("Recovery outcome receipt must be an object.")
        receipt_sha256 = hashlib.sha256(_canonical(receipt)).hexdigest()

        def verify_bound_approval(approval):
            return approval_verifier.verify(
                approval, authorization_id=authorization_id,
                receipt_sha256=receipt_sha256, now=now,
            )

        return self.reconcile_recovery_execution(
            authorization_id=authorization_id, receipt=receipt,
            operator_approval=operator_approval,
            receipt_verifier=receipt_verifier,
            operator_approval_verifier=verify_bound_approval, now=now,
        )

    def reconcile_recovery_execution(
        self, *, authorization_id: str, receipt: dict, operator_approval: dict,
        receipt_verifier, operator_approval_verifier, now: int,
    ) -> dict:
        """Resolve a quarantined execution only with independently verified evidence.

        A confirmed execution may be closed as EXECUTED. A confirmed non-execution
        remains quarantined and requires a new authorization; this method never
        reopens or retries a consumed authorization.
        """
        if not isinstance(authorization_id, str) or not authorization_id.strip():
            raise ValueError("Recovery reconciliation authorization_id is invalid.")
        if not isinstance(receipt, dict) or not isinstance(operator_approval, dict):
            raise ValueError("Recovery receipt and operator approval must be objects.")
        if not callable(receipt_verifier) or not callable(operator_approval_verifier):
            raise TypeError("Receipt and operator approval verifiers must be callable.")
        if isinstance(now, bool) or not isinstance(now, int) or now < 0:
            raise ValueError("Recovery reconciliation timestamp is invalid.")
        if receipt_verifier(receipt) is not True:
            raise PermissionError("Independent recovery outcome receipt verification failed.")
        if operator_approval_verifier(operator_approval) is not True:
            raise PermissionError("Independent operator reconciliation approval failed.")
        outcome = receipt.get("outcome")
        if outcome not in ("EXECUTED", "NOT_EXECUTED"):
            raise ValueError("Recovery outcome receipt has an unsupported outcome.")
        if receipt.get("authorization_id") != authorization_id:
            raise PermissionError("Recovery outcome receipt authorization mismatch.")
        observed_at = receipt.get("observed_at")
        if (isinstance(observed_at, bool) or not isinstance(observed_at, int)
                or observed_at < 0 or observed_at > now):
            raise ValueError("Recovery outcome receipt timestamp is invalid.")
        receipt_digest = hashlib.sha256(_canonical(receipt)).hexdigest()
        approval_digest = hashlib.sha256(_canonical(operator_approval)).hexdigest()
        result_digest = receipt.get("result_digest")
        if outcome == "EXECUTED" and (
            not isinstance(result_digest, str) or len(result_digest) != 64
            or any(ch not in "0123456789abcdef" for ch in result_digest)
        ):
            raise ValueError("Executed outcome receipt must contain a valid result digest.")
        with sqlite3.connect(self.database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT bundle_sha256,idempotency_key,state
                   FROM recovery_execution_states WHERE authorization_id=?""",
                (authorization_id,),
            ).fetchone()
            if row is None or row[2] != "REQUIRES_RECONCILIATION":
                raise PermissionError("Only a quarantined recovery execution can be reconciled.")
            if receipt.get("bundle_sha256") != row[0]:
                raise PermissionError("Recovery outcome receipt bundle digest mismatch.")
            if receipt.get("idempotency_key") != row[1]:
                raise PermissionError("Recovery outcome receipt idempotency key mismatch.")
            if outcome == "EXECUTED":
                changed = db.execute(
                    """UPDATE recovery_execution_states
                       SET state='EXECUTED',updated_at=?,result_digest=?,
                           reconciliation_reason=NULL
                       WHERE authorization_id=? AND state='REQUIRES_RECONCILIATION'""",
                    (now, result_digest, authorization_id),
                ).rowcount
                if changed != 1:
                    raise PermissionError("Recovery execution changed concurrently.")
                state = "EXECUTED"
            else:
                reason = "independent evidence confirms non-execution; fresh authorization required"
                db.execute(
                    """UPDATE recovery_execution_states
                       SET updated_at=?,reconciliation_reason=?
                       WHERE authorization_id=? AND state='REQUIRES_RECONCILIATION'""",
                    (now, reason, authorization_id),
                )
                state = "REAUTHORIZATION_REQUIRED"
            previous = db.execute(
                """SELECT event_hash FROM recovery_execution_reconciliation_audit
                   ORDER BY event_id DESC LIMIT 1"""
            ).fetchone()
            previous_hash = previous[0] if previous else "0" * 64
            event = {
                "authorization_id": authorization_id, "outcome": outcome,
                "state": state, "receipt_sha256": receipt_digest,
                "operator_approval_sha256": approval_digest, "occurred_at": now,
                "previous_hash": previous_hash,
            }
            event_hash = hashlib.sha256(_canonical(event)).hexdigest()
            db.execute(
                """INSERT INTO recovery_execution_reconciliation_audit
                   (authorization_id,event_json,previous_hash,event_hash)
                   VALUES(?,?,?,?)""",
                (authorization_id, _canonical(event).decode("utf-8"),
                 previous_hash, event_hash),
            )
        return {
            "authorization_id": authorization_id, "state": state,
            "outcome": outcome, "receipt_sha256": receipt_digest,
            "operator_approval_sha256": approval_digest,
            "audit_event_hash": event_hash,
        }

    def verify_recovery_execution_reconciliation_audit(self) -> dict:
        """Verify the append-only reconciliation decision hash chain."""
        with sqlite3.connect(self.database, timeout=10.0) as db:
            rows = db.execute(
                """SELECT authorization_id,event_json,previous_hash,event_hash
                   FROM recovery_execution_reconciliation_audit ORDER BY event_id"""
            ).fetchall()
        previous_hash = "0" * 64
        for authorization_id, event_json, stored_previous, stored_hash in rows:
            if stored_previous != previous_hash:
                raise ValueError("Recovery reconciliation audit predecessor mismatch.")
            try:
                event = json.loads(event_json)
            except (TypeError, json.JSONDecodeError) as error:
                raise ValueError("Recovery reconciliation audit event is invalid.") from error
            if event.get("authorization_id") != authorization_id:
                raise ValueError("Recovery reconciliation audit identity mismatch.")
            if event.get("previous_hash") != previous_hash:
                raise ValueError("Recovery reconciliation audit event linkage mismatch.")
            if hashlib.sha256(_canonical(event)).hexdigest() != stored_hash:
                raise ValueError("Recovery reconciliation audit hash mismatch.")
            previous_hash = stored_hash
        return {"valid": True, "events_verified": len(rows), "head_hash": previous_hash}

    def quarantine_incomplete_recovery_executions(
        self, *, now: int, reason: str = "service restart found an incomplete execution",
    ) -> dict:
        """Fail closed on every durable start left unresolved by a prior process.

        This is a startup reconciliation primitive, not permission to retry a
        restore. It atomically moves all EXECUTION_STARTED records to
        REQUIRES_RECONCILIATION and returns their identifiers for operator review.
        """
        if isinstance(now, bool) or not isinstance(now, int) or now < 0:
            raise ValueError("Recovery reconciliation timestamp is invalid.")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 1024:
            raise ValueError("Recovery reconciliation reason is invalid.")
        with sqlite3.connect(self.database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                """SELECT authorization_id,bundle_sha256,idempotency_key,started_at
                   FROM recovery_execution_states
                   WHERE state='EXECUTION_STARTED'
                   ORDER BY started_at,authorization_id"""
            ).fetchall()
            if rows:
                db.execute(
                    """UPDATE recovery_execution_states
                       SET state='REQUIRES_RECONCILIATION',updated_at=?,
                           reconciliation_reason=?
                       WHERE state='EXECUTION_STARTED'""",
                    (now, reason.strip()),
                )
        quarantined = [
            {
                "authorization_id": row[0], "bundle_sha256": row[1],
                "idempotency_key": row[2], "started_at": row[3],
                "state": "REQUIRES_RECONCILIATION",
            }
            for row in rows
        ]
        return {"quarantined_count": len(quarantined), "executions": quarantined}

    def get_recovery_execution_state(self, *, authorization_id: str) -> dict | None:
        """Read durable recovery execution state for crash reconciliation."""
        with sqlite3.connect(self.database, timeout=10.0) as db:
            row = db.execute(
                """SELECT bundle_sha256,idempotency_key,state,started_at,updated_at,
                          result_digest,reconciliation_reason
                   FROM recovery_execution_states WHERE authorization_id=?""",
                (authorization_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "authorization_id": authorization_id, "bundle_sha256": row[0],
            "idempotency_key": row[1], "state": row[2], "started_at": row[3],
            "updated_at": row[4], "result_digest": row[5],
            "reconciliation_reason": row[6],
        }

    def verify_recovery_authorization_audit(self) -> dict:
        """Verify the append-only hash chain for consumed recovery authorizations."""
        with sqlite3.connect(self.database, timeout=10.0) as db:
            rows = db.execute(
                "SELECT authorization_id,event_json,previous_hash,event_hash "
                "FROM recovery_authorization_audit ORDER BY event_id"
            ).fetchall()
        previous_hash = "0" * 64
        for expected_id, event_json, stored_previous, stored_hash in rows:
            if stored_previous != previous_hash:
                raise ValueError("Recovery authorization audit chain predecessor mismatch.")
            try:
                event = json.loads(event_json)
            except (TypeError, json.JSONDecodeError) as error:
                raise ValueError("Recovery authorization audit event is invalid.") from error
            if event.get("authorization_id") != expected_id:
                raise ValueError("Recovery authorization audit identity mismatch.")
            calculated = hashlib.sha256(
                previous_hash.encode("ascii") + _canonical(event).decode("utf-8").encode("utf-8")
            ).hexdigest()
            if calculated != stored_hash:
                raise ValueError("Recovery authorization audit hash mismatch.")
            previous_hash = stored_hash
        return {"valid": True, "events_verified": len(rows),
                "head_hash": previous_hash}

    def verify_ipc_key_audit_chain(self) -> dict:
        """Verify the IPC credential lifecycle ledger before checkpointing it."""
        with sqlite3.connect(self.database, timeout=10.0) as db:
            rows = db.execute(
                """SELECT sequence,principal,event_type,key_version,occurred_at,
                          previous_hash,event_hash
                   FROM recovery_ipc_audit_events ORDER BY sequence"""
            ).fetchall()
        previous_hash = "0" * 64
        for expected_sequence, row in enumerate(rows, start=1):
            sequence, principal, event_type, key_version, occurred_at, stored_previous, stored_hash = row
            event = {
                "principal": principal, "event_type": event_type,
                "key_version": key_version, "occurred_at": occurred_at,
                "previous_hash": previous_hash,
            }
            calculated = hashlib.sha256(_canonical(event)).hexdigest()
            if (sequence != expected_sequence or stored_previous != previous_hash
                    or stored_hash != calculated):
                raise ValueError("IPC credential audit chain integrity verification failed.")
            previous_hash = stored_hash
        return {"valid": True, "events_verified": len(rows), "head_hash": previous_hash}

    def create_ipc_key_audit_checkpoint(self, *, generated_at: int | None = None) -> dict:
        """Create a signed checkpoint for the IPC credential lifecycle hash chain."""
        created_at = int(time.time()) if generated_at is None else generated_at
        if isinstance(created_at, bool) or not isinstance(created_at, int):
            raise ValueError("IPC audit checkpoint timestamp must be an integer.")
        audit = self.verify_ipc_key_audit_chain()
        payload = {
            "schema_version": 1,
            "checkpoint_type": "IPC_CREDENTIAL_AUDIT_HEAD",
            "event_count": audit["events_verified"],
            "head_hash": audit["head_hash"],
            "generated_at": created_at,
            "key_id": self.key_id,
            "key_version": self.key_version,
        }
        signature = self.signing_key.sign(_canonical(payload))
        return {**payload, "signature": base64.b64encode(signature).decode("ascii")}

    def publish_ipc_key_audit_checkpoint(
        self, *, external_store, key_registry, generated_at: int | None = None,
    ) -> dict:
        """Publish and read back a signed IPC credential audit checkpoint."""
        checkpoint = self.create_ipc_key_audit_checkpoint(generated_at=generated_at)
        self.verify_recovery_audit_checkpoint(checkpoint=checkpoint, key_registry=key_registry)
        if not callable(getattr(external_store, "put_if_newer", None)) or not callable(
            getattr(external_store, "get_latest", None)
        ):
            raise ValueError("External checkpoint store lacks atomic put_if_newer/get_latest.")
        if external_store.put_if_newer(checkpoint) is not True:
            raise RuntimeError("External IPC audit checkpoint publication was not accepted.")
        retained = external_store.get_latest()
        if retained != checkpoint:
            raise RuntimeError("External IPC audit checkpoint read-back mismatch.")
        self.verify_recovery_audit_checkpoint(checkpoint=retained, key_registry=key_registry)
        return {"published": True, "event_count": checkpoint["event_count"],
                "head_hash": checkpoint["head_hash"], "generated_at": checkpoint["generated_at"]}

    def verify_local_ipc_audit_against_external_checkpoint(
        self, *, checkpoint: dict, key_registry,
    ) -> dict:
        """Fail closed unless local IPC credential history matches a signed external head."""
        self.verify_recovery_audit_checkpoint(checkpoint=checkpoint, key_registry=key_registry)
        if checkpoint.get("checkpoint_type") != "IPC_CREDENTIAL_AUDIT_HEAD":
            raise ValueError("External checkpoint is not an IPC credential audit checkpoint.")
        local = self.verify_ipc_key_audit_chain()
        if (local["events_verified"] != checkpoint["event_count"]
                or local["head_hash"] != checkpoint["head_hash"]):
            raise ValueError("Local IPC credential audit does not match external checkpoint.")
        return {"valid": True, "events_verified": local["events_verified"],
                "head_hash": local["head_hash"], "checkpoint_generated_at": checkpoint["generated_at"]}

    def create_recovery_audit_checkpoint(self, *, generated_at: int | None = None) -> dict:
        """Create a signed, portable checkpoint for external anchoring of the audit chain."""
        created_at = int(time.time()) if generated_at is None else generated_at
        if isinstance(created_at, bool) or not isinstance(created_at, int):
            raise ValueError("Audit checkpoint timestamp must be an integer.")
        audit = self.verify_recovery_authorization_audit()
        payload = {
            "schema_version": 1,
            "checkpoint_type": "RECOVERY_AUTHORIZATION_AUDIT_HEAD",
            "event_count": audit["events_verified"],
            "head_hash": audit["head_hash"],
            "generated_at": created_at,
            "key_id": self.key_id,
            "key_version": self.key_version,
        }
        signature = self.signing_key.sign(_canonical(payload))
        return {**payload, "signature": base64.b64encode(signature).decode("ascii")}

    @staticmethod
    def verify_recovery_audit_checkpoint(*, checkpoint: dict, key_registry) -> None:
        """Verify an exported audit-head checkpoint using historical key-version rules."""
        if not isinstance(checkpoint, dict):
            raise ValueError("Recovery audit checkpoint must be an object.")
        try:
            payload = {
                "schema_version": checkpoint["schema_version"],
                "checkpoint_type": checkpoint["checkpoint_type"],
                "event_count": checkpoint["event_count"],
                "head_hash": checkpoint["head_hash"],
                "generated_at": checkpoint["generated_at"],
                "key_id": checkpoint["key_id"],
                "key_version": checkpoint["key_version"],
            }
            signature = base64.b64decode(checkpoint["signature"], validate=True)
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("Recovery audit checkpoint encoding is invalid.") from error
        if (payload["schema_version"] != 1
                or payload["checkpoint_type"] not in {
                    "RECOVERY_AUTHORIZATION_AUDIT_HEAD", "IPC_CREDENTIAL_AUDIT_HEAD"
                }
                or isinstance(payload["event_count"], bool)
                or not isinstance(payload["event_count"], int) or payload["event_count"] < 0
                or not isinstance(payload["head_hash"], str)
                or len(payload["head_hash"]) != 64
                or isinstance(payload["generated_at"], bool)
                or not isinstance(payload["generated_at"], int)
                or not isinstance(payload["key_id"], str) or not payload["key_id"]
                or isinstance(payload["key_version"], bool)
                or not isinstance(payload["key_version"], int) or payload["key_version"] < 1
                or len(signature) != 64):
            raise ValueError("Recovery audit checkpoint fields are invalid.")
        if not callable(getattr(key_registry, "verify_checkpoint_signature", None)):
            raise ValueError("Audit checkpoint key registry lacks historical verification.")
        key_registry.verify_checkpoint_signature(
            key_id=payload["key_id"], version=payload["key_version"],
            signed_at=payload["generated_at"], payload=_canonical(payload),
            signature=signature,
        )

    def publish_recovery_audit_checkpoint(
        self, *, external_store, key_registry, generated_at: int | None = None,
    ) -> dict:
        """Publish a signed audit head using an independently operated CAS store.

        external_store must implement put_if_newer(checkpoint) and get_latest().
        The store must enforce monotonic versions atomically across all writers.
        """
        if not callable(getattr(external_store, "put_if_newer", None)) or not callable(
            getattr(external_store, "get_latest", None)
        ):
            raise ValueError("External checkpoint store lacks atomic put_if_newer/get_latest.")
        checkpoint = self.create_recovery_audit_checkpoint(generated_at=generated_at)
        self.verify_recovery_audit_checkpoint(
            checkpoint=checkpoint, key_registry=key_registry,
        )
        stored = external_store.put_if_newer(checkpoint)
        if stored is not True:
            raise RuntimeError("External checkpoint publication was not accepted.")
        retained = external_store.get_latest()
        if retained != checkpoint:
            raise RuntimeError("External checkpoint read-back does not match the published checkpoint.")
        self.verify_recovery_audit_checkpoint(
            checkpoint=retained, key_registry=key_registry,
        )
        return {
            "published": True,
            "event_count": checkpoint["event_count"],
            "head_hash": checkpoint["head_hash"],
            "generated_at": checkpoint["generated_at"],
            "key_id": checkpoint["key_id"],
            "key_version": checkpoint["key_version"],
        }

    def verify_latest_external_audit_checkpoint(
        self, *, external_store, key_registry,
    ) -> dict:
        """Read and verify the independently retained checkpoint against local audit state."""
        if not callable(getattr(external_store, "get_latest", None)):
            raise ValueError("External checkpoint store lacks get_latest.")
        checkpoint = external_store.get_latest()
        if checkpoint is None:
            raise ValueError("No independently retained recovery audit checkpoint exists.")
        return self.verify_local_audit_against_external_checkpoint(
            checkpoint=checkpoint, key_registry=key_registry,
        )

    def verify_local_audit_against_external_checkpoint(
        self, *, checkpoint: dict, key_registry,
    ) -> dict:
        """Fail closed unless the verified local audit head exactly matches an independently retained checkpoint."""
        self.verify_recovery_audit_checkpoint(
            checkpoint=checkpoint, key_registry=key_registry,
        )
        local = self.verify_recovery_authorization_audit()
        if (local["events_verified"] != checkpoint["event_count"]
                or local["head_hash"] != checkpoint["head_hash"]):
            raise ValueError(
                "Local recovery audit does not match the independently retained checkpoint."
            )
        return {
            "valid": True,
            "events_verified": local["events_verified"],
            "head_hash": local["head_hash"],
            "checkpoint_generated_at": checkpoint["generated_at"],
        }

    def reconcile_recovery_security_state(
        self, *, ipc_checkpoint: dict | None,
        authorization_checkpoint: dict | None, key_registry,
        now: int, max_checkpoint_age_seconds: int = 300,
        max_checkpoint_skew_seconds: int = 30,
    ) -> dict:
        """Fail closed unless both independently signed audit heads match local state."""
        if isinstance(now, bool) or not isinstance(now, int):
            raise ValueError("Reconciliation time must be an integer.")
        if (isinstance(max_checkpoint_age_seconds, bool)
                or not isinstance(max_checkpoint_age_seconds, int)
                or max_checkpoint_age_seconds <= 0):
            raise ValueError("Checkpoint maximum age must be a positive integer.")
        if (isinstance(max_checkpoint_skew_seconds, bool)
                or not isinstance(max_checkpoint_skew_seconds, int)
                or max_checkpoint_skew_seconds < 0):
            raise ValueError("Checkpoint maximum skew must be a non-negative integer.")
        if ipc_checkpoint is None or authorization_checkpoint is None:
            raise PermissionError("Recovery security checkpoint is missing; readiness is BLOCKED.")
        expected = (
            (ipc_checkpoint, "IPC_CREDENTIAL_AUDIT_HEAD"),
            (authorization_checkpoint, "RECOVERY_AUTHORIZATION_AUDIT_HEAD"),
        )
        verified = {}
        for checkpoint, checkpoint_type in expected:
            self.verify_recovery_audit_checkpoint(
                checkpoint=checkpoint, key_registry=key_registry,
            )
            if checkpoint.get("checkpoint_type") != checkpoint_type:
                raise PermissionError("Recovery security checkpoint stream type mismatch.")
            generated_at = checkpoint["generated_at"]
            if generated_at > now or now - generated_at > max_checkpoint_age_seconds:
                raise PermissionError("Recovery security checkpoint is stale or future-dated.")
            verified[checkpoint_type] = checkpoint

        ipc_local = self.verify_ipc_key_audit_chain()
        auth_local = self.verify_recovery_authorization_audit()
        comparisons = (
            (ipc_local, verified["IPC_CREDENTIAL_AUDIT_HEAD"]),
            (auth_local, verified["RECOVERY_AUTHORIZATION_AUDIT_HEAD"]),
        )
        for local, checkpoint in comparisons:
            if (local["events_verified"] != checkpoint["event_count"]
                    or local["head_hash"] != checkpoint["head_hash"]):
                raise PermissionError("Local recovery security ledger differs from its external checkpoint.")

        checkpoint_skew = abs(
            verified["IPC_CREDENTIAL_AUDIT_HEAD"]["generated_at"]
            - verified["RECOVERY_AUTHORIZATION_AUDIT_HEAD"]["generated_at"]
        )
        if checkpoint_skew > max_checkpoint_skew_seconds:
            return {
                "status": "REQUIRES_RECONCILIATION",
                "reason": "Signed audit checkpoints do not represent a sufficiently close snapshot.",
                "checkpoint_skew_seconds": checkpoint_skew,
                "max_checkpoint_skew_seconds": max_checkpoint_skew_seconds,
            }
        return {
            "status": "READY",
            "checkpoint_skew_seconds": checkpoint_skew,
            "ipc_credential_audit": {
                "events_verified": ipc_local["events_verified"],
                "head_hash": ipc_local["head_hash"],
            },
            "recovery_authorization_audit": {
                "events_verified": auth_local["events_verified"],
                "head_hash": auth_local["head_hash"],
            },
            "checkpoints_verified": 2,
            "checked_at": now,
        }

    @staticmethod
    def verify_attestation(*, attestation: dict, key_registry) -> None:
        """Verify current or historical witness attestations through the root-authorized registry."""
        if not isinstance(attestation, dict):
            raise ValueError("Witness attestation must be an object.")
        try:
            key_id = attestation["key_id"]
            key_version = attestation["key_version"]
            signed_at = attestation["witnessed_at"]
            signature = base64.b64decode(attestation["signature"], validate=True)
            payload = {
                "schema_version": attestation["schema_version"],
                "bundle_sha256": attestation["bundle_sha256"],
                "sequence": attestation["sequence"],
                "witnessed_at": signed_at,
                "nonce": attestation["nonce"],
                "key_id": key_id,
                "key_version": key_version,
            }
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("Witness attestation encoding is invalid.") from error
        if (not isinstance(key_id, str) or not key_id
                or isinstance(key_version, bool) or not isinstance(key_version, int)
                or key_version < 1 or isinstance(signed_at, bool)
                or not isinstance(signed_at, int) or len(signature) != 64):
            raise ValueError("Witness attestation key reference or signature is invalid.")
        if payload["schema_version"] != 1:
            raise ValueError("Unsupported witness attestation schema version.")
        if (not isinstance(payload["bundle_sha256"], str)
                or len(payload["bundle_sha256"]) != 64
                or isinstance(payload["sequence"], bool)
                or not isinstance(payload["sequence"], int) or payload["sequence"] < 0
                or not isinstance(payload["nonce"], str) or not payload["nonce"]):
            raise ValueError("Witness attestation payload fields are invalid.")
        if not callable(getattr(key_registry, "verify_checkpoint_signature", None)):
            raise ValueError("Witness key registry does not support historical signature verification.")
        key_registry.verify_checkpoint_signature(
            key_id=key_id, version=key_version, signed_at=signed_at,
            payload=_canonical(payload), signature=signature,
        )


class SignedExternalCheckpointStore:
    """Ed25519-authenticated monotonic checkpoints with explicit signer trust.

    Trusted signer keys are provisioned out-of-band. Rotation is performed by
    constructing a new writer with the new active key and the full trusted key
    set; old keys remain verification-only until explicitly revoked.
    """
    def __init__(self, *, store, signing_key: Ed25519PrivateKey,
                 trusted_public_key: bytes | None = None,
                 key_id: str, key_version: int = 1,
                 trusted_signers: dict | None = None,
                 revoked_signers: set | None = None):
        if not callable(getattr(store, "put_if_newer", None)) or not callable(getattr(store, "get_latest", None)):
            raise TypeError("Checkpoint store must support put_if_newer and get_latest.")
        if not isinstance(signing_key, Ed25519PrivateKey):
            raise TypeError("Checkpoint signing key must be an Ed25519 private key.")
        if not isinstance(key_id, str) or not key_id.strip() or len(key_id) > 128:
            raise ValueError("Checkpoint signing key ID is invalid.")
        if isinstance(key_version, bool) or not isinstance(key_version, int) or key_version < 1:
            raise ValueError("Checkpoint signing key version is invalid.")
        derived = signing_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
        )
        trust = dict(trusted_signers or {})
        if trusted_public_key is not None:
            trust[(key_id, key_version)] = trusted_public_key
        if not trust:
            raise ValueError("At least one trusted checkpoint signer is required.")
        parsed = {}
        for identity, public_bytes in trust.items():
            if (not isinstance(identity, tuple) or len(identity) != 2
                    or not isinstance(identity[0], str) or not identity[0].strip()
                    or isinstance(identity[1], bool) or not isinstance(identity[1], int)
                    or identity[1] < 1 or not isinstance(public_bytes, bytes)
                    or len(public_bytes) != 32):
                raise ValueError("Trusted checkpoint signer entry is invalid.")
            parsed[identity] = Ed25519PublicKey.from_public_bytes(public_bytes)
        active = (key_id, key_version)
        if active not in parsed or parsed[active].public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw
        ) != derived:
            raise ValueError("Active checkpoint signer does not match its trusted public key.")
        revoked = set(revoked_signers or set())
        if not revoked.issubset(set(parsed)):
            raise ValueError("Revoked checkpoint signer is not in the trusted signer set.")
        if active in revoked:
            raise ValueError("A revoked checkpoint signing key cannot be active.")
        self.store = store
        self.signing_key = signing_key
        self.trusted_signers = parsed
        self.revoked_signers = revoked
        self.key_id = key_id
        self.key_version = key_version

    def put_if_newer(self, checkpoint: dict) -> bool:
        if not isinstance(checkpoint, dict):
            raise ValueError("Checkpoint must be an object.")
        # Never overwrite a retained record until its signature and signer
        # status have been verified. Otherwise a higher sequence could mask
        # evidence that the independent anchor was tampered with.
        self.get_latest()
        payload = {
            "schema_version": 1,
            "event_count": checkpoint.get("event_count"),
            "head_hash": checkpoint.get("head_hash"),
            "key_id": self.key_id,
            "key_version": self.key_version,
        }
        signature = self.signing_key.sign(_canonical(payload))
        return self.store.put_if_newer({
            **payload, "signature": base64.b64encode(signature).decode("ascii"),
        })

    def get_latest(self) -> dict | None:
        envelope = self.store.get_latest()
        if envelope is None:
            return None
        if not isinstance(envelope, dict):
            raise PermissionError("Signed external checkpoint envelope is invalid.")
        signature_text = envelope.get("signature")
        payload = {key: value for key, value in envelope.items() if key != "signature"}
        identity = (payload.get("key_id"), payload.get("key_version"))
        verifier = self.trusted_signers.get(identity)
        if verifier is None or identity in self.revoked_signers:
            raise PermissionError("External checkpoint signer is unknown or revoked.")
        if payload.get("schema_version") != 1:
            raise PermissionError("External checkpoint schema version is unsupported.")
        try:
            signature = base64.b64decode(signature_text, validate=True)
            verifier.verify(signature, _canonical(payload))
        except (ValueError, TypeError, InvalidSignature) as error:
            raise PermissionError("External checkpoint signature verification failed.") from error
        count, head = payload.get("event_count"), payload.get("head_hash")
        if (isinstance(count, bool) or not isinstance(count, int) or count < 0
                or not isinstance(head, str) or len(head) != 64
                or any(c not in "0123456789abcdef" for c in head)):
            raise PermissionError("External checkpoint sequence or hash is invalid.")
        return {"schema_version": 1, "event_count": count, "head_hash": head}


class SQLiteOperatorKeyLifecycleRegistry:
    """Durable allow-list for operator Ed25519 keys with rotation and revocation.

    Store this registry in a separately administered database with restricted
    write access and protected backups. SQLite is a local persistence adapter,
    not an independent identity provider or HSM.
    """

    def __init__(self, *, database: str | Path,
                 external_checkpoint_store=None):
        self.database = str(database)
        self.external_checkpoint_store = external_checkpoint_store
        if (external_checkpoint_store is not None
                and not callable(getattr(external_checkpoint_store, "put_if_newer", None))
                or external_checkpoint_store is not None
                and not callable(getattr(external_checkpoint_store, "get_latest", None))):
            raise TypeError("External checkpoint store must support put_if_newer and get_latest.")
        Path(self.database).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.database, timeout=10.0) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS operator_signing_keys (
                    operator_id TEXT NOT NULL,
                    key_version INTEGER NOT NULL,
                    public_key BLOB NOT NULL,
                    fingerprint TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('ACTIVE','REVOKED')),
                    valid_from INTEGER NOT NULL,
                    valid_until INTEGER,
                    revoked_at INTEGER,
                    PRIMARY KEY(operator_id,key_version)
                )
            """)
            db.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS one_active_operator_key
                ON operator_signing_keys(operator_id) WHERE status='ACTIVE'
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS operator_key_lifecycle_audit (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_json TEXT NOT NULL,
                    previous_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL UNIQUE
                )
            """)

    @staticmethod
    def _validate_key(operator_id: str, public_key: bytes, now: int):
        if not isinstance(operator_id, str) or not operator_id.strip() or len(operator_id) > 128:
            raise ValueError("Operator identity is invalid.")
        if not isinstance(public_key, bytes) or len(public_key) != 32:
            raise ValueError("Operator Ed25519 public key must be 32 bytes.")
        if isinstance(now, bool) or not isinstance(now, int) or now < 0:
            raise ValueError("Operator key lifecycle timestamp is invalid.")
        Ed25519PublicKey.from_public_bytes(public_key)

    def _append_audit(self, db, event: dict):
        previous = db.execute(
            "SELECT event_hash FROM operator_key_lifecycle_audit ORDER BY event_id DESC LIMIT 1"
        ).fetchone()
        previous_hash = "0" * 64 if previous is None else previous[0]
        encoded = _canonical(event).decode("utf-8")
        event_hash = hashlib.sha256(
            previous_hash.encode("ascii") + encoded.encode("utf-8")
        ).hexdigest()
        db.execute(
            "INSERT INTO operator_key_lifecycle_audit(event_json,previous_hash,event_hash) VALUES(?,?,?)",
            (encoded, previous_hash, event_hash),
        )

    def register_operator_key(self, *, operator_id: str, public_key: bytes,
                              now: int, valid_until: int | None = None) -> dict:
        self._validate_key(operator_id, public_key, now)
        if valid_until is not None and (
            isinstance(valid_until, bool) or not isinstance(valid_until, int)
            or valid_until <= now
        ):
            raise ValueError("Operator key validity end must be later than registration.")
        fingerprint = hashlib.sha256(public_key).hexdigest()
        with sqlite3.connect(self.database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            active = db.execute(
                "SELECT key_version FROM operator_signing_keys WHERE operator_id=? AND status='ACTIVE'",
                (operator_id,),
            ).fetchone()
            if active is not None:
                raise ValueError("Operator already has an active key; use rotate_operator_key().")
            version = db.execute(
                "SELECT COALESCE(MAX(key_version),0)+1 FROM operator_signing_keys WHERE operator_id=?",
                (operator_id,),
            ).fetchone()[0]
            db.execute(
                """INSERT INTO operator_signing_keys
                   (operator_id,key_version,public_key,fingerprint,status,valid_from,valid_until)
                   VALUES(?,?,?,?, 'ACTIVE', ?, ?)""",
                (operator_id, version, public_key, fingerprint, now, valid_until),
            )
            self._append_audit(db, {
                "event":"OPERATOR_KEY_REGISTERED","operator_id":operator_id,
                "key_version":version,"fingerprint":fingerprint,"occurred_at":now,
            })
        return {"operator_id":operator_id,"key_version":version,"fingerprint":fingerprint}

    def rotate_operator_key(self, *, operator_id: str, public_key: bytes,
                            now: int, valid_until: int | None = None) -> dict:
        self._validate_key(operator_id, public_key, now)
        if valid_until is not None and (
            isinstance(valid_until, bool) or not isinstance(valid_until, int)
            or valid_until <= now
        ):
            raise ValueError("Operator key validity end must be later than rotation.")
        fingerprint = hashlib.sha256(public_key).hexdigest()
        with sqlite3.connect(self.database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            active = db.execute(
                "SELECT key_version FROM operator_signing_keys WHERE operator_id=? AND status='ACTIVE'",
                (operator_id,),
            ).fetchone()
            if active is None:
                raise ValueError("Cannot rotate an operator without an active key.")
            old_version = active[0]
            version = old_version + 1
            db.execute(
                """UPDATE operator_signing_keys SET status='REVOKED',revoked_at=?
                   WHERE operator_id=? AND key_version=? AND status='ACTIVE'""",
                (now, operator_id, old_version),
            )
            db.execute(
                """INSERT INTO operator_signing_keys
                   (operator_id,key_version,public_key,fingerprint,status,valid_from,valid_until)
                   VALUES(?,?,?,?, 'ACTIVE', ?, ?)""",
                (operator_id, version, public_key, fingerprint, now, valid_until),
            )
            self._append_audit(db, {
                "event":"OPERATOR_KEY_ROTATED","operator_id":operator_id,
                "previous_version":old_version,"key_version":version,
                "fingerprint":fingerprint,"occurred_at":now,
            })
        return {"operator_id":operator_id,"key_version":version,"fingerprint":fingerprint}

    def revoke_operator_key(self, *, operator_id: str, key_version: int, now: int) -> bool:
        if not isinstance(operator_id, str) or not operator_id.strip():
            raise ValueError("Operator identity is invalid.")
        if isinstance(key_version, bool) or not isinstance(key_version, int) or key_version < 1:
            raise ValueError("Operator key version is invalid.")
        if isinstance(now, bool) or not isinstance(now, int) or now < 0:
            raise ValueError("Operator key revocation timestamp is invalid.")
        with sqlite3.connect(self.database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT fingerprint FROM operator_signing_keys
                   WHERE operator_id=? AND key_version=? AND status='ACTIVE'""",
                (operator_id,key_version),
            ).fetchone()
            if row is None:
                return False
            db.execute(
                """UPDATE operator_signing_keys SET status='REVOKED',revoked_at=?
                   WHERE operator_id=? AND key_version=? AND status='ACTIVE'""",
                (now,operator_id,key_version),
            )
            self._append_audit(db, {
                "event":"OPERATOR_KEY_REVOKED","operator_id":operator_id,
                "key_version":key_version,"fingerprint":row[0],"occurred_at":now,
            })
        return True

    def publish_lifecycle_checkpoint(self) -> dict:
        """Anchor the verified current audit head in the separately administered store."""
        if self.external_checkpoint_store is None:
            raise RuntimeError("No independent external checkpoint store is configured.")
        with sqlite3.connect(self.database, timeout=10.0) as db:
            local = self._verify_lifecycle_audit_db(db)
        checkpoint = {
            "schema_version": 1,
            "event_count": local["events_verified"],
            "head_hash": local["head_hash"],
        }
        if self.external_checkpoint_store.put_if_newer(checkpoint) is not True:
            raise PermissionError("External lifecycle checkpoint rejected a stale or conflicting head.")
        return checkpoint

    def _verify_external_lifecycle_checkpoint(self, local: dict) -> None:
        if self.external_checkpoint_store is None:
            return
        checkpoint = self.external_checkpoint_store.get_latest()
        if not isinstance(checkpoint, dict):
            raise PermissionError("Independent operator key lifecycle checkpoint is missing.")
        if (checkpoint.get("schema_version") != 1
                or checkpoint.get("event_count") != local["events_verified"]
                or checkpoint.get("head_hash") != local["head_hash"]):
            raise PermissionError("Operator key lifecycle differs from its independent external checkpoint.")

    def resolve_operator_public_key(self, *, operator_id: str, now: int) -> bytes:
        if isinstance(now, bool) or not isinstance(now, int) or now < 0:
            raise PermissionError("Operator key lookup timestamp is invalid.")
        with sqlite3.connect(self.database, timeout=10.0) as db:
            local_audit = self._verify_lifecycle_audit_db(db)
            self._verify_external_lifecycle_checkpoint(local_audit)
            rows = db.execute(
                """SELECT public_key,valid_from,valid_until FROM operator_signing_keys
                   WHERE operator_id=? AND status='ACTIVE'""",
                (operator_id,),
            ).fetchall()
        if len(rows) != 1:
            raise PermissionError("Operator has no unique active signing key.")
        public_key, valid_from, valid_until = rows[0]
        if now < valid_from or (valid_until is not None and now > valid_until):
            raise PermissionError("Operator signing key is outside its validity window.")
        return bytes(public_key)

    def resolve_operator_key_record(self, *, operator_id: str, now: int) -> dict:
        """Resolve active key metadata for signature verification and audit binding."""
        if not isinstance(operator_id, str) or not operator_id.strip():
            raise PermissionError("Operator identity is invalid.")
        if isinstance(now, bool) or not isinstance(now, int) or now < 0:
            raise PermissionError("Operator key lookup timestamp is invalid.")
        with sqlite3.connect(self.database, timeout=10.0) as db:
            local_audit = self._verify_lifecycle_audit_db(db)
            self._verify_external_lifecycle_checkpoint(local_audit)
            rows = db.execute(
                """SELECT key_version,public_key,fingerprint,valid_from,valid_until
                   FROM operator_signing_keys
                   WHERE operator_id=? AND status='ACTIVE'""", (operator_id,),
            ).fetchall()
        if len(rows) != 1:
            raise PermissionError("Operator has no unique active signing key.")
        version, public_key, fingerprint, valid_from, valid_until = rows[0]
        if now < valid_from or (valid_until is not None and now > valid_until):
            raise PermissionError("Operator signing key is outside its validity window.")
        return {"operator_id":operator_id,"key_version":version,
                "public_key":bytes(public_key),"fingerprint":fingerprint}

    @staticmethod
    def _verify_lifecycle_audit_db(db) -> dict:
        rows = db.execute(
            """SELECT event_json,previous_hash,event_hash
               FROM operator_key_lifecycle_audit ORDER BY event_id"""
        ).fetchall()
        previous_hash = "0" * 64
        for event_json, recorded_previous, recorded_hash in rows:
            expected = hashlib.sha256(
                previous_hash.encode("ascii") + event_json.encode("utf-8")
            ).hexdigest()
            if recorded_previous != previous_hash or recorded_hash != expected:
                raise PermissionError(
                    "Operator key lifecycle audit integrity failure; key resolution is disabled."
                )
            previous_hash = recorded_hash
        return {"events_verified":len(rows),"head_hash":previous_hash}

    def verify_lifecycle_audit(self) -> dict:
        with sqlite3.connect(self.database, timeout=10.0) as db:
            return self._verify_lifecycle_audit_db(db)


    def verify_trust_state(self) -> dict:
        """Verify local lifecycle history and its configured independent anchor."""
        with sqlite3.connect(self.database, timeout=10.0) as db:
            local = self._verify_lifecycle_audit_db(db)
            self._verify_external_lifecycle_checkpoint(local)
        return local


class Ed25519DualControlApprovalVerifier:
    """Verify signed, receipt-bound recovery approvals from a distinct operator.

    Public keys must be provisioned from an independently administered trust
    source. The approval signature covers every field except signature.
    """

    _FIELDS = {
        "schema_version", "approval_id", "authorization_id", "receipt_sha256",
        "requester_id", "approver_id", "decision", "issued_at", "expires_at",
        "signature",
    }

    def __init__(self, *, trusted_operator_keys: dict[str, bytes] | None = None,
                 operator_key_registry: SQLiteOperatorKeyLifecycleRegistry | None = None):
        if (trusted_operator_keys is None) == (operator_key_registry is None):
            raise ValueError("Provide exactly one trusted key map or durable operator key registry.")
        self._keys = {}
        self._registry = operator_key_registry
        if trusted_operator_keys is not None:
            if not isinstance(trusted_operator_keys, dict) or not trusted_operator_keys:
                raise ValueError("At least one trusted operator public key is required.")
            for operator_id, raw_key in trusted_operator_keys.items():
                if (not isinstance(operator_id, str) or not operator_id.strip()
                        or not isinstance(raw_key, bytes) or len(raw_key) != 32):
                    raise ValueError("Trusted operator key entries are invalid.")
                self._keys[operator_id] = Ed25519PublicKey.from_public_bytes(raw_key)

    def verify(self, approval: dict, *, authorization_id: str,
               receipt_sha256: str, now: int) -> bool:
        if not isinstance(approval, dict) or set(approval) != self._FIELDS:
            raise PermissionError("Dual-control approval schema is invalid.")
        if approval.get("schema_version") != 1:
            raise PermissionError("Unsupported dual-control approval schema.")
        requester = approval.get("requester_id")
        approver = approval.get("approver_id")
        if (not isinstance(requester, str) or not requester.strip()
                or not isinstance(approver, str) or not approver.strip()
                or requester == approver):
            raise PermissionError("Dual-control requires a distinct requester and approver.")
        if self._registry is not None:
            approver_public_key = self._registry.resolve_operator_public_key(
                operator_id=approver, now=now,
            )
            approver_key = Ed25519PublicKey.from_public_bytes(approver_public_key)
        else:
            if approver not in self._keys:
                raise PermissionError("Recovery approver is not trusted.")
            approver_key = self._keys[approver]
        if (approval.get("authorization_id") != authorization_id
                or approval.get("receipt_sha256") != receipt_sha256):
            raise PermissionError("Dual-control approval evidence binding mismatch.")
        if approval.get("decision") != "APPROVE_RECONCILIATION":
            raise PermissionError("Dual-control approval decision is not permitted.")
        issued_at, expires_at = approval.get("issued_at"), approval.get("expires_at")
        if (isinstance(issued_at, bool) or not isinstance(issued_at, int)
                or isinstance(expires_at, bool) or not isinstance(expires_at, int)
                or issued_at < 0 or expires_at <= issued_at
                or now < issued_at or now > expires_at):
            raise PermissionError("Dual-control approval is expired or has invalid timestamps.")
        try:
            signature = base64.b64decode(approval["signature"], validate=True)
            payload = {key: value for key, value in approval.items() if key != "signature"}
            approver_key.verify(signature, _canonical(payload))
        except (ValueError, TypeError, InvalidSignature) as error:
            raise PermissionError("Dual-control approval signature is invalid.") from error
        return True


class AuthenticatedEd25519DualControlApprovalVerifier(Ed25519DualControlApprovalVerifier):
    """Require an independently signed, one-time IdP assertion for the approver."""

    _ENVELOPE_FIELDS = {"approval", "identity_assertion"}
    _ASSERTION_FIELDS = {
        "issuer_id", "subject", "audience", "issued_at", "expires_at",
        "token_id", "approval_sha256", "signature",
    }

    def __init__(self, *, operator_key_registry: SQLiteOperatorKeyLifecycleRegistry,
                 trusted_identity_issuers: dict[str, bytes], audience: str,
                 replay_database: str | Path, max_assertion_lifetime: int = 300):
        super().__init__(operator_key_registry=operator_key_registry)
        if not isinstance(trusted_identity_issuers, dict) or not trusted_identity_issuers:
            raise ValueError("At least one trusted identity issuer is required.")
        if not isinstance(audience, str) or not audience.strip():
            raise ValueError("Identity assertion audience is required.")
        if (isinstance(max_assertion_lifetime, bool)
                or not isinstance(max_assertion_lifetime, int)
                or max_assertion_lifetime < 1 or max_assertion_lifetime > 3600):
            raise ValueError("Identity assertion lifetime limit is invalid.")
        self._issuer_keys = {}
        for issuer_id, raw_key in trusted_identity_issuers.items():
            if (not isinstance(issuer_id, str) or not issuer_id.strip()
                    or not isinstance(raw_key, bytes) or len(raw_key) != 32):
                raise ValueError("Trusted identity issuer key entry is invalid.")
            self._issuer_keys[issuer_id] = Ed25519PublicKey.from_public_bytes(raw_key)
        self._audience = audience
        self._max_assertion_lifetime = max_assertion_lifetime
        self._replay_database = str(replay_database)
        Path(self._replay_database).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._replay_database, timeout=10.0) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS consumed_identity_assertions (
                    issuer_id TEXT NOT NULL,
                    token_id TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    consumed_at INTEGER NOT NULL,
                    PRIMARY KEY(issuer_id,token_id)
                )
            """)

    def verify(self, approval_envelope: dict, *, authorization_id: str,
               receipt_sha256: str, now: int) -> bool:
        if (not isinstance(approval_envelope, dict)
                or set(approval_envelope) != self._ENVELOPE_FIELDS):
            raise PermissionError("Authenticated approval envelope schema is invalid.")
        approval = approval_envelope["approval"]
        assertion = approval_envelope["identity_assertion"]
        if not isinstance(approval, dict) or not isinstance(assertion, dict):
            raise PermissionError("Approval and identity assertion must be objects.")
        if set(assertion) != self._ASSERTION_FIELDS:
            raise PermissionError("Identity assertion schema is invalid.")
        issuer_id = assertion.get("issuer_id")
        if issuer_id not in self._issuer_keys:
            raise PermissionError("Identity assertion issuer is not trusted.")
        subject = assertion.get("subject")
        token_id = assertion.get("token_id")
        issued_at, expires_at = assertion.get("issued_at"), assertion.get("expires_at")
        if (not isinstance(subject, str) or not subject.strip()
                or not isinstance(token_id, str) or not token_id.strip()
                or len(token_id) > 256
                or assertion.get("audience") != self._audience
                or isinstance(issued_at, bool) or not isinstance(issued_at, int)
                or isinstance(expires_at, bool) or not isinstance(expires_at, int)
                or issued_at < 0 or expires_at <= issued_at
                or expires_at - issued_at > self._max_assertion_lifetime
                or now < issued_at or now > expires_at):
            raise PermissionError("Identity assertion claims or validity are invalid.")
        if not isinstance(approval, dict) or approval.get("approver_id") != subject:
            raise PermissionError("Authenticated identity does not match the approval approver.")
        approval_digest = hashlib.sha256(_canonical(approval)).hexdigest()
        if assertion.get("approval_sha256") != approval_digest:
            raise PermissionError("Identity assertion is not bound to this exact approval.")
        try:
            signature = base64.b64decode(assertion["signature"], validate=True)
            payload = {key: value for key, value in assertion.items() if key != "signature"}
            self._issuer_keys[issuer_id].verify(signature, _canonical(payload))
        except (ValueError, TypeError, InvalidSignature) as error:
            raise PermissionError("Identity assertion signature is invalid.") from error

        # Verify the approval before consuming the one-time identity assertion.
        # The unique database key makes concurrent replay attempts single-winner.
        verified = super().verify(
            approval, authorization_id=authorization_id,
            receipt_sha256=receipt_sha256, now=now,
        )
        try:
            with sqlite3.connect(self._replay_database, timeout=10.0) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    """INSERT INTO consumed_identity_assertions
                       (issuer_id,token_id,subject,consumed_at) VALUES(?,?,?,?)""",
                    (issuer_id, token_id, subject, now),
                )
        except sqlite3.IntegrityError as error:
            raise PermissionError("Identity assertion replay detected.") from error
        return verified


class SQLiteOIDCSubjectBindingRegistry:
    """Immutable mapping from an OIDC issuer/subject pair to a BRAHMA operator ID."""

    def __init__(self, *, database: str | Path):
        self.database = str(database)
        Path(self.database).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.database, timeout=10.0) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS oidc_operator_subject_bindings (
                    issuer TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    operator_id TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('ACTIVE','REVOKED')),
                    created_at INTEGER NOT NULL,
                    revoked_at INTEGER,
                    PRIMARY KEY(issuer,subject),
                    UNIQUE(issuer,operator_id)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS oidc_subject_binding_audit (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_json TEXT NOT NULL,
                    previous_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL UNIQUE
                )
            """)

    @staticmethod
    def _append_audit_event(db, event: dict) -> None:
        previous = db.execute(
            "SELECT event_hash FROM oidc_subject_binding_audit ORDER BY event_id DESC LIMIT 1"
        ).fetchone()
        previous_hash = previous[0] if previous else "0" * 64
        event_json = _canonical(event).decode("utf-8")
        event_hash = hashlib.sha256(
            previous_hash.encode("ascii") + event_json.encode("utf-8")
        ).hexdigest()
        db.execute(
            """INSERT INTO oidc_subject_binding_audit
               (event_json,previous_hash,event_hash) VALUES(?,?,?)""",
            (event_json,previous_hash,event_hash),
        )

    def verify_audit_chain(self) -> bool:
        with sqlite3.connect(self.database, timeout=10.0) as db:
            rows = db.execute(
                """SELECT event_json,previous_hash,event_hash
                   FROM oidc_subject_binding_audit ORDER BY event_id"""
            ).fetchall()
        previous_hash = "0" * 64
        for event_json, recorded_previous, recorded_hash in rows:
            if recorded_previous != previous_hash:
                return False
            expected = hashlib.sha256(
                previous_hash.encode("ascii") + event_json.encode("utf-8")
            ).hexdigest()
            if expected != recorded_hash:
                return False
            previous_hash = recorded_hash
        return True

    def bind_subject(self, *, issuer: str, subject: str, operator_id: str, now: int) -> dict:
        values = (issuer, subject, operator_id)
        if any(not isinstance(value, str) or not value.strip() or len(value) > 512
               for value in values):
            raise ValueError("OIDC subject binding fields are invalid.")
        if isinstance(now, bool) or not isinstance(now, int) or now < 0:
            raise ValueError("OIDC subject binding timestamp is invalid.")
        with sqlite3.connect(self.database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT operator_id,status FROM oidc_operator_subject_bindings WHERE issuer=? AND subject=?",
                (issuer, subject),
            ).fetchone()
            if existing is not None:
                if existing == (operator_id, "ACTIVE"):
                    return {"issuer":issuer,"subject":subject,"operator_id":operator_id,"created":False}
                raise PermissionError("OIDC subject binding is immutable; existing binding cannot be replaced.")
            try:
                db.execute(
                    """INSERT INTO oidc_operator_subject_bindings
                       (issuer,subject,operator_id,status,created_at)
                       VALUES(?,?,?,'ACTIVE',?)""",
                    (issuer,subject,operator_id,now),
                )
                self._append_audit_event(db, {
                    "event":"OIDC_SUBJECT_BOUND","issuer":issuer,"subject":subject,
                    "operator_id":operator_id,"created_at":now,
                })
            except sqlite3.IntegrityError as error:
                raise PermissionError("OIDC operator ID is already bound to another subject.") from error
        return {"issuer":issuer,"subject":subject,"operator_id":operator_id,"created":True}

    def resolve_operator_id(self, *, issuer: str, subject: str) -> str:
        if not self.verify_audit_chain():
            raise PermissionError("OIDC subject binding audit integrity failure; identity resolution is disabled.")
        with sqlite3.connect(self.database, timeout=10.0) as db:
            rows = db.execute(
                """SELECT operator_id FROM oidc_operator_subject_bindings
                   WHERE issuer=? AND subject=? AND status='ACTIVE'""",
                (issuer,subject),
            ).fetchall()
        if len(rows) != 1:
            raise PermissionError("OIDC subject has no unique active BRAHMA operator binding.")
        return rows[0][0]

    def revoke_subject(self, *, issuer: str, subject: str, now: int) -> bool:
        if isinstance(now, bool) or not isinstance(now, int) or now < 0:
            raise ValueError("OIDC subject revocation timestamp is invalid.")
        if not self.verify_audit_chain():
            raise PermissionError("OIDC subject binding audit integrity failure; revocation is disabled.")
        with sqlite3.connect(self.database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute(
                """UPDATE oidc_operator_subject_bindings SET status='REVOKED',revoked_at=?
                   WHERE issuer=? AND subject=? AND status='ACTIVE'""",
                (now,issuer,subject),
            ).rowcount
            if changed:
                self._append_audit_event(db, {
                    "event":"OIDC_SUBJECT_REVOKED","issuer":issuer,"subject":subject,
                    "revoked_at":now,
                })
        return changed == 1


class OIDCOperatorIdentityApprovalVerifier(Ed25519DualControlApprovalVerifier):
    """Verify an OIDC RS256 ID token and a separate operator-signed approval.

    The configuration provider must fetch OIDC discovery/JWKS over validated
    TLS and return the current discovery issuer, jwks_uri and JWKS document.
    This class never follows arbitrary URLs supplied by an untrusted token.
    """

    _ENVELOPE_FIELDS = {"approval", "identity_token"}

    def __init__(self, *, operator_key_registry: SQLiteOperatorKeyLifecycleRegistry,
                 trusted_issuer: str, trusted_jwks_uri: str, audience: str,
                 oidc_configuration_provider, replay_database: str | Path,
                 subject_binding_registry: SQLiteOIDCSubjectBindingRegistry | None = None,
                 max_token_lifetime: int = 600, clock_skew: int = 60):
        super().__init__(operator_key_registry=operator_key_registry)
        if any(not isinstance(value, str) or not value.strip()
               for value in (trusted_issuer, trusted_jwks_uri, audience)):
            raise ValueError("Trusted OIDC issuer, JWKS URI, and audience are required.")
        if not callable(oidc_configuration_provider):
            raise TypeError("OIDC configuration provider must be callable.")
        if (isinstance(max_token_lifetime, bool) or not isinstance(max_token_lifetime, int)
                or max_token_lifetime < 1 or max_token_lifetime > 3600):
            raise ValueError("OIDC token lifetime limit is invalid.")
        if (isinstance(clock_skew, bool) or not isinstance(clock_skew, int)
                or clock_skew < 0 or clock_skew > 300):
            raise ValueError("OIDC clock skew is invalid.")
        self._issuer = trusted_issuer
        self._jwks_uri = trusted_jwks_uri
        self._audience = audience
        self._configuration_provider = oidc_configuration_provider
        if subject_binding_registry is not None and not isinstance(
            subject_binding_registry, SQLiteOIDCSubjectBindingRegistry
        ):
            raise TypeError("OIDC subject binding registry has an invalid type.")
        self._subject_binding_registry = subject_binding_registry
        self._max_token_lifetime = max_token_lifetime
        self._clock_skew = clock_skew
        self._replay_database = str(replay_database)
        Path(self._replay_database).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._replay_database, timeout=10.0) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS consumed_oidc_tokens (
                    issuer TEXT NOT NULL,
                    token_id TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    consumed_at INTEGER NOT NULL,
                    PRIMARY KEY(issuer,token_id)
                )
            """)

    @staticmethod
    def _b64url_decode(value: str) -> bytes:
        if not isinstance(value, str) or not value or len(value) > 16384:
            raise PermissionError("OIDC token encoding is invalid.")
        try:
            return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        except (ValueError, TypeError) as error:
            raise PermissionError("OIDC token encoding is invalid.") from error

    def _verify_rs256(self, token: str) -> dict:
        if not isinstance(token, str) or len(token) > 32768:
            raise PermissionError("OIDC identity token is invalid or oversized.")
        parts = token.split(".")
        if len(parts) != 3:
            raise PermissionError("OIDC identity token must be a compact JWT.")
        try:
            header = json.loads(self._b64url_decode(parts[0]))
            claims = json.loads(self._b64url_decode(parts[1]))
            signature = self._b64url_decode(parts[2])
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise PermissionError("OIDC identity token JSON is invalid.") from error
        if (not isinstance(header, dict) or header.get("alg") != "RS256"
                or not isinstance(header.get("kid"), str) or not header["kid"]
                or not isinstance(claims, dict)):
            raise PermissionError("OIDC token header or algorithm is not permitted.")

        # Fetch current discovery/JWKS on each verification so rotation is observed.
        try:
            configuration = self._configuration_provider(self._issuer)
        except Exception as error:
            raise PermissionError("OIDC issuer configuration is unavailable.") from error
        if (not isinstance(configuration, dict)
                or configuration.get("issuer") != self._issuer
                or configuration.get("jwks_uri") != self._jwks_uri
                or not isinstance(configuration.get("jwks"), dict)):
            raise PermissionError("OIDC discovery metadata does not match trusted issuer configuration.")
        keys = configuration["jwks"].get("keys")
        if not isinstance(keys, list):
            raise PermissionError("OIDC JWKS key set is invalid.")
        matches = [key for key in keys if isinstance(key, dict)
                   and key.get("kid") == header["kid"]]
        if len(matches) != 1:
            raise PermissionError("OIDC signing key ID is missing or ambiguous.")
        jwk = matches[0]
        if (jwk.get("kty") != "RSA" or jwk.get("use", "sig") != "sig"
                or jwk.get("alg", "RS256") != "RS256"
                or not isinstance(jwk.get("n"), str)
                or not isinstance(jwk.get("e"), str)):
            raise PermissionError("OIDC JWKS key is not an allowed RSA signing key.")
        try:
            from cryptography.hazmat.primitives.asymmetric import rsa, padding
            from cryptography.hazmat.primitives import hashes
            modulus = int.from_bytes(self._b64url_decode(jwk["n"]), "big")
            exponent = int.from_bytes(self._b64url_decode(jwk["e"]), "big")
            if modulus.bit_length() < 2048 or exponent < 3 or exponent % 2 == 0:
                raise ValueError("RSA key parameters are too weak or invalid.")
            public_key = rsa.RSAPublicNumbers(exponent, modulus).public_key()
            public_key.verify(
                signature, (parts[0] + "." + parts[1]).encode("ascii"),
                padding.PKCS1v15(), hashes.SHA256(),
            )
        except (ValueError, TypeError, InvalidSignature) as error:
            raise PermissionError("OIDC identity token signature is invalid.") from error
        return claims

    def verify(self, approval_envelope: dict, *, authorization_id: str,
               receipt_sha256: str, now: int) -> bool:
        if (not isinstance(approval_envelope, dict)
                or set(approval_envelope) != self._ENVELOPE_FIELDS):
            raise PermissionError("OIDC approval envelope schema is invalid.")
        approval = approval_envelope["approval"]
        claims = self._verify_rs256(approval_envelope["identity_token"])
        subject, token_id = claims.get("sub"), claims.get("jti")
        issued_at, expires_at = claims.get("iat"), claims.get("exp")
        not_before = claims.get("nbf", issued_at)
        audience_claim = claims.get("aud")
        if claims.get("iss") != self._issuer:
            raise PermissionError("OIDC identity token issuer claim mismatch.")
        audiences = [audience_claim] if isinstance(audience_claim, str) else audience_claim
        if (not isinstance(subject, str) or not subject.strip()
                or not isinstance(token_id, str) or not token_id.strip()
                or len(token_id) > 256
                or not isinstance(audiences, list) or self._audience not in audiences
                or (len(audiences) > 1 and claims.get("azp") != self._audience)
                or isinstance(issued_at, bool) or not isinstance(issued_at, int)
                or isinstance(expires_at, bool) or not isinstance(expires_at, int)
                or isinstance(not_before, bool) or not isinstance(not_before, int)
                or issued_at < 0 or expires_at <= issued_at or not_before > expires_at
                or expires_at - issued_at > self._max_token_lifetime
                or now < issued_at - self._clock_skew
                or now < not_before - self._clock_skew
                or now > expires_at + self._clock_skew):
            raise PermissionError("OIDC identity token claims or validity are invalid.")
        operator_id = (
            self._subject_binding_registry.resolve_operator_id(
                issuer=self._issuer, subject=subject,
            ) if self._subject_binding_registry is not None else subject
        )
        if (not isinstance(approval, dict)
                or approval.get("approver_id") != operator_id
                or claims.get("approval_sha256") != hashlib.sha256(_canonical(approval)).hexdigest()):
            raise PermissionError("OIDC identity token is not bound to this approval operator and digest.")
        if self._subject_binding_registry is not None and self._registry is not None:
            self._registry.resolve_operator_public_key(operator_id=operator_id, now=now)

        # Validate both the operator's Ed25519 approval and the receipt before
        # atomically consuming the OIDC jti; invalid approvals do not burn tokens.
        verified = super().verify(
            approval, authorization_id=authorization_id,
            receipt_sha256=receipt_sha256, now=now,
        )
        try:
            with sqlite3.connect(self._replay_database, timeout=10.0) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    """INSERT INTO consumed_oidc_tokens
                       (issuer,token_id,subject,consumed_at) VALUES(?,?,?,?)""",
                    (self._issuer, token_id, subject, now),
                )
        except sqlite3.IntegrityError as error:
            raise PermissionError("OIDC identity token replay detected.") from error
        return verified


    def verify_policy_administrator_approval(self, envelope: dict, *,
            action: str, payload_sha256: str, now: int,
            consume_token: bool = True) -> dict:
        """Verify OIDC subject, lifecycle key, and signed policy-admin approval."""
        if not self._subject_binding_registry:
            raise PermissionError("Policy administrator OIDC subject binding is required.")
        if not isinstance(envelope, dict) or set(envelope) != {"approval", "identity_token"}:
            raise PermissionError("Policy administrator identity envelope is invalid.")
        approval = envelope["approval"]
        required = {"admin_id","approval_id","action","payload_sha256",
                    "issued_at","expires_at","key_version","signature"}
        if not isinstance(approval, dict) or set(approval) != required:
            raise PermissionError("Policy administrator approval fields are invalid.")
        claims = self._verify_rs256(envelope["identity_token"])
        subject, token_id = claims.get("sub"), claims.get("jti")
        issued, expires = claims.get("iat"), claims.get("exp")
        not_before = claims.get("nbf", issued)
        audience_claim = claims.get("aud")
        audiences = [audience_claim] if isinstance(audience_claim, str) else audience_claim
        if (claims.get("iss") != self._issuer
                or not isinstance(subject, str) or not subject.strip()
                or not isinstance(token_id, str) or not token_id.strip()
                or not isinstance(audiences, list) or self._audience not in audiences
                or (len(audiences) > 1 and claims.get("azp") != self._audience)
                or isinstance(issued, bool) or not isinstance(issued, int)
                or isinstance(expires, bool) or not isinstance(expires, int)
                or isinstance(not_before, bool) or not isinstance(not_before, int)
                or expires <= issued or expires - issued > self._max_token_lifetime
                or now < issued - self._clock_skew
                or now < not_before - self._clock_skew
                or now > expires + self._clock_skew):
            raise PermissionError("Policy administrator OIDC token claims are invalid.")
        operator_id = self._subject_binding_registry.resolve_operator_id(
            issuer=self._issuer, subject=subject)
        if (approval["admin_id"] != operator_id
                or approval["action"] != action
                or approval["payload_sha256"] != payload_sha256
                or claims.get("approval_sha256") != hashlib.sha256(_canonical(approval)).hexdigest()):
            raise PermissionError("OIDC identity is not bound to this exact policy approval.")
        key_record = self._registry.resolve_operator_key_record(
            operator_id=operator_id, now=now)
        if (isinstance(approval["key_version"], bool)
                or not isinstance(approval["key_version"], int)
                or approval["key_version"] != key_record["key_version"]):
            raise PermissionError("Policy administrator key version is stale or revoked.")
        approval_issued, approval_expires = approval["issued_at"], approval["expires_at"]
        if (isinstance(approval_issued, bool) or not isinstance(approval_issued, int)
                or isinstance(approval_expires, bool) or not isinstance(approval_expires, int)
                or approval_issued < 0 or approval_expires <= approval_issued
                or now < approval_issued or now > approval_expires):
            raise PermissionError("Policy administrator approval validity is invalid.")
        try:
            signature = base64.b64decode(approval["signature"], validate=True)
            signed = {key:value for key,value in approval.items() if key != "signature"}
            Ed25519PublicKey.from_public_bytes(key_record["public_key"]).verify(
                signature, _canonical(signed))
        except (ValueError, TypeError, InvalidSignature) as error:
            raise PermissionError("Policy administrator approval signature is invalid.") from error
        if consume_token:
            try:
                with sqlite3.connect(self._replay_database, timeout=10.0) as db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute(
                        """INSERT INTO consumed_oidc_tokens
                           (issuer,token_id,subject,consumed_at) VALUES(?,?,?,?)""",
                        (self._issuer, token_id, subject, now))
            except sqlite3.IntegrityError as error:
                raise PermissionError("Policy administrator OIDC token replay detected.") from error
        return {"admin_id":operator_id,"approval_id":approval["approval_id"],
                "key_version":key_record["key_version"],"issuer":self._issuer,
                "token_id":token_id,"subject":subject}


class SQLiteRecoveryAuthorizationPolicyRegistry:
    """Versioned fail-closed recovery policy with a durable emergency stop."""

    _RISK = {"LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}

    def __init__(self, *, database: str | Path):
        self.database = str(database)
        Path(self.database).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.database, timeout=10.0) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS recovery_authorization_policies (
                    version INTEGER PRIMARY KEY,
                    max_risk TEXT NOT NULL,
                    expires_at INTEGER NOT NULL,
                    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
                    created_at INTEGER NOT NULL,
                    reason TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS recovery_authorization_emergency_stop (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    active INTEGER NOT NULL CHECK(active IN (0,1)),
                    changed_at INTEGER NOT NULL,
                    reason TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS recovery_authorization_policy_audit (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_json TEXT NOT NULL,
                    previous_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL UNIQUE
                )
            """)
            db.execute("""
                INSERT OR IGNORE INTO recovery_authorization_emergency_stop
                (singleton,active,changed_at,reason) VALUES(1,0,0,'initial state')
            """)

    def _require_audit_integrity(self) -> None:
        if not self.verify_audit_chain():
            raise PermissionError("Recovery policy audit integrity failure; privileged operations are disabled.")

    @staticmethod
    def _append_audit_event(db, event: dict) -> None:
        previous = db.execute(
            "SELECT event_hash FROM recovery_authorization_policy_audit ORDER BY event_id DESC LIMIT 1"
        ).fetchone()
        previous_hash = previous[0] if previous else "0" * 64
        event_json = _canonical(event).decode("utf-8")
        event_hash = hashlib.sha256(
            previous_hash.encode("ascii") + event_json.encode("utf-8")
        ).hexdigest()
        db.execute(
            """INSERT INTO recovery_authorization_policy_audit
               (event_json,previous_hash,event_hash) VALUES(?,?,?)""",
            (event_json,previous_hash,event_hash),
        )

    def verify_audit_chain(self) -> bool:
        with sqlite3.connect(self.database, timeout=10.0) as db:
            rows = db.execute(
                """SELECT event_json,previous_hash,event_hash
                   FROM recovery_authorization_policy_audit ORDER BY event_id"""
            ).fetchall()
        previous_hash = "0" * 64
        for event_json, recorded_previous, recorded_hash in rows:
            if recorded_previous != previous_hash:
                return False
            expected = hashlib.sha256(
                previous_hash.encode("ascii") + event_json.encode("utf-8")
            ).hexdigest()
            if expected != recorded_hash:
                return False
            previous_hash = recorded_hash
        return True

    def activate_policy(self, *, max_risk: str, expires_at: int,
                        now: int, reason: str) -> dict:
        self._require_audit_integrity()
        if max_risk not in self._RISK:
            raise ValueError("Recovery policy max_risk is invalid.")
        if (isinstance(expires_at, bool) or not isinstance(expires_at, int)
                or isinstance(now, bool) or not isinstance(now, int)
                or expires_at <= now or now < 0):
            raise ValueError("Recovery policy validity interval is invalid.")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 1024:
            raise ValueError("Recovery policy activation reason is required.")
        with sqlite3.connect(self.database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute(
                "SELECT COALESCE(MAX(version),0)+1 FROM recovery_authorization_policies"
            ).fetchone()[0]
            db.execute(
                """INSERT INTO recovery_authorization_policies
                   (version,max_risk,expires_at,enabled,created_at,reason)
                   VALUES(?,?,?,1,?,?)""",
                (version,max_risk,expires_at,now,reason),
            )
            self._append_audit_event(db, {
                "event":"POLICY_ACTIVATED","version":version,
                "max_risk":max_risk,"expires_at":expires_at,"created_at":now,
                "reason":reason,
            })
        return {"version":version,"max_risk":max_risk,"expires_at":expires_at}

    def disable_policy(self, *, version: int, now: int, reason: str) -> bool:
        self._require_audit_integrity()
        if (isinstance(version, bool) or not isinstance(version, int) or version < 1
                or isinstance(now, bool) or not isinstance(now, int) or now < 0
                or not isinstance(reason, str) or not reason.strip()):
            raise ValueError("Recovery policy disable request is invalid.")
        with sqlite3.connect(self.database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute(
                """UPDATE recovery_authorization_policies SET enabled=0
                   WHERE version=? AND enabled=1""", (version,),
            ).rowcount
            if changed:
                self._append_audit_event(db, {
                    "event":"POLICY_DISABLED","version":version,
                    "changed_at":now,"reason":reason,
                })
        return changed == 1

    def activate_emergency_stop(self, *, now: int, reason: str) -> None:
        self._require_audit_integrity()
        if (isinstance(now, bool) or not isinstance(now, int) or now < 0
                or not isinstance(reason, str) or not reason.strip() or len(reason) > 1024):
            raise ValueError("Emergency stop activation requires a valid time and reason.")
        with sqlite3.connect(self.database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute(
                """UPDATE recovery_authorization_emergency_stop
                   SET active=1,changed_at=?,reason=? WHERE singleton=1 AND active=0""",
                (now,reason),
            ).rowcount
            if changed:
                self._append_audit_event(db, {
                    "event":"EMERGENCY_STOP_ACTIVATED",
                    "changed_at":now,"reason":reason,
                })

    def evaluate(self, *, version: int, risk_level: str, now: int) -> dict:
        self._require_audit_integrity()
        if (isinstance(version, bool) or not isinstance(version, int) or version < 1
                or isinstance(now, bool) or not isinstance(now, int) or now < 0
                or risk_level not in self._RISK):
            raise PermissionError("Recovery authorization policy context is invalid.")
        with sqlite3.connect(self.database, timeout=10.0) as db:
            stop = db.execute(
                "SELECT active,reason FROM recovery_authorization_emergency_stop WHERE singleton=1"
            ).fetchone()
            policy = db.execute(
                """SELECT max_risk,expires_at,enabled FROM recovery_authorization_policies
                   WHERE version=?""", (version,),
            ).fetchone()
            latest_version = db.execute(
                "SELECT COALESCE(MAX(version),0) FROM recovery_authorization_policies"
            ).fetchone()[0]
        if stop is None or stop[0]:
            raise PermissionError("Recovery authorization emergency stop is active.")
        if policy is None or not policy[2]:
            raise PermissionError("Recovery authorization policy is missing or disabled.")
        if version != latest_version:
            raise PermissionError("Recovery authorization policy version is superseded.")
        if now > policy[1]:
            raise PermissionError("Recovery authorization policy has expired.")
        if self._RISK[risk_level] > self._RISK[policy[0]]:
            raise PermissionError("Recovery risk level exceeds the active policy ceiling.")
        return {"allowed":True,"policy_version":version,"risk_level":risk_level,
                "max_risk":policy[0],"expires_at":policy[1]}


class UnifiedAuditTrustVerifier:
    """Fail-closed verification across named security audit registries.

    Each source must expose verify_trust_state(), verify_lifecycle_audit(),
    or verify_audit_chain(). A source may return True or a non-empty evidence
    dictionary; False, None, malformed results, or exceptions reject access.
    """
    def __init__(self, *, audit_sources: dict[str, object]):
        if not isinstance(audit_sources, dict) or not audit_sources:
            raise ValueError("At least one named audit source is required.")
        self._sources = {}
        for name, source in audit_sources.items():
            if not isinstance(name, str) or not name.strip() or source is None:
                raise ValueError("Audit source name and object are required.")
            method = next((getattr(source, method_name, None) for method_name in (
                "verify_trust_state", "verify_lifecycle_audit", "verify_audit_chain"
            ) if callable(getattr(source, method_name, None))), None)
            if method is None:
                raise TypeError(f"Audit source {name!r} has no supported verification method.")
            self._sources[name] = (source, method)

    def verify(self) -> dict:
        evidence = {}
        for name, (_, verifier) in self._sources.items():
            try:
                result = verifier()
            except Exception as error:
                raise PermissionError(
                    f"Unified audit trust verification failed for {name}."
                ) from error
            if result is False or result is None:
                raise PermissionError(
                    f"Unified audit trust verification failed for {name}."
                )
            if isinstance(result, dict):
                if not result:
                    raise PermissionError(
                        f"Unified audit trust evidence is empty for {name}."
                    )
                evidence[name] = result
            elif result is True:
                evidence[name] = {"verified": True}
            else:
                raise PermissionError(
                    f"Unified audit trust evidence is malformed for {name}."
                )
        return {"verified_sources": sorted(evidence), "evidence": evidence}


class CrossDatabaseTrustSnapshot:
    """Short-lived Ed25519-signed snapshot of all configured audit sources.

    Verification re-reads every source and requires exact evidence equality,
    detecting mutation between snapshot issuance and privileged execution.
    Snapshot IDs are consumed once in a durable SQLite replay database.
    """
    def __init__(self, *, audit_verifier: UnifiedAuditTrustVerifier,
                 signing_key: Ed25519PrivateKey, trusted_public_key: bytes,
                 replay_database: str | Path, key_id: str, key_version: int = 1):
        if not isinstance(audit_verifier, UnifiedAuditTrustVerifier):
            raise TypeError("Unified audit verifier is required.")
        if not isinstance(signing_key, Ed25519PrivateKey):
            raise TypeError("Trust snapshot signing key must be Ed25519.")
        if not isinstance(trusted_public_key, bytes) or len(trusted_public_key) != 32:
            raise ValueError("Trust snapshot trusted public key must be 32 bytes.")
        derived = signing_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
        )
        if derived != trusted_public_key:
            raise ValueError("Trust snapshot signer does not match trusted public key.")
        if not isinstance(key_id, str) or not key_id.strip() or len(key_id) > 128:
            raise ValueError("Trust snapshot key ID is invalid.")
        if isinstance(key_version, bool) or not isinstance(key_version, int) or key_version < 1:
            raise ValueError("Trust snapshot key version is invalid.")
        self.audit_verifier = audit_verifier
        self.signing_key = signing_key
        self.trusted_public_key = Ed25519PublicKey.from_public_bytes(trusted_public_key)
        self.key_id = key_id
        self.key_version = key_version
        self.replay_database = str(replay_database)
        Path(self.replay_database).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.replay_database, timeout=10.0) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS consumed_trust_snapshots (
                snapshot_id TEXT PRIMARY KEY, consumed_at INTEGER NOT NULL
            )""")

    def issue(self, *, now: int, ttl_seconds: int = 30, context: dict | None = None) -> dict:
        if (isinstance(now, bool) or not isinstance(now, int) or now < 0
                or isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int)
                or ttl_seconds < 1 or ttl_seconds > 300):
            raise ValueError("Trust snapshot time-to-live is invalid.")
        if context is None:
            context = {}
        if not isinstance(context, dict):
            raise ValueError("Trust snapshot context must be an object.")
        payload = {
            "schema_version": 1, "snapshot_id": secrets.token_hex(32),
            "issued_at": now, "expires_at": now + ttl_seconds,
            "key_id": self.key_id, "key_version": self.key_version,
            "context": context,
            "audit_evidence": self.audit_verifier.verify(),
        }
        return {**payload, "signature": base64.b64encode(
            self.signing_key.sign(_canonical(payload))
        ).decode("ascii")}

    def verify_and_consume(self, *, snapshot: dict, now: int, expected_context: dict | None = None) -> dict:
        if not isinstance(snapshot, dict) or isinstance(now, bool) or not isinstance(now, int) or now < 0:
            raise PermissionError("Cross-database trust snapshot is invalid.")
        signature_text = snapshot.get("signature")
        payload = {key: value for key, value in snapshot.items() if key != "signature"}
        if (payload.get("schema_version") != 1 or payload.get("key_id") != self.key_id
                or payload.get("key_version") != self.key_version
                or not isinstance(payload.get("snapshot_id"), str)
                or len(payload["snapshot_id"]) != 64
                or isinstance(payload.get("issued_at"), bool)
                or not isinstance(payload.get("issued_at"), int)
                or isinstance(payload.get("expires_at"), bool)
                or not isinstance(payload.get("expires_at"), int)
                or payload["issued_at"] > now or payload["expires_at"] <= now
                or payload["expires_at"] <= payload["issued_at"]
                or payload["expires_at"] - payload["issued_at"] > 300):
            raise PermissionError("Cross-database trust snapshot is expired or malformed.")
        try:
            self.trusted_public_key.verify(
                base64.b64decode(signature_text, validate=True), _canonical(payload)
            )
        except (ValueError, TypeError, InvalidSignature) as error:
            raise PermissionError("Cross-database trust snapshot signature failed.") from error
        if expected_context is None:
            expected_context = {}
        if not isinstance(expected_context, dict) or payload.get("context") != expected_context:
            raise PermissionError("Cross-database trust snapshot request context mismatch.")
        current = self.audit_verifier.verify()
        if payload.get("audit_evidence") != current:
            raise PermissionError("Cross-database trust snapshot is stale; audit state changed.")
        try:
            with sqlite3.connect(self.replay_database, timeout=10.0) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    "INSERT INTO consumed_trust_snapshots(snapshot_id,consumed_at) VALUES(?,?)",
                    (payload["snapshot_id"], now),
                )
        except sqlite3.IntegrityError as error:
            raise PermissionError("Cross-database trust snapshot replay detected.") from error
        return {"verified": True, "snapshot_id": payload["snapshot_id"],
                "expires_at": payload["expires_at"], "verified_sources": current["verified_sources"]}


class ZeroTrustRecoveryApprovalGateway:
    """Policy-enforcing entry point for identity-bound recovery reconciliation.

    authenticated_requester_id must come from the already authenticated API
    principal, never from a caller-controlled request body.
    """

    def __init__(self, *, recovery_service, receipt_verifier,
                 approval_verifier: OIDCOperatorIdentityApprovalVerifier,
                 policy_registry: SQLiteRecoveryAuthorizationPolicyRegistry | None = None,
                 risk_classifier=None,
                 audit_trust_verifier: UnifiedAuditTrustVerifier | None = None,
                 trust_snapshot_authority: CrossDatabaseTrustSnapshot | None = None):
        if not callable(receipt_verifier):
            raise TypeError("Independent receipt verifier is required.")
        if not isinstance(approval_verifier, OIDCOperatorIdentityApprovalVerifier):
            raise TypeError("OIDC operator identity verifier is required.")
        self._service = recovery_service
        self._receipt_verifier = receipt_verifier
        if policy_registry is not None and not isinstance(
            policy_registry, SQLiteRecoveryAuthorizationPolicyRegistry
        ):
            raise TypeError("Recovery authorization policy registry has an invalid type.")
        if risk_classifier is not None and not callable(risk_classifier):
            raise TypeError("Risk classifier must be callable.")
        self._approval_verifier = approval_verifier
        if audit_trust_verifier is not None and not isinstance(
            audit_trust_verifier, UnifiedAuditTrustVerifier
        ):
            raise TypeError("Unified audit trust verifier has an invalid type.")
        self._policy_registry = policy_registry
        self._risk_classifier = risk_classifier
        if trust_snapshot_authority is not None and not isinstance(
            trust_snapshot_authority, CrossDatabaseTrustSnapshot
        ):
            raise TypeError("Cross-database trust snapshot authority has an invalid type.")
        self._audit_trust_verifier = audit_trust_verifier
        self._trust_snapshot_authority = trust_snapshot_authority

    def reconcile(self, *, authenticated_requester_id: str,
                  authorization_id: str, receipt: dict,
                  approval_envelope: dict, now: int,
                  policy_version: int | None = None,
                  trust_snapshot: dict | None = None) -> dict:
        if (not isinstance(authenticated_requester_id, str)
                or not authenticated_requester_id.strip()):
            raise PermissionError("Authenticated requester identity is required.")
        if self._trust_snapshot_authority is not None:
            if trust_snapshot is None:
                raise PermissionError("Signed cross-database trust snapshot is required.")
            context = {
                "operation": "RECOVERY_RECONCILIATION",
                "authorization_id": authorization_id,
                "requester_id": authenticated_requester_id,
                "receipt_sha256": hashlib.sha256(_canonical(receipt)).hexdigest(),
                "approval_sha256": hashlib.sha256(_canonical(approval_envelope)).hexdigest(),
                "policy_version": policy_version,
            }
            self._trust_snapshot_authority.verify_and_consume(
                snapshot=trust_snapshot, now=now, expected_context=context
            )
        elif self._audit_trust_verifier is not None:
            self._audit_trust_verifier.verify()
        if not isinstance(approval_envelope, dict):
            raise PermissionError("Identity-bound approval envelope is required.")
        approval = approval_envelope.get("approval")
        if not isinstance(approval, dict):
            raise PermissionError("Signed operator approval is missing.")
        if approval.get("requester_id") != authenticated_requester_id:
            raise PermissionError("Approval requester does not match authenticated API principal.")
        if approval.get("approver_id") == authenticated_requester_id:
            raise PermissionError("Zero-trust policy forbids self-approval.")
        if approval.get("decision") != "APPROVE_RECONCILIATION":
            raise PermissionError("Approval decision is not allowed by recovery policy.")
        if self._policy_registry is None or self._risk_classifier is None:
            raise PermissionError("Recovery authorization policy and trusted risk classifier are required.")
        if policy_version is None:
            raise PermissionError("Active recovery policy version is required.")
        risk_level = self._risk_classifier(
            authorization_id=authorization_id, receipt=receipt, approval=approval,
        )
        self._policy_registry.evaluate(version=policy_version,risk_level=risk_level,now=now)
        return self._service.reconcile_recovery_execution_with_dual_control(
            authorization_id=authorization_id, receipt=receipt,
            operator_approval=approval_envelope,
            receipt_verifier=self._receipt_verifier,
            approval_verifier=self._approval_verifier, now=now,
        )


class DualControlPolicyAdministrationGateway:
    """Require two distinct trusted Ed25519 administrators for policy mutations.

    Approval signatures bind the exact action payload. Approval IDs are
    consumed durably before the mutation; a failed mutation therefore requires
    fresh approvals rather than permitting replay.
    """
    _FIELDS = {"admin_id", "approval_id", "action", "payload_sha256",
               "issued_at", "expires_at", "signature"}
    _LIFECYCLE_FIELDS = _FIELDS | {"key_version"}

    def __init__(self, *, policy_registry: SQLiteRecoveryAuthorizationPolicyRegistry,
                 replay_database: str | Path, trusted_admin_public_keys: dict[str, bytes] | None = None,
                 operator_key_registry: SQLiteOperatorKeyLifecycleRegistry | None = None,
                 oidc_identity_verifier: OIDCOperatorIdentityApprovalVerifier | None = None,
                 max_approval_lifetime: int = 300):
        if not isinstance(policy_registry, SQLiteRecoveryAuthorizationPolicyRegistry):
            raise TypeError("A trusted recovery policy registry is required.")
        if trusted_admin_public_keys is not None and operator_key_registry is not None:
            raise ValueError("Choose static administrator keys or the lifecycle registry, not both.")
        if oidc_identity_verifier is not None and (
            not isinstance(oidc_identity_verifier, OIDCOperatorIdentityApprovalVerifier)
            or operator_key_registry is None
            or oidc_identity_verifier._registry is not operator_key_registry
            or oidc_identity_verifier._subject_binding_registry is None
        ):
            raise TypeError("OIDC administrator verification requires the same lifecycle registry and an active subject-binding registry.")
        if operator_key_registry is not None and not isinstance(
            operator_key_registry, SQLiteOperatorKeyLifecycleRegistry
        ):
            raise TypeError("Administrator key lifecycle registry has an invalid type.")
        if operator_key_registry is None and (
            not isinstance(trusted_admin_public_keys, dict) or len(trusted_admin_public_keys) < 2
        ):
            raise ValueError("At least two trusted policy administrators are required.")
        self._registry = policy_registry
        self._operator_key_registry = operator_key_registry
        self._oidc_identity_verifier = oidc_identity_verifier
        self._keys = {}
        for admin_id, raw_key in (trusted_admin_public_keys or {}).items():
            if (not isinstance(admin_id, str) or not admin_id.strip()
                    or not isinstance(raw_key, bytes) or len(raw_key) != 32):
                raise ValueError("Trusted administrator key entry is invalid.")
            self._keys[admin_id] = Ed25519PublicKey.from_public_bytes(raw_key)
        if (isinstance(max_approval_lifetime, bool)
                or not isinstance(max_approval_lifetime, int)
                or not 1 <= max_approval_lifetime <= 3600):
            raise ValueError("Policy approval lifetime is invalid.")
        self._lifetime = max_approval_lifetime
        # Approval consumption and policy mutation share one SQLite database
        # and transaction. replay_database remains accepted for API compatibility.
        self._database = self._registry.database
        with sqlite3.connect(self._database, timeout=10.0) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS consumed_policy_admin_approvals (
                approval_id TEXT PRIMARY KEY, admin_id TEXT NOT NULL,
                consumed_at INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS consumed_oidc_tokens (
                issuer TEXT NOT NULL, token_id TEXT NOT NULL, subject TEXT NOT NULL,
                consumed_at INTEGER NOT NULL, PRIMARY KEY(issuer,token_id))""")
        if self._oidc_identity_verifier is not None:
            # Consolidate historical OIDC replay records into the same durable
            # database used for policy mutation, then use it for all verifier paths.
            old_replay_database = self._oidc_identity_verifier._replay_database
            if old_replay_database != self._database:
                with sqlite3.connect(old_replay_database, timeout=10.0) as source:
                    historical = source.execute(
                        "SELECT issuer,token_id,subject,consumed_at FROM consumed_oidc_tokens"
                    ).fetchall()
                with sqlite3.connect(self._database, timeout=10.0) as target:
                    target.executemany(
                        """INSERT OR IGNORE INTO consumed_oidc_tokens
                           (issuer,token_id,subject,consumed_at) VALUES(?,?,?,?)""",
                        historical,
                    )
                self._oidc_identity_verifier._replay_database = self._database

    def _authorize(self, *, action: str, payload: dict, approvals: list, now: int) -> None:
        if (isinstance(now, bool) or not isinstance(now, int) or now < 0
                or not isinstance(approvals, list) or len(approvals) != 2):
            raise PermissionError("Exactly two valid policy administrator approvals are required.")
        digest = hashlib.sha256(_canonical(payload)).hexdigest()
        seen_admins, seen_ids, verified = set(), set(), []
        for envelope in approvals:
            approval = envelope.get("approval") if self._oidc_identity_verifier else envelope
            expected_fields = (self._LIFECYCLE_FIELDS if self._operator_key_registry
                                is not None else self._FIELDS)
            if (not isinstance(approval, dict) or set(approval) != expected_fields
                    or (self._oidc_identity_verifier and (
                        not isinstance(envelope, dict)
                        or set(envelope) != {"approval", "identity_token"}))):
                raise PermissionError("Policy administrator approval schema is invalid.")
            admin_id, approval_id = approval["admin_id"], approval["approval_id"]
            issued, expires = approval["issued_at"], approval["expires_at"]
            if (not isinstance(admin_id, str) or not admin_id.strip()
                    or (self._operator_key_registry is None and admin_id not in self._keys)
                    or not approval_id.strip() or admin_id in seen_admins
                    or approval_id in seen_ids or approval["action"] != action
                    or approval["payload_sha256"] != digest
                    or isinstance(issued, bool) or not isinstance(issued, int)
                    or isinstance(expires, bool) or not isinstance(expires, int)
                    or issued > now or expires < now or expires <= issued
                    or expires - issued > self._lifetime):
                raise PermissionError("Policy administrator approval is invalid or expired.")
            if self._oidc_identity_verifier is not None:
                identity = self._oidc_identity_verifier.verify_policy_administrator_approval(
                    envelope, action=action, payload_sha256=digest, now=now,
                    consume_token=False)
                if identity["admin_id"] != admin_id or identity["approval_id"] != approval_id:
                    raise PermissionError("OIDC administrator identity binding mismatch.")
            else:
                signed = {key:value for key,value in approval.items() if key != "signature"}
                try:
                    signature = base64.b64decode(approval["signature"], validate=True)
                    if self._operator_key_registry is not None:
                        key_record = self._operator_key_registry.resolve_operator_key_record(
                            operator_id=admin_id, now=now)
                        key_version = approval.get("key_version")
                        if (isinstance(key_version, bool) or not isinstance(key_version, int)
                                or key_version != key_record["key_version"]):
                            raise PermissionError("Administrator key version is stale or revoked.")
                        public_key = Ed25519PublicKey.from_public_bytes(key_record["public_key"])
                    else:
                        public_key = self._keys[admin_id]
                    public_key.verify(signature, _canonical(signed))
                except (ValueError, InvalidSignature, TypeError) as error:
                    raise PermissionError("Policy administrator signature is invalid.") from error
            seen_admins.add(admin_id)
            seen_ids.add(approval_id)
            token_record = (
                (identity["issuer"],identity["token_id"],identity["subject"])
                if self._oidc_identity_verifier is not None else None
            )
            verified.append((approval_id, admin_id, token_record))
        return verified

    def _consume_and_mutate(self, *, action: str, payload: dict,
                            approvals: list, now: int):
        verified = self._authorize(
            action=action, payload=payload, approvals=approvals, now=now)
        # Both replay consumption and the privileged mutation are committed
        # together. A crash rolls back both; SQLite serializes competing writers.
        with sqlite3.connect(self._database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            self._registry._require_audit_integrity()
            for approval_id, admin_id, token_record in verified:
                if db.execute(
                    "SELECT 1 FROM consumed_policy_admin_approvals WHERE approval_id=?",
                    (approval_id,),
                ).fetchone():
                    raise PermissionError("Policy administrator approval replay detected.")
                if token_record is not None and db.execute(
                    "SELECT 1 FROM consumed_oidc_tokens WHERE issuer=? AND token_id=?",
                    (token_record[0],token_record[1]),
                ).fetchone():
                    raise PermissionError("OIDC identity token replay detected.")
            db.executemany(
                "INSERT INTO consumed_policy_admin_approvals VALUES(?,?,?)",
                [(approval_id, admin_id, now) for approval_id, admin_id, _ in verified],
            )
            oidc_records = [
                (issuer,token_id,subject,now)
                for _,_,token in verified if token is not None
                for issuer,token_id,subject in [token]
            ]
            if oidc_records:
                db.executemany(
                    """INSERT INTO consumed_oidc_tokens
                       (issuer,token_id,subject,consumed_at) VALUES(?,?,?,?)""",
                    oidc_records,
                )
            if action == "ACTIVATE_POLICY":
                max_risk, expires_at, reason = (
                    payload["max_risk"], payload["expires_at"], payload["reason"])
                if max_risk not in self._registry._RISK:
                    raise ValueError("Recovery policy max_risk is invalid.")
                if (isinstance(expires_at, bool) or not isinstance(expires_at, int)
                        or expires_at <= now or now < 0
                        or not isinstance(reason, str) or not reason.strip()
                        or len(reason) > 1024):
                    raise ValueError("Recovery policy activation context is invalid.")
                version = db.execute(
                    "SELECT COALESCE(MAX(version),0)+1 FROM recovery_authorization_policies"
                ).fetchone()[0]
                db.execute(
                    """INSERT INTO recovery_authorization_policies
                       (version,max_risk,expires_at,enabled,created_at,reason)
                       VALUES(?,?,?,1,?,?)""",
                    (version,max_risk,expires_at,now,reason),
                )
                self._registry._append_audit_event(db, {
                    "event":"POLICY_ACTIVATED","version":version,"max_risk":max_risk,
                    "expires_at":expires_at,"created_at":now,"reason":reason,
                    "admin_approval_ids":[item[0] for item in verified],
                })
                return {"version":version,"max_risk":max_risk,"expires_at":expires_at}
            if action == "DISABLE_POLICY":
                version, reason = payload["version"], payload["reason"]
                if (isinstance(version, bool) or not isinstance(version, int)
                        or version < 1 or now < 0 or not isinstance(reason, str)
                        or not reason.strip()):
                    raise ValueError("Recovery policy disable request is invalid.")
                changed = db.execute(
                    """UPDATE recovery_authorization_policies SET enabled=0
                       WHERE version=? AND enabled=1""", (version,),
                ).rowcount
                if changed:
                    self._registry._append_audit_event(db, {
                        "event":"POLICY_DISABLED","version":version,
                        "changed_at":now,"reason":reason,
                        "admin_approval_ids":[item[0] for item in verified],
                    })
                return changed == 1
            if action == "ACTIVATE_EMERGENCY_STOP":
                reason = payload["reason"]
                if (now < 0 or not isinstance(reason, str) or not reason.strip()
                        or len(reason) > 1024):
                    raise ValueError("Emergency stop activation context is invalid.")
                changed = db.execute(
                    """UPDATE recovery_authorization_emergency_stop
                       SET active=1,changed_at=?,reason=? WHERE singleton=1 AND active=0""",
                    (now,reason),
                ).rowcount
                if changed:
                    self._registry._append_audit_event(db, {
                        "event":"EMERGENCY_STOP_ACTIVATED","changed_at":now,
                        "reason":reason,
                        "admin_approval_ids":[item[0] for item in verified],
                    })
                return None
            raise PermissionError("Unsupported policy administration action.")

    def activate_policy(self, *, max_risk: str, expires_at: int, now: int,
                        reason: str, approvals: list) -> dict:
        payload = {"max_risk":max_risk,"expires_at":expires_at,"now":now,"reason":reason}
        return self._consume_and_mutate(
            action="ACTIVATE_POLICY",payload=payload,approvals=approvals,now=now)

    def disable_policy(self, *, version: int, now: int, reason: str,
                       approvals: list) -> bool:
        payload = {"version":version,"now":now,"reason":reason}
        return self._consume_and_mutate(
            action="DISABLE_POLICY",payload=payload,approvals=approvals,now=now)

    def activate_emergency_stop(self, *, now: int, reason: str,
                                approvals: list) -> None:
        payload = {"now":now,"reason":reason}
        self._consume_and_mutate(
            action="ACTIVATE_EMERGENCY_STOP",payload=payload,approvals=approvals,now=now)


class SingleUsePrivilegedExecutionAuthorization:
    """Signed, exact-request-bound, one-use execution grant and completion receipt.

    Keep the signing key and this authority inside the trusted recovery process.
    Grant consumption is durable before executor invocation; crashes require
    reconciliation and must not trigger automatic retries.
    """
    def __init__(self, *, signing_key: Ed25519PrivateKey, trusted_public_key: bytes,
                 database: str | Path, key_id: str, key_version: int = 1):
        if not isinstance(signing_key, Ed25519PrivateKey):
            raise TypeError("Execution authorization signer must be Ed25519.")
        if not isinstance(trusted_public_key, bytes) or len(trusted_public_key) != 32:
            raise ValueError("Execution authorization trust root must be 32 bytes.")
        raw = signing_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
        )
        if raw != trusted_public_key:
            raise ValueError("Execution authorization signer does not match trust root.")
        if not isinstance(key_id, str) or not key_id.strip() or len(key_id) > 128:
            raise ValueError("Execution authorization key ID is invalid.")
        if isinstance(key_version, bool) or not isinstance(key_version, int) or key_version < 1:
            raise ValueError("Execution authorization key version is invalid.")
        self._signer = signing_key
        self._verifier = Ed25519PublicKey.from_public_bytes(trusted_public_key)
        self._database, self._key_id, self._key_version = str(database), key_id, key_version
        Path(self._database).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._database, timeout=10.0) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS consumed_execution_grants (
                grant_id TEXT PRIMARY KEY, consumed_at INTEGER NOT NULL,
                requester_id TEXT NOT NULL, payload_sha256 TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS execution_grant_receipts (
                grant_id TEXT PRIMARY KEY, receipt_json TEXT NOT NULL,
                receipt_signature TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS execution_grant_journal (
                grant_id TEXT PRIMARY KEY, state TEXT NOT NULL,
                started_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
                requester_id TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
                outcome TEXT, quarantine_reason TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS recovery_execution_outbox (
                grant_id TEXT PRIMARY KEY, correlation_id TEXT NOT NULL,
                state TEXT NOT NULL, intent_json TEXT NOT NULL,
                outcome TEXT, result_sha256 TEXT,
                created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS recovery_execution_reconciliations (
                grant_id TEXT PRIMARY KEY, outcome TEXT NOT NULL,
                receipt_sha256 TEXT NOT NULL, approval_sha256 TEXT NOT NULL,
                observed_at INTEGER NOT NULL, reconciled_at INTEGER NOT NULL,
                previous_hash TEXT NOT NULL, event_hash TEXT NOT NULL)""")

    def issue(self, *, operation: str, payload: dict, requester_id: str,
              approver_ids: list[str], policy_version: int, trust_snapshot_id: str,
              now: int, ttl_seconds: int = 30) -> dict:
        if not isinstance(operation, str) or not operation.strip() or len(operation) > 128:
            raise ValueError("Privileged operation name is invalid.")
        if not isinstance(requester_id, str) or not requester_id.strip():
            raise ValueError("Authenticated requester identity is required.")
        if (not isinstance(approver_ids, list) or len(approver_ids) != 2
                or any(not isinstance(x, str) or not x.strip() for x in approver_ids)
                or len(set(approver_ids)) != 2 or requester_id in approver_ids):
            raise PermissionError("Two distinct non-requester approvers are required.")
        if isinstance(policy_version, bool) or not isinstance(policy_version, int) or policy_version < 1:
            raise ValueError("Execution policy version is invalid.")
        if not isinstance(trust_snapshot_id, str) or len(trust_snapshot_id) != 64:
            raise ValueError("Verified trust snapshot ID is required.")
        if (isinstance(now, bool) or not isinstance(now, int) or now < 0
                or isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int)
                or not 1 <= ttl_seconds <= 120):
            raise ValueError("Execution grant validity window is invalid.")
        body = {
            "schema_version": 1, "grant_id": secrets.token_hex(32),
            "operation": operation,
            "payload_sha256": hashlib.sha256(_canonical(payload)).hexdigest(),
            "requester_id": requester_id, "approver_ids": sorted(approver_ids),
            "policy_version": policy_version, "trust_snapshot_id": trust_snapshot_id,
            "issued_at": now, "expires_at": now + ttl_seconds,
            "key_id": self._key_id, "key_version": self._key_version,
        }
        return {**body, "signature": base64.b64encode(
            self._signer.sign(_canonical(body))
        ).decode("ascii")}

    def execute(self, *, grant: dict, operation: str, payload: dict,
                authenticated_requester_id: str, now: int, executor) -> dict:
        if not callable(executor):
            raise TypeError("Privileged executor must be callable.")
        if not isinstance(grant, dict):
            raise PermissionError("Signed privileged execution grant is required.")
        signature = grant.get("signature")
        body = {key: value for key, value in grant.items() if key != "signature"}
        digest = hashlib.sha256(_canonical(payload)).hexdigest()
        if (body.get("schema_version") != 1 or body.get("key_id") != self._key_id
                or body.get("key_version") != self._key_version
                or not isinstance(body.get("grant_id"), str) or len(body["grant_id"]) != 64
                or body.get("operation") != operation or body.get("payload_sha256") != digest
                or body.get("requester_id") != authenticated_requester_id
                or not isinstance(authenticated_requester_id, str)
                or isinstance(now, bool) or not isinstance(now, int) or now < 0
                or isinstance(body.get("issued_at"), bool) or not isinstance(body.get("issued_at"), int)
                or isinstance(body.get("expires_at"), bool) or not isinstance(body.get("expires_at"), int)
                or body["issued_at"] > now or body["expires_at"] <= now
                or body["expires_at"] - body["issued_at"] > 120
                or not isinstance(body.get("approver_ids"), list)
                or len(body["approver_ids"]) != 2 or len(set(body["approver_ids"])) != 2
                or authenticated_requester_id in body["approver_ids"]
                or isinstance(body.get("policy_version"), bool)
                or not isinstance(body.get("policy_version"), int) or body["policy_version"] < 1
                or not isinstance(body.get("trust_snapshot_id"), str)
                or len(body["trust_snapshot_id"]) != 64):
            raise PermissionError("Privileged execution grant is expired, malformed, or mismatched.")
        try:
            self._verifier.verify(base64.b64decode(signature, validate=True), _canonical(body))
        except (ValueError, TypeError, InvalidSignature) as error:
            raise PermissionError("Privileged execution grant signature failed.") from error
        try:
            with sqlite3.connect(self._database, timeout=10.0) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    "INSERT INTO consumed_execution_grants VALUES(?,?,?,?)",
                    (body["grant_id"], now, authenticated_requester_id, digest),
                )
                db.execute(
                    """INSERT INTO execution_grant_journal
                       (grant_id,state,started_at,updated_at,requester_id,payload_sha256,
                        outcome,quarantine_reason)
                       VALUES(?,?,?,?,?,?,NULL,NULL)""",
                    (body["grant_id"], "EXECUTION_STARTED", now, now,
                     authenticated_requester_id, digest),
                )
                correlation_id = payload.get("correlation_id")
                if not isinstance(correlation_id, str) or not correlation_id.strip():
                    correlation_id = body["grant_id"]
                intent = {
                    "grant_id": body["grant_id"], "operation": operation,
                    "requester_id": authenticated_requester_id,
                    "payload_sha256": digest, "correlation_id": correlation_id,
                    "idempotency_key": body["grant_id"],
                }
                db.execute(
                    """INSERT INTO recovery_execution_outbox
                       (grant_id,correlation_id,state,intent_json,outcome,result_sha256,
                        created_at,updated_at)
                       VALUES(?,?, 'PENDING', ?,NULL,NULL,?,?)""",
                    (body["grant_id"], correlation_id,
                     _canonical(intent).decode("utf-8"), now, now),
                )
        except sqlite3.IntegrityError as error:
            raise PermissionError("Privileged execution grant replay detected.") from error
        try:
            result = executor(payload=payload)
            if not isinstance(result, dict):
                raise TypeError("Privileged executor must return an object.")
            outcome = "SUCCEEDED"
            result_digest = hashlib.sha256(_canonical(result)).hexdigest()
        except Exception as error:
            result, outcome = None, "FAILED"
            result_digest = hashlib.sha256(_canonical(
                {"error_type": type(error).__name__}
            )).hexdigest()
        receipt_body = {
            "schema_version": 1, "grant_id": body["grant_id"],
            "operation": operation, "payload_sha256": digest,
            "requester_id": authenticated_requester_id,
            "approver_ids": body["approver_ids"],
            "policy_version": body["policy_version"],
            "trust_snapshot_id": body["trust_snapshot_id"],
            "outcome": outcome, "result_sha256": result_digest, "completed_at": now,
            "key_id": self._key_id, "key_version": self._key_version,
        }
        receipt_signature = base64.b64encode(
            self._signer.sign(_canonical(receipt_body))
        ).decode("ascii")
        with sqlite3.connect(self._database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO execution_grant_receipts VALUES(?,?,?)", (
                body["grant_id"], _canonical(receipt_body).decode("utf-8"), receipt_signature,
            ))
            db.execute(
                """UPDATE execution_grant_journal
                   SET state='RECEIPT_CREATED',updated_at=?,outcome=?
                   WHERE grant_id=? AND state='EXECUTION_STARTED'""",
                (now, outcome, body["grant_id"]),
            )
            if db.execute("SELECT changes()").fetchone()[0] != 1:
                raise RuntimeError("Execution grant journal state transition failed.")
            db.execute(
                """UPDATE recovery_execution_outbox
                   SET state=?,outcome=?,result_sha256=?,updated_at=?
                   WHERE grant_id=? AND state='PENDING'""",
                ("COMPLETED" if outcome == "SUCCEEDED" else "FAILED",
                 outcome, result_digest, now, body["grant_id"]),
            )
            if db.execute("SELECT changes()").fetchone()[0] != 1:
                raise RuntimeError("Recovery execution outbox transition failed.")
        receipt = {**receipt_body, "signature": receipt_signature}
        return {"status": outcome, "result": result, "receipt": receipt}

    def reconcile_incomplete(self, *, now: int) -> dict:
        """Quarantine started executions lacking a durable completion receipt.

        This is deliberately not a retry mechanism: after a crash the external
        executor's side effects may be uncertain and must be reconciled manually.
        """
        if isinstance(now, bool) or not isinstance(now, int) or now < 0:
            raise ValueError("Execution reconciliation time is invalid.")
        with sqlite3.connect(self._database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                """SELECT grant_id FROM execution_grant_journal
                   WHERE state='EXECUTION_STARTED' ORDER BY started_at,grant_id"""
            ).fetchall()
            for (grant_id,) in rows:
                db.execute(
                    """UPDATE execution_grant_journal
                       SET state='QUARANTINED',updated_at=?,
                           quarantine_reason='PROCESS_CRASH_OR_INCOMPLETE_RECEIPT'
                       WHERE grant_id=? AND state='EXECUTION_STARTED'""",
                    (now, grant_id),
                )
                db.execute(
                    """UPDATE recovery_execution_outbox
                       SET state='QUARANTINED',updated_at=?
                       WHERE grant_id=? AND state='PENDING'""",
                    (now, grant_id),
                )
        return {"quarantined_count": len(rows),
                "quarantined_grant_ids": [row[0] for row in rows],
                "automatic_retry": False}

    def reconcile_quarantined_execution(
        self, *, grant_id: str, external_receipt: dict, operator_approval: dict,
        external_receipt_verifier, dual_control_verifier, now: int,
    ) -> dict:
        """Reconcile external outcome with independent evidence and dual control.

        EXECUTED closes the outbox as externally confirmed. NOT_EXECUTED requires
        fresh authorization; it never reopens or retries the consumed grant.
        """
        if not isinstance(grant_id, str) or len(grant_id) != 64:
            raise ValueError("Execution grant ID is invalid.")
        if not isinstance(external_receipt, dict) or not isinstance(operator_approval, dict):
            raise ValueError("External receipt and operator approval must be objects.")
        if not callable(external_receipt_verifier) or not callable(dual_control_verifier):
            raise TypeError("Independent receipt and dual-control verifiers are required.")
        if isinstance(now, bool) or not isinstance(now, int) or now < 0:
            raise ValueError("Reconciliation timestamp is invalid.")
        if external_receipt_verifier(external_receipt) is not True:
            raise PermissionError("Independent external recovery receipt verification failed.")
        receipt_sha256 = hashlib.sha256(_canonical(external_receipt)).hexdigest()
        if dual_control_verifier(
            operator_approval, grant_id=grant_id,
            receipt_sha256=receipt_sha256, now=now,
        ) is not True:
            raise PermissionError("Dual-control reconciliation approval failed.")
        outcome = external_receipt.get("outcome")
        observed_at = external_receipt.get("observed_at")
        if outcome not in ("EXECUTED", "NOT_EXECUTED"):
            raise ValueError("External receipt outcome is unsupported.")
        if (isinstance(observed_at, bool) or not isinstance(observed_at, int)
                or observed_at < 0 or observed_at > now):
            raise ValueError("External receipt observation time is invalid.")
        result_sha256 = external_receipt.get("result_sha256")
        if outcome == "EXECUTED" and (
            not isinstance(result_sha256, str) or len(result_sha256) != 64
            or any(ch not in "0123456789abcdef" for ch in result_sha256)
        ):
            raise ValueError("Executed external receipt requires a valid result digest.")
        approval_sha256 = hashlib.sha256(_canonical(operator_approval)).hexdigest()
        with sqlite3.connect(self._database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT o.state,o.intent_json,o.created_at,j.state
                   FROM recovery_execution_outbox o
                   JOIN execution_grant_journal j ON j.grant_id=o.grant_id
                   WHERE o.grant_id=?""", (grant_id,),
            ).fetchone()
            if row is None or row[0] != "QUARANTINED" or row[3] != "QUARANTINED":
                raise PermissionError("Only a quarantined execution can be reconciled.")
            intent = json.loads(row[1])
            if (external_receipt.get("grant_id") != grant_id
                    or external_receipt.get("operation") != intent.get("operation")
                    or external_receipt.get("requester_id") != intent.get("requester_id")
                    or external_receipt.get("payload_sha256") != intent.get("payload_sha256")
                    or observed_at < row[2]):
                raise PermissionError("External receipt does not bind to the quarantined execution.")
            previous = db.execute(
                """SELECT event_hash FROM recovery_execution_reconciliations
                   ORDER BY rowid DESC LIMIT 1"""
            ).fetchone()
            previous_hash = previous[0] if previous else "0" * 64
            state = "RECONCILED_EXECUTED" if outcome == "EXECUTED" else "REAUTHORIZATION_REQUIRED"
            event = {
                "grant_id": grant_id, "outcome": outcome, "state": state,
                "receipt_sha256": receipt_sha256, "approval_sha256": approval_sha256,
                "observed_at": observed_at, "reconciled_at": now,
                "previous_hash": previous_hash,
            }
            event_hash = hashlib.sha256(_canonical(event)).hexdigest()
            db.execute(
                """INSERT INTO recovery_execution_reconciliations
                   (grant_id,outcome,receipt_sha256,approval_sha256,observed_at,
                    reconciled_at,previous_hash,event_hash)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (grant_id, outcome, receipt_sha256, approval_sha256, observed_at,
                 now, previous_hash, event_hash),
            )
            db.execute(
                """UPDATE recovery_execution_outbox
                   SET state=?,outcome=?,result_sha256=?,updated_at=?
                   WHERE grant_id=? AND state='QUARANTINED'""",
                (state, outcome, result_sha256 if outcome == "EXECUTED" else None,
                 now, grant_id),
            )
            if db.execute("SELECT changes()").fetchone()[0] != 1:
                raise PermissionError("Execution outbox changed concurrently.")
        return {"grant_id": grant_id, "state": state, "outcome": outcome,
                "receipt_sha256": receipt_sha256, "approval_sha256": approval_sha256,
                "automatic_retry": False}

    def verify_reconciliation_chain(self) -> dict:
        with sqlite3.connect(self._database, timeout=10.0) as db:
            rows = db.execute(
                """SELECT grant_id,outcome,receipt_sha256,approval_sha256,
                          observed_at,reconciled_at,previous_hash,event_hash
                   FROM recovery_execution_reconciliations
                   ORDER BY rowid"""
            ).fetchall()
        previous_hash = "0" * 64
        failures = []
        for row in rows:
            grant_id,outcome,receipt_sha256,approval_sha256,observed_at,reconciled_at,stored_previous,stored_hash = row
            event = {
                "grant_id": grant_id, "outcome": outcome,
                "state": "RECONCILED_EXECUTED" if outcome == "EXECUTED" else "REAUTHORIZATION_REQUIRED",
                "receipt_sha256": receipt_sha256, "approval_sha256": approval_sha256,
                "observed_at": observed_at, "reconciled_at": reconciled_at,
                "previous_hash": previous_hash,
            }
            calculated = hashlib.sha256(_canonical(event)).hexdigest()
            if stored_previous != previous_hash or stored_hash != calculated:
                failures.append({"grant_id": grant_id, "reason": "RECONCILIATION_CHAIN_INTEGRITY_FAILURE"})
            previous_hash = stored_hash
        return {"valid": not failures, "checked_events": len(rows),
                "head_hash": previous_hash, "failures": failures}

    def get_outbox_state(self, grant_id: str) -> dict | None:
        """Return durable execution intent state; never implies external side-effect success."""
        if not isinstance(grant_id, str) or len(grant_id) != 64:
            raise ValueError("Execution grant ID is invalid.")
        with sqlite3.connect(self._database, timeout=10.0) as db:
            row = db.execute(
                """SELECT correlation_id,state,intent_json,outcome,result_sha256,
                          created_at,updated_at
                   FROM recovery_execution_outbox WHERE grant_id=?""", (grant_id,),
            ).fetchone()
        if row is None:
            return None
        return {"grant_id": grant_id, "correlation_id": row[0], "state": row[1],
                "intent": json.loads(row[2]), "outcome": row[3],
                "result_sha256": row[4], "created_at": row[5], "updated_at": row[6]}

    def get_execution_state(self, grant_id: str) -> dict | None:
        if not isinstance(grant_id, str) or len(grant_id) != 64:
            raise ValueError("Execution grant ID is invalid.")
        with sqlite3.connect(self._database, timeout=10.0) as db:
            row = db.execute(
                """SELECT state,started_at,updated_at,requester_id,payload_sha256,
                          outcome,quarantine_reason
                   FROM execution_grant_journal WHERE grant_id=?""", (grant_id,),
            ).fetchone()
        if row is None:
            return None
        return {"grant_id": grant_id, "state": row[0], "started_at": row[1],
                "updated_at": row[2], "requester_id": row[3],
                "payload_sha256": row[4], "outcome": row[5],
                "quarantine_reason": row[6]}

    def verify_journal_consistency(self) -> dict:
        """Check journal/consumed-grant/receipt invariants without guessing side effects."""
        with sqlite3.connect(self._database, timeout=10.0) as db:
            rows = db.execute(
                """SELECT j.grant_id,j.state,j.outcome,c.grant_id,
                          r.receipt_json,r.receipt_signature,
                          o.state,o.outcome,o.result_sha256,
                          x.outcome,x.receipt_sha256,x.approval_sha256
                   FROM execution_grant_journal j
                   LEFT JOIN consumed_execution_grants c ON c.grant_id=j.grant_id
                   LEFT JOIN execution_grant_receipts r ON r.grant_id=j.grant_id
                   LEFT JOIN recovery_execution_outbox o ON o.grant_id=j.grant_id
                   LEFT JOIN recovery_execution_reconciliations x ON x.grant_id=j.grant_id
                   ORDER BY j.grant_id"""
            ).fetchall()
        failures = []
        for (grant_id, state, outcome, consumed_id, receipt_json, receipt_signature,
             outbox_state, outbox_outcome, outbox_result_sha256,
             reconciliation_outcome, reconciliation_receipt_sha256,
             reconciliation_approval_sha256) in rows:
            if consumed_id is None:
                failures.append({"grant_id": grant_id, "reason": "JOURNAL_WITHOUT_CONSUMED_GRANT"})
                continue
            if outbox_state is None:
                failures.append({"grant_id": grant_id, "reason": "EXECUTION_OUTBOX_MISSING"})
                continue
            if state == "RECEIPT_CREATED":
                if (receipt_json is None or receipt_signature is None
                        or outcome not in ("SUCCEEDED", "FAILED")
                        or outbox_state not in ("COMPLETED", "FAILED")
                        or outbox_outcome != outcome or not outbox_result_sha256):
                    failures.append({"grant_id": grant_id, "reason": "RECEIPT_STATE_MISMATCH"})
                    continue
                try:
                    receipt_body = json.loads(receipt_json)
                    receipt = {**receipt_body, "signature": receipt_signature}
                    if (receipt_body.get("grant_id") != grant_id
                            or receipt_body.get("outcome") != outcome
                            or receipt_body.get("result_sha256") != outbox_result_sha256
                            or not self.verify_receipt(receipt)):
                        failures.append({"grant_id": grant_id, "reason": "RECEIPT_SIGNATURE_OR_CONTENT_INVALID"})
                except (TypeError, ValueError):
                    failures.append({"grant_id": grant_id, "reason": "RECEIPT_JSON_INVALID"})
            elif state == "QUARANTINED":
                if receipt_json is not None or receipt_signature is not None:
                    failures.append({"grant_id": grant_id, "reason": "QUARANTINE_HAS_INTERNAL_RECEIPT"})
                if outbox_state == "QUARANTINED":
                    if reconciliation_outcome is not None:
                        failures.append({"grant_id": grant_id, "reason": "UNEXPECTED_RECONCILIATION_RECORD"})
                elif outbox_state in ("RECONCILED_EXECUTED", "REAUTHORIZATION_REQUIRED"):
                    expected_outcome = "EXECUTED" if outbox_state == "RECONCILED_EXECUTED" else "NOT_EXECUTED"
                    if (reconciliation_outcome != expected_outcome
                            or not reconciliation_receipt_sha256
                            or not reconciliation_approval_sha256):
                        failures.append({"grant_id": grant_id, "reason": "RECONCILIATION_EVIDENCE_MISSING"})
                else:
                    failures.append({"grant_id": grant_id, "reason": "QUARANTINE_OUTBOX_MISMATCH"})
            elif state == "EXECUTION_STARTED":
                if outbox_state != "PENDING":
                    failures.append({"grant_id": grant_id, "reason": "INCOMPLETE_OUTBOX_STATE_MISMATCH"})
                failures.append({"grant_id": grant_id, "reason": "INCOMPLETE_EXECUTION_NOT_RECONCILED"})
            else:
                failures.append({"grant_id": grant_id, "reason": "UNKNOWN_JOURNAL_STATE"})
        chain = self.verify_reconciliation_chain()
        if not chain["valid"]:
            failures.extend(chain["failures"])
        return {"valid": not failures, "checked_journal_entries": len(rows),
                "reconciliation_chain": chain, "failures": failures}

    def verify_receipt(self, receipt: dict) -> bool:
        if not isinstance(receipt, dict) or not isinstance(receipt.get("signature"), str):
            return False
        body = {key: value for key, value in receipt.items() if key != "signature"}
        try:
            self._verifier.verify(
                base64.b64decode(receipt["signature"], validate=True), _canonical(body)
            )
        except (ValueError, TypeError, InvalidSignature):
            return False
        return body.get("key_id") == self._key_id and body.get("key_version") == self._key_version


class VerifiedPrivilegedExecutionGrantGateway:
    """Issue execution grants only after signed dual control, policy and trust checks.

    This gateway composes the lower-level grant signer with independent
    receipt/approval verification, active policy evaluation and a
    request-context-bound cross-database trust snapshot.
    """
    def __init__(self, *, execution_authority, receipt_verifier,
                 approval_verifier, policy_registry, risk_classifier,
                 trust_snapshot_authority):
        required = (
            (execution_authority, "issue"),
            (approval_verifier, "verify"),
            (policy_registry, "evaluate"),
            (trust_snapshot_authority, "verify_and_consume"),
        )
        if any(not callable(getattr(obj, method, None)) for obj, method in required):
            raise TypeError("Grant issuance dependencies lack required verification methods.")
        if not callable(receipt_verifier) or not callable(risk_classifier):
            raise TypeError("Independent receipt verifier and trusted risk classifier are required.")
        self._authority = execution_authority
        self._receipt_verifier = receipt_verifier
        self._approval_verifier = approval_verifier
        self._policy_registry = policy_registry
        self._risk_classifier = risk_classifier
        self._trust = trust_snapshot_authority

    def issue(self, *, operation: str, payload: dict,
              authenticated_requester_id: str, receipt: dict,
              approvals: list[dict], policy_version: int,
              trust_snapshot: dict, now: int, ttl_seconds: int = 30) -> dict:
        if (not isinstance(operation, str) or not operation.strip()
                or not isinstance(payload, dict)
                or not isinstance(authenticated_requester_id, str)
                or not authenticated_requester_id.strip()
                or isinstance(now, bool) or not isinstance(now, int) or now < 0):
            raise PermissionError("Privileged execution grant request is malformed.")
        if not isinstance(receipt, dict) or self._receipt_verifier(receipt) is not True:
            raise PermissionError("Independent recovery receipt verification failed.")
        if not isinstance(approvals, list) or len(approvals) != 2:
            raise PermissionError("Exactly two signed recovery approvals are required.")
        receipt_digest = hashlib.sha256(_canonical(receipt)).hexdigest()
        approver_ids = []
        approval_authorization_ids = set()
        for approval in approvals:
            if not isinstance(approval, dict):
                raise PermissionError("Signed recovery approval envelope is invalid.")
            signed_approval = approval.get("approval", approval)
            if (not isinstance(signed_approval, dict)
                    or signed_approval.get("requester_id") != authenticated_requester_id
                    or signed_approval.get("approver_id") == authenticated_requester_id):
                raise PermissionError("Approval requester or approver identity mismatch.")
            approval_authorization_id = signed_approval.get("authorization_id")
            if not isinstance(approval_authorization_id, str) or not approval_authorization_id.strip():
                raise PermissionError("Recovery authorization identity is missing from approval.")
            approval_authorization_ids.add(approval_authorization_id)
            approver_id = signed_approval.get("approver_id")
            if not isinstance(approver_id, str) or not approver_id.strip():
                raise PermissionError("Trusted recovery approver identity is missing.")
            if self._approval_verifier.verify(
                approval, authorization_id=approval_authorization_id,
                receipt_sha256=receipt_digest, now=now,
            ) is not True:
                raise PermissionError("Recovery approval signature verification failed.")
            approver_ids.append(approver_id)
        if len(set(approver_ids)) != 2:
            raise PermissionError("Two distinct recovery approvers are required.")
        if len(approval_authorization_ids) != 1:
            raise PermissionError("Dual-control approvals must bind the same recovery authorization.")
        risk_level = self._risk_classifier(
            operation=operation, payload=payload, receipt=receipt,
            approvals=approvals,
        )
        self._policy_registry.evaluate(
            version=policy_version, risk_level=risk_level, now=now,
        )
        payload_digest = hashlib.sha256(_canonical(payload)).hexdigest()
        authorization_id = next(iter(approval_authorization_ids))
        context = {
            "operation": operation,
            "authorization_id": authorization_id,
            "requester_id": authenticated_requester_id,
            "payload_sha256": payload_digest,
            "receipt_sha256": receipt_digest,
            "approvals_sha256": hashlib.sha256(_canonical(approvals)).hexdigest(),
            "approver_ids": sorted(approver_ids),
            "policy_version": policy_version,
        }
        verified_snapshot = self._trust.verify_and_consume(
            snapshot=trust_snapshot, now=now, expected_context=context,
        )
        snapshot_id = verified_snapshot.get("snapshot_id") if isinstance(verified_snapshot, dict) else None
        if not isinstance(snapshot_id, str) or len(snapshot_id) != 64:
            raise PermissionError("Verified trust snapshot did not return a valid snapshot ID.")
        return self._authority.issue(
            operation=operation, payload=payload,
            requester_id=authenticated_requester_id,
            approver_ids=approver_ids, policy_version=policy_version,
            trust_snapshot_id=snapshot_id, now=now, ttl_seconds=ttl_seconds,
        )


@dataclass(frozen=True, slots=True)
class RecoveryExecutionRequest:
    """Immutable typed input accepted by the protected recovery facade."""
    authorization_id: str
    bundle: dict
    idempotency_key: str
    now: int
    attestation: dict


class ProtectedRecoveryFacade:
    """Narrow application boundary for privileged recovery execution.

    Keep this facade in the trusted recovery service process. Do not inject the
    underlying restore callable into Agents, RuntimeServices, or general tools.
    Python object privacy is not a sandbox: deployment isolation and repository-
    wide call-site controls are still required.
    """

    __slots__ = (
        "_witness_service", "_witness_key_registry",
        "_external_checkpoint_verifier", "_tsa_freshness_verifier",
        "_joint_security_reconciliation_verifier", "_restore_executor",
    )

    def __init__(
        self, *, witness_service, witness_key_registry,
        external_checkpoint_verifier, tsa_freshness_verifier,
        joint_security_reconciliation_verifier, restore_executor,
    ):
        required = {
            "witness_service": witness_service,
            "witness_key_registry": witness_key_registry,
            "external_checkpoint_verifier": external_checkpoint_verifier,
            "tsa_freshness_verifier": tsa_freshness_verifier,
            "joint_security_reconciliation_verifier": joint_security_reconciliation_verifier,
            "restore_executor": restore_executor,
        }
        missing = [name for name, value in required.items() if value is None]
        if missing:
            raise ValueError("Protected recovery facade requires: " + ", ".join(missing))
        if not callable(external_checkpoint_verifier):
            raise TypeError("external_checkpoint_verifier must be callable.")
        if not callable(tsa_freshness_verifier):
            raise TypeError("tsa_freshness_verifier must be callable.")
        if not callable(joint_security_reconciliation_verifier):
            raise TypeError("joint_security_reconciliation_verifier must be callable.")
        if not callable(restore_executor):
            raise TypeError("restore_executor must be callable.")
        if not callable(getattr(witness_service, "execute_protected_recovery", None)):
            raise TypeError("witness_service does not support protected recovery orchestration.")
        self._witness_service = witness_service
        self._witness_key_registry = witness_key_registry
        self._external_checkpoint_verifier = external_checkpoint_verifier
        self._tsa_freshness_verifier = tsa_freshness_verifier
        self._joint_security_reconciliation_verifier = joint_security_reconciliation_verifier
        self._restore_executor = restore_executor

    def reconcile_on_startup(self, *, now: int) -> dict:
        """Quarantine incomplete durable executions before accepting IPC traffic."""
        reconcile = getattr(
            self._witness_service, "quarantine_incomplete_recovery_executions", None,
        )
        if not callable(reconcile):
            raise RuntimeError("Witness service lacks startup recovery reconciliation.")
        return reconcile(now=now)

    def execute(self, request: RecoveryExecutionRequest) -> dict:
        if type(request) is not RecoveryExecutionRequest:
            raise TypeError("Protected recovery requires a RecoveryExecutionRequest.")
        return self._witness_service.execute_protected_recovery(
            authorization_id=request.authorization_id,
            bundle=request.bundle,
            idempotency_key=request.idempotency_key,
            now=request.now,
            attestation=request.attestation,
            witness_key_registry=self._witness_key_registry,
            external_checkpoint_verifier=self._external_checkpoint_verifier,
            tsa_freshness_verifier=self._tsa_freshness_verifier,
            joint_security_reconciliation_verifier=self._joint_security_reconciliation_verifier,
            executor=self._restore_executor,
        )


class ProtectedRecoveryIPCHandler:
    """Dispatch authenticated IPC envelopes into the typed recovery facade.

    A transport adapter must authenticate OS peer credentials before calling
    handle(); this class intentionally does not claim to provide a socket server.
    """

    _PAYLOAD_FIELDS = {
        "authorization_id", "bundle", "idempotency_key", "now", "attestation",
    }

    def __init__(self, *, authenticator: RecoveryIPCAuthenticator,
                 facade: ProtectedRecoveryFacade):
        if not callable(getattr(authenticator, "verify_and_consume", None)):
            raise TypeError("authenticator must support verify_and_consume().")
        if not callable(getattr(facade, "execute", None)):
            raise TypeError("facade must support execute().")
        self._authenticator = authenticator
        self._facade = facade

    def reconcile_on_startup(self, *, now: int) -> dict:
        """Run durable recovery quarantine through the trusted facade."""
        reconcile = getattr(self._facade, "reconcile_on_startup", None)
        if not callable(reconcile):
            raise RuntimeError("Protected recovery facade lacks startup reconciliation.")
        return reconcile(now=now)

    def handle(self, envelope: dict, *, now: int) -> dict:
        authenticated = self._authenticator.verify_and_consume(envelope, now=now)
        payload = authenticated["payload"]
        if set(payload) != self._PAYLOAD_FIELDS:
            raise PermissionError("Protected recovery IPC payload schema is invalid.")
        request = RecoveryExecutionRequest(
            authorization_id=payload["authorization_id"],
            bundle=payload["bundle"],
            idempotency_key=payload["idempotency_key"],
            now=payload["now"],
            attestation=payload["attestation"],
        )
        if request.now != now:
            raise PermissionError("Recovery request clock does not match authenticated IPC time.")
        result = self._facade.execute(request)
        if not isinstance(result, dict):
            raise TypeError("Protected recovery facade returned an invalid response.")
        return {"status": "accepted", "principal": authenticated["principal"], "result": result}


class RecoveryIPCAuthenticator:
    """Authenticate trusted-service IPC envelopes and persist nonce replay state.

    HMAC keys belong only to separately permissioned service identities. Never
    provide these credentials to Agents, prompts, tools, or model-generated code.
    """

    def __init__(self, *, database: str | Path, principal_keys: dict[str, bytes],
                 max_age_seconds: int = 30):
        if not isinstance(principal_keys, dict) or not principal_keys:
            raise ValueError("At least one trusted IPC principal key is required.")
        if any(not isinstance(name, str) or not name or not isinstance(key, bytes) or len(key) < 32
               for name, key in principal_keys.items()):
            raise ValueError("IPC principal names and keys are invalid; keys require at least 32 bytes.")
        if isinstance(max_age_seconds, bool) or not isinstance(max_age_seconds, int) or max_age_seconds <= 0:
            raise ValueError("max_age_seconds must be a positive integer.")
        self._keys = dict(principal_keys)
        import threading
        self._rotation_lock = threading.RLock()
        self.max_age_seconds = max_age_seconds
        self.database = str(database)
        Path(self.database).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.database) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS recovery_ipc_nonces (
                    principal TEXT NOT NULL,
                    nonce TEXT NOT NULL,
                    issued_at INTEGER NOT NULL,
                    PRIMARY KEY(principal, nonce)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS recovery_ipc_principals (
                    principal TEXT PRIMARY KEY,
                    key_version INTEGER NOT NULL CHECK(key_version >= 1),
                    revoked INTEGER NOT NULL DEFAULT 0 CHECK(revoked IN (0,1)),
                    key_fingerprint TEXT
                )
            """)
            columns = {row[1] for row in db.execute(
                "PRAGMA table_info(recovery_ipc_principals)"
            ).fetchall()}
            if "key_fingerprint" not in columns:
                db.execute("ALTER TABLE recovery_ipc_principals ADD COLUMN key_fingerprint TEXT")
            db.execute("""
                CREATE TABLE IF NOT EXISTS recovery_ipc_key_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    principal TEXT NOT NULL,
                    event_type TEXT NOT NULL CHECK(event_type IN ('REGISTERED','ROTATED','REVOKED')),
                    key_version INTEGER NOT NULL,
                    occurred_at INTEGER NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS recovery_ipc_audit_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    principal TEXT NOT NULL,
                    event_type TEXT NOT NULL CHECK(event_type IN ('REGISTERED','ROTATED','REVOKED')),
                    key_version INTEGER NOT NULL,
                    occurred_at INTEGER NOT NULL,
                    previous_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL UNIQUE
                )
            """)
            for principal in self._keys:
                cursor = db.execute(
                    "INSERT OR IGNORE INTO recovery_ipc_principals(principal,key_version,revoked,key_fingerprint) VALUES (?,1,0,?)",
                    (principal, hashlib.sha256(self._keys[principal]).hexdigest()),
                )
                if cursor.rowcount:
                    registered_at = int(time.time())
                    db.execute(
                        "INSERT INTO recovery_ipc_key_events(principal,event_type,key_version,occurred_at) VALUES (?,?,1,?)",
                        (principal, "REGISTERED", registered_at),
                    )
                    self._append_audit_event(
                        db, principal=principal, event_type="REGISTERED",
                        key_version=1, occurred_at=registered_at,
                    )
        self._refresh_principal_state()
        with sqlite3.connect(self.database) as db:
            for principal, key in self._keys.items():
                row = db.execute(
                    "SELECT key_fingerprint FROM recovery_ipc_principals WHERE principal=?",
                    (principal,),
                ).fetchone()
                fingerprint = hashlib.sha256(key).hexdigest()
                if row is None or (row[0] is not None and row[0] != fingerprint):
                    raise RuntimeError("Configured IPC key does not match the persisted key version.")
                if row[0] is None:
                    db.execute(
                        "UPDATE recovery_ipc_principals SET key_fingerprint=? WHERE principal=?",
                        (fingerprint, principal),
                    )

    @staticmethod
    def _append_audit_event(db, *, principal: str, event_type: str,
                            key_version: int, occurred_at: int) -> str:
        row = db.execute(
            "SELECT event_hash FROM recovery_ipc_audit_events ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        previous_hash = row[0] if row else "0" * 64
        event = {
            "principal": principal, "event_type": event_type,
            "key_version": key_version, "occurred_at": occurred_at,
            "previous_hash": previous_hash,
        }
        event_hash = hashlib.sha256(_canonical(event)).hexdigest()
        db.execute(
            """INSERT INTO recovery_ipc_audit_events
               (principal,event_type,key_version,occurred_at,previous_hash,event_hash)
               VALUES (?,?,?,?,?,?)""",
            (principal, event_type, key_version, occurred_at, previous_hash, event_hash),
        )
        return event_hash

    def verify_key_audit_chain(self) -> dict:
        """Verify sequence continuity and every SHA-256 link in the IPC lifecycle ledger."""
        with sqlite3.connect(self.database) as db:
            rows = db.execute(
                """SELECT sequence,principal,event_type,key_version,occurred_at,
                          previous_hash,event_hash
                   FROM recovery_ipc_audit_events ORDER BY sequence"""
            ).fetchall()
        previous_hash = "0" * 64
        for expected_sequence, row in enumerate(rows, start=1):
            sequence, principal, event_type, key_version, occurred_at, stored_previous, stored_hash = row
            event = {
                "principal": principal, "event_type": event_type,
                "key_version": key_version, "occurred_at": occurred_at,
                "previous_hash": previous_hash,
            }
            calculated = hashlib.sha256(_canonical(event)).hexdigest()
            if sequence != expected_sequence or stored_previous != previous_hash or stored_hash != calculated:
                return {"valid": False, "verified_events": expected_sequence - 1,
                        "failed_sequence": sequence}
            previous_hash = stored_hash
        return {"valid": True, "verified_events": len(rows), "head_hash": previous_hash}

    def _refresh_principal_state(self) -> None:
        with sqlite3.connect(self.database) as db:
            rows = db.execute(
                "SELECT principal,key_version,revoked FROM recovery_ipc_principals"
            ).fetchall()
        self._principal_versions = {name: version for name, version, _ in rows}
        self._revoked_principals = {name for name, _, revoked in rows if revoked}

    def rotate_principal_key(self, *, principal: str, new_key: bytes) -> int:
        """Install externally provisioned key material and persist a new key version.

        The caller must store new_key in its KMS/secret manager before invoking
        this method. Raw key material is never written to this SQLite database.
        """
        if principal not in self._keys:
            raise KeyError("Unknown recovery IPC principal.")
        if not isinstance(new_key, bytes) or len(new_key) < 32:
            raise ValueError("IPC keys require at least 32 bytes.")
        with self._rotation_lock:
            return self._rotate_principal_key_locked(principal=principal, new_key=new_key)

    def _rotate_principal_key_locked(self, *, principal: str, new_key: bytes) -> int:
        if principal in self._revoked_principals:
            raise PermissionError("Revoked IPC principal cannot be rotated; re-enrolment is required.")
        with sqlite3.connect(self.database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT key_version,revoked FROM recovery_ipc_principals WHERE principal=?",
                (principal,),
            ).fetchone()
            if row is None or row[1]:
                raise PermissionError("IPC principal is missing or revoked.")
            version = row[0] + 1
            db.execute(
                "UPDATE recovery_ipc_principals SET key_version=?,key_fingerprint=? WHERE principal=?",
                (version, hashlib.sha256(new_key).hexdigest(), principal),
            )
            rotated_at = int(time.time())
            db.execute(
                "INSERT INTO recovery_ipc_key_events(principal,event_type,key_version,occurred_at) VALUES (?,?,?,?)",
                (principal, "ROTATED", version, rotated_at),
            )
            self._append_audit_event(
                db, principal=principal, event_type="ROTATED",
                key_version=version, occurred_at=rotated_at,
            )
        self._keys[principal] = new_key
        self._principal_versions[principal] = version
        return version

    def revoke_principal(self, *, principal: str) -> None:
        """Persistently revoke a principal; revocation survives authenticator restart."""
        with sqlite3.connect(self.database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT key_version,revoked FROM recovery_ipc_principals WHERE principal=?",
                (principal,),
            ).fetchone()
            if row is None:
                raise KeyError("Unknown recovery IPC principal.")
            if row[1]:
                return
            db.execute(
                "UPDATE recovery_ipc_principals SET revoked=1 WHERE principal=?",
                (principal,),
            )
            revoked_at = int(time.time())
            db.execute(
                "INSERT INTO recovery_ipc_key_events(principal,event_type,key_version,occurred_at) VALUES (?,?,?,?)",
                (principal, "REVOKED", row[0], revoked_at),
            )
            self._append_audit_event(
                db, principal=principal, event_type="REVOKED",
                key_version=row[0], occurred_at=revoked_at,
            )
        self._revoked_principals.add(principal)

    def principal_key_status(self, *, principal: str) -> dict:
        with sqlite3.connect(self.database) as db:
            row = db.execute(
                "SELECT key_version,revoked FROM recovery_ipc_principals WHERE principal=?",
                (principal,),
            ).fetchone()
        if row is None:
            raise KeyError("Unknown recovery IPC principal.")
        return {"principal": principal, "key_version": row[0], "revoked": bool(row[1])}

    @staticmethod
    def signing_bytes(*, principal: str, issued_at: int, nonce: str, payload: dict) -> bytes:
        return _canonical({
            "principal": principal, "issued_at": issued_at,
            "nonce": nonce, "payload": payload,
        })

    @classmethod
    def sign_envelope(cls, *, principal: str, key: bytes, issued_at: int,
                      nonce: str, payload: dict) -> dict:
        import hmac
        signature = hmac.new(
            key, cls.signing_bytes(
                principal=principal, issued_at=issued_at, nonce=nonce, payload=payload,
            ), hashlib.sha256,
        ).hexdigest()
        return {
            "principal": principal, "issued_at": issued_at,
            "nonce": nonce, "payload": payload, "signature": signature,
        }

    def verify_and_consume(self, envelope: dict, *, now: int) -> dict:
        import hmac
        if not isinstance(envelope, dict) or set(envelope) != {
            "principal", "issued_at", "nonce", "payload", "signature",
        }:
            raise PermissionError("Recovery IPC envelope schema is invalid.")
        principal = envelope["principal"]
        issued_at = envelope["issued_at"]
        nonce = envelope["nonce"]
        payload = envelope["payload"]
        signature = envelope["signature"]
        if (not isinstance(principal, str) or principal not in self._keys
                or isinstance(issued_at, bool) or not isinstance(issued_at, int)
                or isinstance(now, bool) or not isinstance(now, int)
                or not isinstance(nonce, str) or not nonce or len(nonce) > 256
                or not isinstance(payload, dict) or not isinstance(signature, str)):
            raise PermissionError("Recovery IPC identity or fields are invalid.")
        if principal in self._revoked_principals:
            raise PermissionError("Recovery IPC principal is revoked.")
        # Re-read durable lifecycle state on every request so another
        # authenticator process observes rotations and revocations immediately.
        with sqlite3.connect(self.database, timeout=10.0) as db:
            state = db.execute(
                "SELECT key_version,revoked FROM recovery_ipc_principals WHERE principal=?",
                (principal,),
            ).fetchone()
        if (state is None or state[1]
                or state[0] != self._principal_versions.get(principal)):
            raise PermissionError("Recovery IPC principal key is stale or revoked.")
        if issued_at > now or now - issued_at > self.max_age_seconds:
            raise PermissionError("Recovery IPC request is expired or future-dated.")
        expected = hmac.new(
            self._keys[principal],
            self.signing_bytes(
                principal=principal, issued_at=issued_at, nonce=nonce, payload=payload,
            ), hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise PermissionError("Recovery IPC request signature is invalid.")
        try:
            with sqlite3.connect(self.database, timeout=10.0) as db:
                db.execute("BEGIN IMMEDIATE")
                # Re-check lifecycle state while holding the SQLite writer lock.
                # This closes the verify-then-revoke race before nonce consumption.
                durable_state = db.execute(
                    "SELECT key_version,revoked,key_fingerprint FROM recovery_ipc_principals WHERE principal=?",
                    (principal,),
                ).fetchone()
                expected_fingerprint = hashlib.sha256(self._keys[principal]).hexdigest()
                if (durable_state is None or durable_state[1]
                        or durable_state[0] != self._principal_versions.get(principal)
                        or durable_state[2] != expected_fingerprint):
                    raise PermissionError("Recovery IPC principal changed during authentication.")
                db.execute(
                    "INSERT INTO recovery_ipc_nonces(principal,nonce,issued_at) VALUES (?,?,?)",
                    (principal, nonce, issued_at),
                )
        except sqlite3.IntegrityError as error:
            raise PermissionError("Recovery IPC nonce replay detected.") from error
        return {"principal": principal, "payload": payload}


class UnixRecoveryIPCServer:
    """Bounded newline-JSON IPC server restricted by Linux peer UID.

    Bind only to a private local socket path. This server deliberately fails
    closed where SO_PEERCRED is unavailable; it is not a Windows transport.
    """

    def __init__(self, *, socket_path: str | Path,
                 request_handler: ProtectedRecoveryIPCHandler,
                 allowed_uids: set[int], max_request_bytes: int = 1_048_576,
                 client_timeout_seconds: float = 5.0,
                 max_concurrent_clients: int = 8,
                 socket_mode: int = 0o600, clock=None):
        import os
        import socket
        import time
        import socketserver
        import stat
        import struct
        import threading

        if not hasattr(socket, "SO_PEERCRED"):
            raise RuntimeError("Unix recovery IPC requires Linux SO_PEERCRED support.")
        if not isinstance(allowed_uids, set) or not allowed_uids:
            raise ValueError("At least one explicitly allowed peer UID is required.")
        if any(isinstance(uid, bool) or not isinstance(uid, int) or uid < 0 for uid in allowed_uids):
            raise ValueError("Allowed peer UIDs must be non-negative integers.")
        if isinstance(max_request_bytes, bool) or not isinstance(max_request_bytes, int) or max_request_bytes < 256:
            raise ValueError("max_request_bytes must be an integer of at least 256.")
        if (isinstance(client_timeout_seconds, bool)
                or not isinstance(client_timeout_seconds, (int, float))
                or client_timeout_seconds <= 0):
            raise ValueError("client_timeout_seconds must be a positive number.")
        if (isinstance(max_concurrent_clients, bool)
                or not isinstance(max_concurrent_clients, int)
                or max_concurrent_clients < 1):
            raise ValueError("max_concurrent_clients must be a positive integer.")
        if not isinstance(socket_mode, int) or isinstance(socket_mode, bool) or socket_mode not in (0o600, 0o660):
            raise ValueError("socket_mode must be 0600 or 0660.")
        if not callable(getattr(request_handler, "handle", None)):
            raise TypeError("request_handler must support handle().")
        self.socket_path = str(socket_path)
        self._request_handler = request_handler
        self._allowed_uids = frozenset(allowed_uids)
        self._max_request_bytes = max_request_bytes
        self._client_timeout_seconds = float(client_timeout_seconds)
        self._socket_mode = socket_mode
        if clock is not None and not callable(clock):
            raise TypeError("clock must be callable.")
        self._clock = clock or time.time
        self._client_slots = threading.BoundedSemaphore(max_concurrent_clients)
        parent = os.path.dirname(os.path.abspath(self.socket_path))
        os.makedirs(parent, mode=0o700, exist_ok=True)
        if os.path.lexists(self.socket_path):
            mode = os.lstat(self.socket_path).st_mode
            if not stat.S_ISSOCK(mode):
                raise RuntimeError("Refusing to replace a non-socket path.")
            raise RuntimeError("Socket path already exists; remove stale socket explicitly.")
        outer = self

        class _Server(socketserver.ThreadingUnixStreamServer):
            # Non-daemon workers plus block_on_close make server_close wait
            # for bounded in-flight handlers instead of abandoning them.
            daemon_threads = False
            block_on_close = True
            allow_reuse_address = False
            request_queue_size = 16

            def process_request(self, request, client_address):
                if not outer._client_slots.acquire(blocking=False):
                    self.shutdown_request(request)
                    return
                try:
                    super().process_request(request, client_address)
                except Exception:
                    outer._client_slots.release()
                    raise

            def process_request_thread(self, request, client_address):
                try:
                    super().process_request_thread(request, client_address)
                finally:
                    outer._client_slots.release()

        class _Handler(socketserver.StreamRequestHandler):
            def handle(self):
                self.request.settimeout(outer._client_timeout_seconds)
                peer = self.request.getsockopt(
                    socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"),
                )
                _pid, uid, _gid = struct.unpack("3i", peer)
                if uid not in outer._allowed_uids:
                    self._write({"status": "rejected", "error": "peer UID is not authorized"})
                    return
                raw = self.rfile.readline(outer._max_request_bytes + 1)
                if not raw or len(raw) > outer._max_request_bytes or not raw.endswith(b"\n"):
                    self._write({"status": "rejected", "error": "request frame is invalid or too large"})
                    return
                try:
                    envelope = json.loads(raw.decode("utf-8"))
                    result = outer._request_handler.handle(envelope, now=int(outer._clock()))
                    self._write(result)
                except (ValueError, TypeError, PermissionError, UnicodeDecodeError) as error:
                    self._write({"status": "rejected", "error": str(error)[:256]})
                except Exception:
                    self._write({"status": "error", "error": "internal recovery IPC failure"})

            def _write(self, value):
                data = _canonical(value) + b"\n"
                self.wfile.write(data)
                self.wfile.flush()

        self._server = _Server(self.socket_path, _Handler)
        try:
            os.chmod(self.socket_path, self._socket_mode)
            mode = os.lstat(self.socket_path).st_mode
            if not stat.S_ISSOCK(mode):
                raise RuntimeError("Bound IPC path is not a Unix socket.")
        except Exception:
            self._server.server_close()
            if os.path.lexists(self.socket_path) and stat.S_ISSOCK(os.lstat(self.socket_path).st_mode):
                os.unlink(self.socket_path)
            raise

    def serve_forever(self, poll_interval: float = 0.25):
        self._server.serve_forever(poll_interval=poll_interval)

    def shutdown(self):
        """Stop accepting new requests; call from a thread other than serve_forever."""
        self._server.shutdown()

    def server_close(self):
        """Close listener and wait for all bounded in-flight handlers to finish."""
        import os
        import stat
        self._server.server_close()
        if os.path.lexists(self.socket_path) and stat.S_ISSOCK(os.lstat(self.socket_path).st_mode):
            os.unlink(self.socket_path)


class ExecutionAuthorizedRecoveryIPCHandler:
    """Require a signed, single-use execution grant at the recovery IPC boundary.

    The IPC principal is the authenticated requester identity. The grant is
    checked against the exact typed recovery payload before the facade can run.
    """
    _PAYLOAD_FIELDS = {
        "authorization_id", "bundle", "idempotency_key", "now",
        "attestation", "execution_grant", "correlation_id",
    }
    OPERATION = "PROTECTED_RECOVERY_RESTORE"

    def __init__(self, *, authenticator: RecoveryIPCAuthenticator,
                 facade: ProtectedRecoveryFacade,
                 execution_authority: SingleUsePrivilegedExecutionAuthorization,
                 event_ledger):
        if not callable(getattr(authenticator, "verify_and_consume", None)):
            raise TypeError("authenticator must support verify_and_consume().")
        if not callable(getattr(facade, "execute", None)):
            raise TypeError("facade must support execute().")
        if not callable(getattr(execution_authority, "execute", None)):
            raise TypeError("execution_authority must support execute().")
        if not callable(getattr(event_ledger, "append", None)):
            raise TypeError("event_ledger must support append().")
        self._authenticator = authenticator
        self._facade = facade
        self._execution_authority = execution_authority
        self._event_ledger = event_ledger

    def reconcile_on_startup(self, *, now: int) -> dict:
        """Reconcile all durable security ledgers before the daemon accepts IPC."""
        grant_reconcile = self._execution_authority.reconcile_incomplete(now=now)
        facade_reconcile = getattr(self._facade, "reconcile_on_startup", None)
        if not callable(facade_reconcile):
            raise RuntimeError("Protected recovery facade lacks startup reconciliation.")
        recovery_reconcile = facade_reconcile(now=now)
        audit_check = self._authenticator.verify_key_audit_chain()
        journal_check = self._execution_authority.verify_journal_consistency()
        event_check = self._event_ledger.verify()
        if not isinstance(event_check, dict) or event_check.get("valid") is not True:
            raise RuntimeError("Security event correlation ledger verification failed; service remains closed.")
        if not isinstance(audit_check, dict) or audit_check.get("valid") is not True:
            raise RuntimeError("Recovery IPC key audit chain verification failed; service remains closed.")
        if not isinstance(journal_check, dict) or journal_check.get("valid") is not True:
            raise RuntimeError("Execution grant journal consistency failed; service remains closed.")
        return {
            "status": "READY",
            "execution_grants": grant_reconcile,
            "recovery_executions": recovery_reconcile,
            "ipc_audit_chain": audit_check,
            "execution_journal": journal_check,
            "security_event_ledger": event_check,
        }

    def handle(self, envelope: dict, *, now: int) -> dict:
        authenticated = self._authenticator.verify_and_consume(envelope, now=now)
        if not isinstance(authenticated, dict) or not isinstance(authenticated.get("principal"), str):
            raise PermissionError("Authenticated IPC principal is missing.")
        payload = authenticated.get("payload")
        if not isinstance(payload, dict) or set(payload) != self._PAYLOAD_FIELDS:
            raise PermissionError("Execution-authorized recovery IPC payload schema is invalid.")
        grant = payload["execution_grant"]
        request_payload = {key: payload[key] for key in self._PAYLOAD_FIELDS
                           if key != "execution_grant"}
        if request_payload["now"] != now:
            raise PermissionError("Recovery request clock does not match authenticated IPC time.")
        correlation_id = request_payload["correlation_id"]
        if not isinstance(correlation_id, str) or not correlation_id.strip() or len(correlation_id) > 128:
            raise PermissionError("Recovery correlation ID is invalid.")
        request = RecoveryExecutionRequest(
            authorization_id=request_payload["authorization_id"],
            bundle=request_payload["bundle"],
            idempotency_key=request_payload["idempotency_key"],
            now=request_payload["now"],
            attestation=request_payload["attestation"],
        )
        self._event_ledger.append(
            correlation_id=correlation_id, event_type="IPC_AUTHENTICATED",
            source="recovery-ipc-handler", occurred_at=now,
            payload={"principal": authenticated["principal"], "operation": self.OPERATION},
        )
        def execute_recovery(*, payload):
            self._event_ledger.append(
                correlation_id=correlation_id, event_type="GRANT_CONSUMED",
                source="execution-authority", occurred_at=now,
                payload={"operation": self.OPERATION, "requester": authenticated["principal"]},
            )
            self._event_ledger.append(
                correlation_id=correlation_id, event_type="RESTORE_STARTED",
                source="recovery-ipc-handler", occurred_at=now,
                payload={"authorization_id": request.authorization_id},
            )
            try:
                result = self._facade.execute(request)
            except Exception as error:
                self._event_ledger.append(
                    correlation_id=correlation_id, event_type="RESTORE_FAILED",
                    source="recovery-ipc-handler", occurred_at=now,
                    payload={"error_type": type(error).__name__},
                )
                raise
            self._event_ledger.append(
                correlation_id=correlation_id, event_type="RESTORE_COMPLETED",
                source="recovery-ipc-handler", occurred_at=now,
                payload={"authorization_id": request.authorization_id},
            )
            return result
        outcome = self._execution_authority.execute(
            grant=grant,
            operation=self.OPERATION,
            payload=request_payload,
            authenticated_requester_id=authenticated["principal"],
            now=now,
            executor=execute_recovery,
        )
        if not isinstance(outcome, dict) or not isinstance(outcome.get("receipt"), dict):
            raise RuntimeError("Execution authority returned an invalid completion receipt.")
        return {
            "status": "accepted" if outcome.get("status") == "SUCCEEDED" else "failed",
            "principal": authenticated["principal"],
            "result": outcome.get("result"),
            "receipt": outcome["receipt"],
        }


class SignedRecoverySecurityAuditReport:
    """Create signed, correlation-bound reports from configured audit verifiers.

    The report attests to verification evidence returned by the configured
    sources at generation time; it is not a substitute for retaining source
    events or independently observing external restore targets.
    """
    def __init__(self, *, audit_verifier: UnifiedAuditTrustVerifier,
                 signing_key: Ed25519PrivateKey, trusted_public_key: bytes,
                 key_id: str, key_version: int = 1):
        if not isinstance(audit_verifier, UnifiedAuditTrustVerifier):
            raise TypeError("Unified audit verifier is required.")
        if not isinstance(signing_key, Ed25519PrivateKey):
            raise TypeError("Audit report signer must be Ed25519.")
        if not isinstance(trusted_public_key, bytes) or len(trusted_public_key) != 32:
            raise ValueError("Audit report trusted public key must be 32 bytes.")
        derived = signing_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
        )
        if derived != trusted_public_key:
            raise ValueError("Audit report signer does not match trusted public key.")
        if not isinstance(key_id, str) or not key_id.strip() or len(key_id) > 128:
            raise ValueError("Audit report key ID is invalid.")
        if isinstance(key_version, bool) or not isinstance(key_version, int) or key_version < 1:
            raise ValueError("Audit report key version is invalid.")
        self._audit_verifier = audit_verifier
        self._signing_key = signing_key
        self._trusted_public_key = Ed25519PublicKey.from_public_bytes(trusted_public_key)
        self._key_id = key_id
        self._key_version = key_version

    def create_report(self, *, now: int, correlation_id: str) -> dict:
        if isinstance(now, bool) or not isinstance(now, int) or now < 0:
            raise ValueError("Audit report generation time is invalid.")
        if (not isinstance(correlation_id, str) or not correlation_id.strip()
                or len(correlation_id) > 128):
            raise ValueError("Audit report correlation ID is invalid.")
        verification = self._audit_verifier.verify()
        body = {
            "schema_version": 1,
            "report_id": secrets.token_hex(16),
            "generated_at": now,
            "correlation_id": correlation_id,
            "status": "VERIFIED",
            "verified_sources": verification["verified_sources"],
            "evidence": verification["evidence"],
            "key_id": self._key_id,
            "key_version": self._key_version,
        }
        digest = hashlib.sha256(_canonical(body)).hexdigest()
        signed_payload = {"report": body, "report_sha256": digest}
        signature = base64.b64encode(
            self._signing_key.sign(_canonical(signed_payload))
        ).decode("ascii")
        return {**signed_payload, "signature": signature}

    @staticmethod
    def verify_report(report: dict, *, trusted_public_key: bytes) -> bool:
        if (not isinstance(report, dict) or not isinstance(trusted_public_key, bytes)
                or len(trusted_public_key) != 32):
            return False
        body = report.get("report")
        digest = report.get("report_sha256")
        signature = report.get("signature")
        if (not isinstance(body, dict) or not isinstance(digest, str)
                or not isinstance(signature, str) or body.get("status") != "VERIFIED"):
            return False
        calculated = hashlib.sha256(_canonical(body)).hexdigest()
        if calculated != digest:
            return False
        try:
            Ed25519PublicKey.from_public_bytes(trusted_public_key).verify(
                base64.b64decode(signature, validate=True),
                _canonical({"report": body, "report_sha256": digest}),
            )
        except (ValueError, InvalidSignature):
            return False
        return True



class SecurityEventCorrelationLedger:
    """Append-only, per-operation hash chains for security event correlation.

    Event payloads are represented by canonical SHA-256 digests; sensitive
    payload contents are deliberately not copied into this audit ledger.
    """
    _GENESIS = "0" * 64

    def __init__(self, *, database: str | Path):
        self._database = str(database)
        Path(self._database).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._database, timeout=10.0) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS security_correlated_events (
                    correlation_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL CHECK(sequence >= 1),
                    event_id TEXT NOT NULL UNIQUE,
                    event_type TEXT NOT NULL,
                    source TEXT NOT NULL,
                    occurred_at INTEGER NOT NULL,
                    payload_sha256 TEXT NOT NULL,
                    previous_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL,
                    PRIMARY KEY(correlation_id, sequence)
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_security_events_correlation_time
                ON security_correlated_events(correlation_id, occurred_at)
            """)

    @staticmethod
    def _required_text(value, field: str, maximum: int = 128) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > maximum:
            raise ValueError(f"Security event {field} is invalid.")
        return value

    def append(self, *, correlation_id: str, event_type: str, source: str,
               occurred_at: int, payload: dict, event_id: str | None = None) -> dict:
        correlation_id = self._required_text(correlation_id, "correlation ID")
        event_type = self._required_text(event_type, "event type", 64)
        source = self._required_text(source, "source", 128)
        if (isinstance(occurred_at, bool) or not isinstance(occurred_at, int)
                or occurred_at < 0):
            raise ValueError("Security event timestamp is invalid.")
        if not isinstance(payload, dict):
            raise ValueError("Security event payload must be a dictionary.")
        event_id = event_id or secrets.token_hex(16)
        event_id = self._required_text(event_id, "event ID", 128)
        payload_sha256 = hashlib.sha256(_canonical(payload)).hexdigest()
        with sqlite3.connect(self._database, timeout=10.0) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                """SELECT correlation_id,event_type,source,occurred_at,payload_sha256,
                          sequence,event_hash
                   FROM security_correlated_events WHERE event_id=?""", (event_id,),
            ).fetchone()
            if existing is not None:
                if existing[:5] != (correlation_id, event_type, source, occurred_at, payload_sha256):
                    raise PermissionError("Security event ID was reused with different content.")
                return {"event_id": event_id, "correlation_id": correlation_id,
                        "sequence": existing[5], "event_hash": existing[6],
                        "idempotent_replay": True}
            previous = db.execute(
                """SELECT sequence,occurred_at,event_hash
                   FROM security_correlated_events WHERE correlation_id=?
                   ORDER BY sequence DESC LIMIT 1""", (correlation_id,),
            ).fetchone()
            sequence = previous[0] + 1 if previous else 1
            previous_hash = previous[2] if previous else self._GENESIS
            if previous is not None and occurred_at < previous[1]:
                raise PermissionError("Security event timestamp regressed within correlation.")
            event = {
                "correlation_id": correlation_id, "sequence": sequence,
                "event_id": event_id, "event_type": event_type, "source": source,
                "occurred_at": occurred_at, "payload_sha256": payload_sha256,
                "previous_hash": previous_hash,
            }
            event_hash = hashlib.sha256(_canonical(event)).hexdigest()
            db.execute(
                """INSERT INTO security_correlated_events
                   (correlation_id,sequence,event_id,event_type,source,occurred_at,
                    payload_sha256,previous_hash,event_hash)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (correlation_id, sequence, event_id, event_type, source, occurred_at,
                 payload_sha256, previous_hash, event_hash),
            )
        return {"event_id": event_id, "correlation_id": correlation_id,
                "sequence": sequence, "event_hash": event_hash,
                "idempotent_replay": False}

    def verify(self, *, correlation_id: str | None = None) -> dict:
        if correlation_id is not None:
            correlation_id = self._required_text(correlation_id, "correlation ID")
        with sqlite3.connect(self._database, timeout=10.0) as db:
            if correlation_id is None:
                rows = db.execute(
                    """SELECT correlation_id,sequence,event_id,event_type,source,
                              occurred_at,payload_sha256,previous_hash,event_hash
                       FROM security_correlated_events
                       ORDER BY correlation_id,sequence"""
                ).fetchall()
            else:
                rows = db.execute(
                    """SELECT correlation_id,sequence,event_id,event_type,source,
                              occurred_at,payload_sha256,previous_hash,event_hash
                       FROM security_correlated_events WHERE correlation_id=?
                       ORDER BY sequence""", (correlation_id,),
                ).fetchall()
        heads = {}
        expected_sequences = {}
        failures = []
        for row in rows:
            (cid, sequence, event_id, event_type, source, occurred_at,
             payload_sha256, stored_previous, stored_hash) = row
            expected_sequence = expected_sequences.get(cid, 1)
            previous_hash = heads.get(cid, self._GENESIS)
            event = {
                "correlation_id": cid, "sequence": sequence,
                "event_id": event_id, "event_type": event_type, "source": source,
                "occurred_at": occurred_at, "payload_sha256": payload_sha256,
                "previous_hash": previous_hash,
            }
            calculated = hashlib.sha256(_canonical(event)).hexdigest()
            if (sequence != expected_sequence or stored_previous != previous_hash
                    or stored_hash != calculated):
                failures.append({"correlation_id": cid, "sequence": sequence,
                                 "reason": "EVENT_CHAIN_INTEGRITY_FAILURE"})
                continue
            heads[cid] = stored_hash
            expected_sequences[cid] = expected_sequence + 1
        return {"valid": not failures, "verified_events": sum(expected_sequences.values()) - len(expected_sequences),
                "correlations": len(heads), "heads": heads, "failures": failures}

    def events(self, *, correlation_id: str) -> list[dict]:
        correlation_id = self._required_text(correlation_id, "correlation ID")
        with sqlite3.connect(self._database, timeout=10.0) as db:
            rows = db.execute(
                """SELECT sequence,event_id,event_type,source,occurred_at,
                          payload_sha256,previous_hash,event_hash
                   FROM security_correlated_events WHERE correlation_id=?
                   ORDER BY sequence""", (correlation_id,),
            ).fetchall()
        return [{
            "sequence": row[0], "event_id": row[1], "event_type": row[2],
            "source": row[3], "occurred_at": row[4], "payload_sha256": row[5],
            "previous_hash": row[6], "event_hash": row[7],
        } for row in rows]




class ExternalRecoveryEvidenceAdapter:
    """Obtain independently authenticated, read-only recovery evidence.

    The deployment supplies a target-status transport and a cryptographic
    receipt verifier. This adapter never invokes restore or retries execution.
    """
    _RECEIPT_FIELDS = {
        "schema_version", "target_id", "idempotency_key", "grant_id",
        "operation", "requester_id", "payload_sha256", "outcome",
        "observed_at", "result_sha256", "key_id", "key_version", "signature",
    }

    def __init__(self, *, query_status, verify_receipt, trusted_target_ids):
        if not callable(query_status) or not callable(verify_receipt):
            raise TypeError("Authenticated status query and receipt verifier are required.")
        if (not isinstance(trusted_target_ids, (set, frozenset, tuple, list))
                or not trusted_target_ids
                or any(not isinstance(x, str) or not x.strip() for x in trusted_target_ids)):
            raise ValueError("An explicit trusted recovery target allowlist is required.")
        self._query_status = query_status
        self._verify_receipt = verify_receipt
        self._trusted_target_ids = frozenset(trusted_target_ids)

    def observe(self, *, intent: dict, target_id: str, idempotency_key: str, now: int) -> dict:
        """Query target status and return verified evidence; never mutate target state."""
        required_intent = {"grant_id", "operation", "requester_id", "payload_sha256", "correlation_id"}
        if not isinstance(intent, dict) or not required_intent.issubset(intent):
            raise ValueError("A complete durable execution intent is required.")
        if target_id not in self._trusted_target_ids:
            raise PermissionError("Recovery target is not in the trusted allowlist.")
        expected_idempotency_key = intent.get("idempotency_key", intent["grant_id"])
        if (not isinstance(idempotency_key, str) or not idempotency_key.strip()
                or idempotency_key != expected_idempotency_key
                or isinstance(now, bool) or not isinstance(now, int) or now < 0):
            raise ValueError("Idempotency key must match the durable execution intent.")
        receipt = self._query_status(
            target_id=target_id, idempotency_key=idempotency_key,
            grant_id=intent["grant_id"],
        )
        if not isinstance(receipt, dict) or set(receipt) != self._RECEIPT_FIELDS:
            raise PermissionError("External target returned an invalid receipt schema.")
        if self._verify_receipt(receipt, target_id=target_id) is not True:
            raise PermissionError("External recovery receipt signature or target identity is invalid.")
        expected = {
            "schema_version": 1, "target_id": target_id,
            "idempotency_key": idempotency_key, "grant_id": intent["grant_id"],
            "operation": intent["operation"], "requester_id": intent["requester_id"],
            "payload_sha256": intent["payload_sha256"],
        }
        if any(receipt.get(key) != value for key, value in expected.items()):
            raise PermissionError("External receipt does not bind the exact recovery intent.")
        observed_at = receipt.get("observed_at")
        if (isinstance(observed_at, bool) or not isinstance(observed_at, int)
                or observed_at < 0 or observed_at > now):
            raise PermissionError("External receipt observation time is invalid or in the future.")
        if receipt.get("outcome") not in ("EXECUTED", "NOT_EXECUTED"):
            raise PermissionError("External target outcome is ambiguous; quarantine is required.")
        result_digest = receipt.get("result_sha256")
        if (receipt["outcome"] == "EXECUTED"
                and (not isinstance(result_digest, str) or len(result_digest) != 64)):
            raise PermissionError("Executed receipt must include a result digest.")
        if receipt["outcome"] == "NOT_EXECUTED" and result_digest is not None:
            raise PermissionError("Not-executed receipt must not claim a result digest.")
        return {
            "verified": True, "target_id": target_id,
            "receipt": receipt,
            "receipt_sha256": hashlib.sha256(_canonical(receipt)).hexdigest(),
            "automatic_retry": False,
        }

    def reconcile(
        self, *, authority, grant_id: str, target_id: str,
        operator_approval: dict, dual_control_verifier, now: int,
    ) -> dict:
        """Observe a quarantined grant and pass verified evidence to its authority."""
        if not hasattr(authority, "get_outbox_state") or not hasattr(
            authority, "reconcile_quarantined_execution"
        ):
            raise TypeError("A compatible privileged execution authority is required.")
        outbox = authority.get_outbox_state(grant_id)
        if outbox is None or outbox.get("state") != "QUARANTINED":
            raise PermissionError("Only an existing quarantined outbox item can be reconciled.")
        intent = outbox.get("intent")
        if not isinstance(intent, dict):
            raise PermissionError("Durable execution intent is unavailable.")
        # The grant ID is the default durable idempotency key unless the intent
        # explicitly carries a deployment-defined key.
        idempotency_key = intent.get("idempotency_key", grant_id)
        evidence = self.observe(
            intent=intent, target_id=target_id,
            idempotency_key=idempotency_key, now=now,
        )
        result = authority.reconcile_quarantined_execution(
            grant_id=grant_id, external_receipt=evidence["receipt"],
            operator_approval=operator_approval,
            external_receipt_verifier=lambda receipt: (
                self._verify_receipt(receipt, target_id=target_id) is True
            ),
            dual_control_verifier=dual_control_verifier, now=now,
        )
        return {**result, "target_id": target_id,
                "evidence_sha256": evidence["receipt_sha256"]}
