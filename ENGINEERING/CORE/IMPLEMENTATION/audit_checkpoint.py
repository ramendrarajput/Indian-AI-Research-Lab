"""External checkpoint publisher for the delegation audit hash chain.

The checkpoint store is an injected trust boundary. This module deliberately
ships no local-file or same-database store, because that would not provide
independent anchoring against a database rewrite.
"""
from __future__ import annotations

import json
from typing import Any, Mapping, Protocol


class AuditAnchorError(RuntimeError):
    """Base class for checkpoint publication and verification errors."""


class AuditAnchorRollbackError(AuditAnchorError):
    """The local audit journal is older than, or conflicts with, its anchor."""


class AuditAnchorConflictError(AuditAnchorError):
    """The external store changed concurrently or rejected compare-and-set."""


class AuditCheckpointStore(Protocol):
    """Trusted external store contract.

    Implementations MUST atomically compare the current head digest with
    expected_head_digest and write the new checkpoint only on a match.
    They MUST enforce monotonic event_count and retain a durable versioned
    checkpoint independently of the delegation SQLite database.
    """

    def read_checkpoint(self) -> Mapping[str, Any] | None:
        ...

    def compare_and_set(
        self, *, expected_head_digest: str | None,
        checkpoint: Mapping[str, Any],
    ) -> bool:
        ...


class DelegationAuditAnchor:
    """Publish verified registry heads to an independently trusted store."""

    def __init__(self, *, registry: Any, store: AuditCheckpointStore) -> None:
        if registry is None or not callable(getattr(registry, "audit_events", None)):
            raise TypeError("registry must provide audit_events()")
        if not callable(getattr(registry, "audit_head", None)):
            raise TypeError("registry must provide audit_head()")
        if store is None or not callable(getattr(store, "read_checkpoint", None)):
            raise TypeError("store must provide read_checkpoint()")
        if not callable(getattr(store, "compare_and_set", None)):
            raise TypeError("store must provide compare_and_set()")
        self._registry = registry
        self._store = store

    @staticmethod
    def _validate_checkpoint(value: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(value, Mapping):
            raise AuditAnchorError("external checkpoint is not an object")
        version = value.get("format_version")
        count = value.get("event_count")
        last_id = value.get("last_event_id")
        digest = value.get("head_digest")
        if version != 1:
            raise AuditAnchorError("unsupported external checkpoint version")
        if (not isinstance(count, int) or isinstance(count, bool) or count < 0
                or not isinstance(last_id, int) or isinstance(last_id, bool)
                or last_id < 0 or last_id != count):
            raise AuditAnchorError("external checkpoint counters are invalid")
        if (not isinstance(digest, str) or len(digest) != 64
                or any(ch not in "0123456789abcdef" for ch in digest)):
            raise AuditAnchorError("external checkpoint digest is invalid")
        return {
            "format_version": version,
            "event_count": count,
            "last_event_id": last_id,
            "head_digest": digest,
        }

    def publish(self) -> dict[str, Any]:
        """Verify the local chain, then atomically advance its external anchor."""
        events = self._registry.audit_events()
        head = self._registry.audit_head()
        if not isinstance(events, (list, tuple)):
            raise AuditAnchorError("registry returned an invalid audit event collection")
        count = len(events)
        last_id = int(events[-1]["event_id"]) if events else 0
        if last_id != count:
            raise AuditAnchorError("local audit event sequence is not contiguous")
        candidate = self._validate_checkpoint({
            "format_version": 1,
            "event_count": count,
            "last_event_id": last_id,
            "head_digest": head,
        })
        current_raw = self._store.read_checkpoint()
        expected = None
        if current_raw is not None:
            current = self._validate_checkpoint(current_raw)
            if count < current["event_count"]:
                raise AuditAnchorRollbackError(
                    "local audit journal is behind its external checkpoint"
                )
            if count == current["event_count"]:
                if candidate["head_digest"] != current["head_digest"]:
                    raise AuditAnchorRollbackError(
                        "local audit head conflicts with the external checkpoint"
                    )
                return {"status": "ALREADY_CURRENT", **candidate}
            expected = current["head_digest"]
        if not self._store.compare_and_set(
            expected_head_digest=expected, checkpoint=candidate
        ):
            raise AuditAnchorConflictError("external checkpoint compare-and-set failed")
        return {"status": "PUBLISHED", **candidate}



class PostgreSQLAuditCheckpointStore:
    """Independent PostgreSQL CAS store for delegation audit checkpoints.

    The table is provisioned out-of-band using
    migrations/001_create_delegation_audit_checkpoints.sql. The connection
    factory must connect to a separately administered trust domain.
    """

    def __init__(self, *, connection_factory, table_name: str = "brahma_delegation_audit_checkpoints") -> None:
        if not callable(connection_factory):
            raise TypeError("connection_factory must be callable")
        if not isinstance(table_name, str) or not table_name.isidentifier():
            raise ValueError("table_name must be a simple SQL identifier")
        self._connect = connection_factory
        self._table = table_name

    @staticmethod
    def _validated(checkpoint: Mapping[str, Any]) -> dict[str, Any]:
        return DelegationAuditAnchor._validate_checkpoint(checkpoint)

    def read_checkpoint(self) -> dict[str, Any] | None:
        connection = self._connect()
        try:
            cursor = connection.cursor()
            cursor.execute(
                f"SELECT checkpoint_json FROM {self._table} WHERE singleton=1"
            )
            row = cursor.fetchone()
            connection.commit()
            if row is None:
                return None
            value = row[0]
            result = json.loads(value) if isinstance(value, str) else dict(value)
            return self._validated(result)
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def compare_and_set(
        self, *, expected_head_digest: str | None,
        checkpoint: Mapping[str, Any],
    ) -> bool:
        candidate = self._validated(checkpoint)
        encoded = json.dumps(candidate, sort_keys=True, separators=(",", ":"))
        connection = self._connect()
        try:
            cursor = connection.cursor()
            if expected_head_digest is None:
                cursor.execute(
                    f"INSERT INTO {self._table} "
                    "(singleton,format_version,event_count,last_event_id,head_digest,checkpoint_json) "
                    "VALUES (1,%s,%s,%s,%s,%s) ON CONFLICT (singleton) DO NOTHING "
                    "RETURNING singleton",
                    (candidate["format_version"], candidate["event_count"],
                     candidate["last_event_id"], candidate["head_digest"], encoded),
                )
            else:
                if (not isinstance(expected_head_digest, str)
                        or len(expected_head_digest) != 64
                        or any(ch not in "0123456789abcdef" for ch in expected_head_digest)):
                    raise ValueError("expected_head_digest is invalid")
                cursor.execute(
                    f"UPDATE {self._table} SET format_version=%s,event_count=%s,"
                    "last_event_id=%s,head_digest=%s,checkpoint_json=%s "
                    "WHERE singleton=1 AND head_digest=%s "
                    "AND event_count < %s AND head_digest <> %s "
                    "RETURNING singleton",
                    (candidate["format_version"], candidate["event_count"],
                     candidate["last_event_id"], candidate["head_digest"], encoded,
                     expected_head_digest, candidate["event_count"], candidate["head_digest"]),
                )
            accepted = cursor.fetchone() is not None
            connection.commit()
            return accepted
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
