"""Durable, atomic replay protection for authenticated Agent messages.

Callers must verify the Ed25519 signature and sender/recipient binding before
recording acceptance. This ledger prevents repeated acceptance within its
database; it is not a distributed consensus service.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .agent_message_envelope import AgentMessageEnvelope


class MessageReplayError(PermissionError):
    """Raised when a message ID has already been accepted."""


class MessageIdentityConflict(MessageReplayError):
    """Raised when a previously accepted ID is presented with different bytes."""


def _canonical_digest(envelope: AgentMessageEnvelope) -> str:
    try:
        body = json.dumps(
            envelope.to_dict(), sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as error:
        raise ValueError("message cannot be canonically serialized") from error
    return hashlib.sha256(body).hexdigest()


class SQLiteMessageReceiptLedger:
    """Single-database atomic acceptance ledger keyed by message_id."""

    def __init__(self, *, database: str | Path):
        self.database = str(database)
        Path(self.database).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS accepted_agent_messages (
                    message_id TEXT PRIMARY KEY,
                    sender_agent TEXT NOT NULL,
                    recipient_agent TEXT NOT NULL,
                    orchestration_id TEXT NOT NULL,
                    payload_digest TEXT NOT NULL,
                    accepted_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_accepted_agent_messages_time
                ON accepted_agent_messages(accepted_at)
            """)

    def _connect(self):
        db = sqlite3.connect(self.database, timeout=10.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        return db

    def accept(self, envelope: AgentMessageEnvelope) -> str:
        """Atomically record first acceptance; reject every subsequent replay."""
        if not isinstance(envelope, AgentMessageEnvelope):
            raise TypeError("envelope must be an AgentMessageEnvelope")
        digest = _canonical_digest(envelope)
        accepted_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(
                    "INSERT INTO accepted_agent_messages "
                    "(message_id,sender_agent,recipient_agent,orchestration_id,payload_digest,accepted_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (
                        envelope.message_id, envelope.sender_agent,
                        envelope.recipient_agent, envelope.orchestration_id,
                        digest, accepted_at,
                    ),
                )
            except sqlite3.IntegrityError:
                existing = db.execute(
                    "SELECT payload_digest FROM accepted_agent_messages WHERE message_id=?",
                    (envelope.message_id,),
                ).fetchone()
                db.execute("ROLLBACK")
                if existing is not None and existing["payload_digest"] != digest:
                    raise MessageIdentityConflict(
                        "message_id was previously accepted with different content"
                    ) from None
                raise MessageReplayError("message_id has already been accepted") from None
            db.execute("COMMIT")
        return accepted_at

    def was_accepted(self, message_id: str) -> bool:
        if type(message_id) is not str or not message_id or message_id != message_id.strip():
            raise ValueError("message_id must be a canonical non-empty string")
        with self._connect() as db:
            row = db.execute(
                "SELECT 1 FROM accepted_agent_messages WHERE message_id=?",
                (message_id,),
            ).fetchone()
        return row is not None

    def get_receipt(self, message_id: str) -> dict[str, Any] | None:
        if type(message_id) is not str or not message_id or message_id != message_id.strip():
            raise ValueError("message_id must be a canonical non-empty string")
        with self._connect() as db:
            row = db.execute(
                "SELECT message_id,sender_agent,recipient_agent,orchestration_id,"
                "payload_digest,accepted_at FROM accepted_agent_messages WHERE message_id=?",
                (message_id,),
            ).fetchone()
        return dict(row) if row is not None else None
