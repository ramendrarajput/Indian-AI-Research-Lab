"""Append-only, hash-chained history for scientific model validation reports.

This store records completed validation reports as immutable snapshots. It is
separate from Knowledge Graph evidence and from SAEL access-decision auditing.
A hash chain detects modification/deletion within the retained database, but
does not protect against a privileged operator rewriting the entire database;
production deployments should anchor verified head hashes externally.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping


def _canonical(value: Any) -> str:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("report must be finite JSON-serializable data") from exc


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class SQLiteScientificValidationHistory:
    """Durable append-only report snapshots with a per-model hash chain."""

    def __init__(self, database: str | Path) -> None:
        self.database = str(database)
        with self._connect() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS scientific_validation_events (
                    event_id TEXT PRIMARY KEY,
                    model_id TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    report_json TEXT NOT NULL,
                    report_sha256 TEXT NOT NULL,
                    previous_event_hash TEXT,
                    event_hash TEXT NOT NULL UNIQUE
                );
                CREATE INDEX IF NOT EXISTS idx_scientific_validation_model
                    ON scientific_validation_events(model_id, recorded_at, event_id);
                CREATE TRIGGER IF NOT EXISTS trg_scientific_validation_no_update
                BEFORE UPDATE ON scientific_validation_events
                BEGIN SELECT RAISE(ABORT, 'validation events are append-only'); END;
                CREATE TRIGGER IF NOT EXISTS trg_scientific_validation_no_delete
                BEFORE DELETE ON scientific_validation_events
                BEGIN SELECT RAISE(ABORT, 'validation events are append-only'); END;
            """)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=10.0)
        connection.execute("PRAGMA busy_timeout = 10000")
        return connection

    @staticmethod
    def _event_hash(event_id: str, model_id: str, recorded_at: str,
                    status: str, report_sha256: str,
                    previous_event_hash: str | None) -> str:
        payload = {
            "event_id": event_id, "model_id": model_id,
            "recorded_at": recorded_at, "status": status,
            "report_sha256": report_sha256,
            "previous_event_hash": previous_event_hash,
        }
        return _sha256(_canonical(payload))

    def append_report(self, report: Mapping[str, Any], *,
                      event_id: str, recorded_at: datetime | None = None) -> dict[str, Any]:
        if not isinstance(report, Mapping):
            raise TypeError("report must be a mapping")
        model_id, status = report.get("model_id"), report.get("status")
        if not isinstance(model_id, str) or not model_id.strip():
            raise ValueError("report.model_id must be a non-empty string")
        if not isinstance(status, str) or not status.strip():
            raise ValueError("report.status must be a non-empty string")
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("event_id must be a non-empty string")
        if recorded_at is None:
            recorded_at = datetime.now(timezone.utc)
        if not isinstance(recorded_at, datetime) or recorded_at.tzinfo is None:
            raise ValueError("recorded_at must be timezone-aware")
        timestamp = recorded_at.astimezone(timezone.utc).isoformat()
        report_json = _canonical(dict(report))
        report_digest = _sha256(report_json)
        model_id, status, event_id = model_id.strip(), status.strip(), event_id.strip()

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                """SELECT model_id, recorded_at, status, report_sha256,
                          previous_event_hash, event_hash
                   FROM scientific_validation_events WHERE event_id=?""",
                (event_id,),
            ).fetchone()
            if existing:
                expected = (model_id, status, report_digest)
                if (existing[0], existing[2], existing[3]) != expected:
                    raise ValueError("event_id already exists with different report content")
                # Idempotent retry: preserve the first committed timestamp and chain link.
                return self._row_event(connection, event_id)

            previous = connection.execute(
                """SELECT event_hash FROM scientific_validation_events
                   WHERE model_id=? ORDER BY rowid DESC LIMIT 1""",
                (model_id,),
            ).fetchone()
            previous_hash = previous[0] if previous else None
            digest = self._event_hash(
                event_id, model_id, timestamp, status, report_digest, previous_hash
            )
            connection.execute(
                """INSERT INTO scientific_validation_events
                   (event_id, model_id, recorded_at, status, report_json,
                    report_sha256, previous_event_hash, event_hash)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (event_id, model_id, timestamp, status, report_json,
                 report_digest, previous_hash, digest),
            )
        return self.get_event(event_id)

    @staticmethod
    def _row_event(connection: sqlite3.Connection, event_id: str) -> dict[str, Any]:
        row = connection.execute(
            """SELECT event_id, model_id, recorded_at, status, report_json,
                      report_sha256, previous_event_hash, event_hash
               FROM scientific_validation_events WHERE event_id=?""",
            (event_id,),
        ).fetchone()
        if row is None:
            raise KeyError(event_id)
        return {
            "event_id": row[0], "model_id": row[1], "recorded_at": row[2],
            "status": row[3], "report": json.loads(row[4]),
            "report_sha256": row[5], "previous_event_hash": row[6],
            "event_hash": row[7],
        }

    def get_event(self, event_id: str) -> dict[str, Any]:
        with self._connect() as connection:
            return self._row_event(connection, event_id)

    def list_events(self, model_id: str) -> list[dict[str, Any]]:
        if not isinstance(model_id, str) or not model_id.strip():
            raise ValueError("model_id must be a non-empty string")
        with self._connect() as connection:
            ids = connection.execute(
                """SELECT event_id FROM scientific_validation_events
                   WHERE model_id=? ORDER BY rowid""", (model_id.strip(),)
            ).fetchall()
            return [self._row_event(connection, row[0]) for row in ids]

    def verify_chain(self, model_id: str) -> dict[str, Any]:
        events = self.list_events(model_id)
        previous_hash = None
        for index, event in enumerate(events):
            canonical_report = _canonical(event["report"])
            report_digest = _sha256(canonical_report)
            expected_event_hash = self._event_hash(
                event["event_id"], event["model_id"], event["recorded_at"],
                event["status"], report_digest, previous_hash,
            )
            if event["report_sha256"] != report_digest:
                return {"valid": False, "checked_events": index + 1,
                        "failed_event_id": event["event_id"], "reason": "report_digest_mismatch"}
            if event["previous_event_hash"] != previous_hash:
                return {"valid": False, "checked_events": index + 1,
                        "failed_event_id": event["event_id"], "reason": "chain_link_mismatch"}
            if event["event_hash"] != expected_event_hash:
                return {"valid": False, "checked_events": index + 1,
                        "failed_event_id": event["event_id"], "reason": "event_hash_mismatch"}
            previous_hash = event["event_hash"]
        return {"valid": True, "checked_events": len(events),
                "head_hash": previous_hash, "failed_event_id": None, "reason": None}
