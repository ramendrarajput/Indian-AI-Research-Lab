"""Signed external checkpoints for the durable Emergency Stop journal."""
from __future__ import annotations

from dataclasses import replace
import sqlite3
from pathlib import Path

from ENGINEERING.CORE.IMPLEMENTATION.runtime_session_registry import RuntimeAuditCheckpoint


def create_emergency_stop_checkpoint(
    *, store, signing_key, signing_key_id: str, signing_key_version: int,
    created_at: int, sequence_number: int = 1,
    previous_checkpoint_hash: str = "0" * 64,
) -> RuntimeAuditCheckpoint:
    """Sign a commitment to the current verified Emergency Stop journal prefix.

    The signing key must be deployment-owned and kept outside the SQLite store.
    Persist the returned checkpoint in an independently protected checkpoint
    store; keeping it only beside the journal does not prevent rollback.
    """
    if not callable(getattr(signing_key, "sign", None)):
        raise TypeError("signing_key must implement sign(payload).")
    events = store.events()  # also verifies the local hash chain
    chain_hash = events[-1]["digest"] if events else "0" * 64
    unsigned = RuntimeAuditCheckpoint(
        chain_id=0, chain_hash=chain_hash, event_count=len(events),
        created_at=created_at, signature=b"",
        sequence_number=sequence_number,
        previous_checkpoint_hash=previous_checkpoint_hash,
        signing_key_id=signing_key_id,
        signing_key_version=signing_key_version,
    )
    return replace(unsigned, signature=signing_key.sign(unsigned.canonical_bytes()))


def verify_emergency_stop_checkpoint(*, checkpoint: RuntimeAuditCheckpoint,
                                     key_registry) -> None:
    """Verify checkpoint authenticity and registered key lifecycle."""
    if not isinstance(checkpoint, RuntimeAuditCheckpoint):
        raise TypeError("checkpoint must be a RuntimeAuditCheckpoint.")
    if not callable(getattr(key_registry, "verify_checkpoint_signature", None)):
        raise TypeError("key_registry must verify checkpoint signatures.")
    key_registry.verify_checkpoint_signature(
        key_id=checkpoint.signing_key_id,
        version=checkpoint.signing_key_version,
        signed_at=checkpoint.created_at,
        payload=checkpoint.canonical_bytes(),
        signature=checkpoint.signature,
    )



class SQLiteRuntimeAuditCheckpointStore:
    """Transactional monotonic checkpoint head stored separately from the journal.

    This detects accidental or application-level rollback while the checkpoint
    database remains intact. It is NOT a defense against an attacker able to
    roll back both database files or restore their filesystem snapshots; use a
    remote/WORM/TPM-backed monotonic anchor for that threat model.
    """

    def __init__(self, *, database: str | Path) -> None:
        self._database = str(database)
        Path(self._database).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS emergency_stop_checkpoints (
                    sequence_number INTEGER PRIMARY KEY,
                    checkpoint_hash TEXT NOT NULL UNIQUE,
                    previous_checkpoint_hash TEXT NOT NULL,
                    chain_id INTEGER NOT NULL,
                    chain_hash TEXT NOT NULL,
                    event_count INTEGER NOT NULL,
                    created_at INTEGER NOT NULL,
                    signature BLOB NOT NULL,
                    signing_key_id TEXT NOT NULL,
                    signing_key_version INTEGER NOT NULL
                )
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS emergency_stop_checkpoints_no_update
                BEFORE UPDATE ON emergency_stop_checkpoints BEGIN
                    SELECT RAISE(ABORT, 'audit checkpoints are immutable');
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS emergency_stop_checkpoints_no_delete
                BEFORE DELETE ON emergency_stop_checkpoints BEGIN
                    SELECT RAISE(ABORT, 'audit checkpoints are immutable');
                END
            """)

    def load_latest(self) -> RuntimeAuditCheckpoint | None:
        with self._connect() as db:
            row = db.execute("""
                SELECT sequence_number, previous_checkpoint_hash, chain_id,
                       chain_hash, event_count, created_at, signature,
                       signing_key_id, signing_key_version
                FROM emergency_stop_checkpoints
                ORDER BY sequence_number DESC LIMIT 1
            """).fetchone()
        if row is None:
            return None
        checkpoint = RuntimeAuditCheckpoint(
            sequence_number=row[0], previous_checkpoint_hash=row[1],
            chain_id=row[2], chain_hash=row[3], event_count=row[4],
            created_at=row[5], signature=bytes(row[6]),
            signing_key_id=row[7], signing_key_version=row[8],
        )
        checkpoint.canonical_bytes()
        return checkpoint

    def store_latest(self, checkpoint: RuntimeAuditCheckpoint) -> None:
        if not isinstance(checkpoint, RuntimeAuditCheckpoint):
            raise TypeError("checkpoint must be a RuntimeAuditCheckpoint.")
        checkpoint.canonical_bytes()
        checkpoint_hash = checkpoint.checkpoint_hash()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT sequence_number, checkpoint_hash, event_count
                FROM emergency_stop_checkpoints
                ORDER BY sequence_number DESC LIMIT 1
            """).fetchone()
            expected_sequence = 1 if row is None else row[0] + 1
            expected_previous = "0" * 64 if row is None else row[1]
            previous_count = 0 if row is None else row[2]
            if checkpoint.sequence_number != expected_sequence:
                raise ValueError("Checkpoint sequence is not the next monotonic value.")
            if checkpoint.previous_checkpoint_hash != expected_previous:
                raise ValueError("Checkpoint does not extend the latest trusted checkpoint.")
            if checkpoint.event_count < previous_count:
                raise ValueError("Checkpoint event count cannot move backwards.")
            db.execute("""
                INSERT INTO emergency_stop_checkpoints (
                    sequence_number, checkpoint_hash, previous_checkpoint_hash,
                    chain_id, chain_hash, event_count, created_at, signature,
                    signing_key_id, signing_key_version
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
            """, (
                checkpoint.sequence_number, checkpoint_hash,
                checkpoint.previous_checkpoint_hash, checkpoint.chain_id,
                checkpoint.chain_hash, checkpoint.event_count, checkpoint.created_at,
                checkpoint.signature, checkpoint.signing_key_id,
                checkpoint.signing_key_version,
            ))

    def verify_integrity(self) -> None:
        with self._connect() as db:
            quick = db.execute("PRAGMA quick_check").fetchall()
            rows = db.execute("""
                SELECT sequence_number, checkpoint_hash, previous_checkpoint_hash,
                       chain_id, chain_hash, event_count, created_at, signature,
                       signing_key_id, signing_key_version
                FROM emergency_stop_checkpoints ORDER BY sequence_number
            """).fetchall()
            triggers = {r[0] for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            )}
        if quick != [("ok",)]:
            raise RuntimeError("Checkpoint store SQLite integrity check failed.")
        if not {"emergency_stop_checkpoints_no_update",
                "emergency_stop_checkpoints_no_delete"} <= triggers:
            raise RuntimeError("Checkpoint store immutability triggers are missing.")
        previous_hash, previous_count = "0" * 64, 0
        for expected, row in enumerate(rows, start=1):
            checkpoint = RuntimeAuditCheckpoint(
                sequence_number=row[0], previous_checkpoint_hash=row[2],
                chain_id=row[3], chain_hash=row[4], event_count=row[5],
                created_at=row[6], signature=bytes(row[7]),
                signing_key_id=row[8], signing_key_version=row[9],
            )
            if (row[0] != expected or row[2] != previous_hash
                    or row[5] < previous_count
                    or checkpoint.checkpoint_hash() != row[1]):
                raise RuntimeError("Checkpoint store sequence or hash chain is invalid.")
            previous_hash, previous_count = row[1], row[5]

    def _connect(self):
        db = sqlite3.connect(self._database, timeout=10.0)
        db.execute("PRAGMA foreign_keys=ON")
        return db


def accept_emergency_stop_checkpoint(
    *, checkpoint: RuntimeAuditCheckpoint, journal_store,
    key_registry, checkpoint_store: "SQLiteRuntimeAuditCheckpointStore",
) -> None:
    """Verify signature and journal-prefix consistency before persisting a checkpoint.

    The checkpoint database must be independently protected from the journal.
    This function does not claim protection if an attacker can roll back both
    local databases; a remote monotonic anchor is required for that threat.
    """
    verify_emergency_stop_checkpoint(
        checkpoint=checkpoint, key_registry=key_registry,
    )
    checkpoint_store.verify_integrity()
    events = journal_store.events()
    if checkpoint.event_count > len(events):
        raise ValueError("Checkpoint is ahead of the available Emergency Stop journal.")
    expected_hash = (
        events[checkpoint.event_count - 1]["digest"]
        if checkpoint.event_count else "0" * 64
    )
    if checkpoint.chain_hash != expected_hash:
        raise ValueError("Checkpoint does not match the Emergency Stop journal prefix.")
    checkpoint_store.store_latest(checkpoint)


def verify_current_emergency_stop_checkpoint(
    *, journal_store, checkpoint_store: "SQLiteRuntimeAuditCheckpointStore",
    key_registry,
) -> RuntimeAuditCheckpoint:
    """Require a valid signed checkpoint covering the complete current journal."""
    checkpoint_store.verify_integrity()
    checkpoint = checkpoint_store.load_latest()
    if checkpoint is None:
        raise ValueError("No trusted Emergency Stop checkpoint is available.")
    verify_emergency_stop_checkpoint(checkpoint=checkpoint, key_registry=key_registry)
    events = journal_store.events()
    expected_hash = events[-1]["digest"] if events else "0" * 64
    if checkpoint.event_count != len(events) or checkpoint.chain_hash != expected_hash:
        raise ValueError("Emergency Stop checkpoint is stale or does not match the current journal.")
    return checkpoint
