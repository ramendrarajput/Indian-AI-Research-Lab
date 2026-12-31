"""Durable, tamper-evident Emergency Stop state for BRAHMA Runtime."""
from __future__ import annotations
import hashlib
import json
import sqlite3
from pathlib import Path
from threading import RLock

class DurableEmergencyStopError(PermissionError):
    """Raised when durable stop state is unavailable or inconsistent."""

class SQLiteEmergencyStopStore:
    """Persist stop state and a hash-chained event journal.

    The digest chain detects accidental/unsophisticated tampering; it is not a
    keyed signature or protection against an attacker who can rewrite the DB
    and recompute the entire chain. Protect the database with OS permissions
    and an external signing/backup control plane.
    """
    def __init__(self, *, database: str | Path):
        self.database = str(database)
        Path(self.database).parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS emergency_stop_state (
                scope TEXT PRIMARY KEY, stopped INTEGER NOT NULL CHECK(stopped IN (0,1)),
                reason TEXT NOT NULL, version INTEGER NOT NULL)""")
            existed = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='emergency_stop_events'").fetchone()
            db.execute("""CREATE TABLE IF NOT EXISTS emergency_stop_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL,
                action TEXT NOT NULL CHECK(action IN ('STOP','RESUME')),
                reason TEXT NOT NULL, previous_digest TEXT NOT NULL, digest TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS pending_budget_revocations (
                grant_id TEXT PRIMARY KEY, requested_by_scope TEXT NOT NULL,
                reason TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('pending','completed')),
                attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '')""")
            db.execute("""CREATE TABLE IF NOT EXISTS dispatch_leases (
                execution_id TEXT PRIMARY KEY, scopes_json TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('active','returned','uncertain')),
                admitted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                finished_at TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS dispatch_reconciliation (
                execution_id TEXT PRIMARY KEY, outcome TEXT NOT NULL
                    CHECK(outcome IN ('completed','not_executed','unknown')),
                evidence_ref TEXT NOT NULL, reconciled_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
            db.execute("""CREATE TABLE IF NOT EXISTS dispatch_idempotency (
                provider TEXT NOT NULL, idempotency_key TEXT NOT NULL,
                execution_id TEXT NOT NULL UNIQUE, payload_digest TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(provider, idempotency_key))""")
            # Event digests are finalized with one UPDATE inside the same
            # transaction that inserted the event. Permit that one-time
            # blank-to-digest transition, but reject every later mutation.
            db.execute("DROP TRIGGER IF EXISTS emergency_stop_events_no_update")
            db.execute("""CREATE TRIGGER emergency_stop_events_no_update
                BEFORE UPDATE ON emergency_stop_events
                WHEN OLD.digest <> ''
                  OR NEW.event_id <> OLD.event_id
                  OR NEW.scope <> OLD.scope
                  OR NEW.action <> OLD.action
                  OR NEW.reason <> OLD.reason
                  OR NEW.previous_digest <> OLD.previous_digest
                  OR NEW.digest = ''
                  OR length(NEW.digest) <> 64
                BEGIN
                    SELECT RAISE(ABORT, 'emergency stop journal is append-only');
                END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS emergency_stop_events_no_delete
                BEFORE DELETE ON emergency_stop_events BEGIN
                    SELECT RAISE(ABORT, 'emergency stop journal is append-only');
                END""")
            self._verify(db)

    def _connect(self):
        db=sqlite3.connect(self.database, timeout=15.0)
        db.row_factory=sqlite3.Row
        db.execute("PRAGMA busy_timeout=15000")
        return db

    @staticmethod
    def _verify(db):
        previous="0"*64
        for row in db.execute("SELECT * FROM emergency_stop_events ORDER BY event_id"):
            payload={"event_id":int(row["event_id"]),"scope":row["scope"],
                     "action":row["action"],"reason":row["reason"],
                     "previous_digest":previous}
            expected=hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(",",":")).encode()).hexdigest()
            if row["previous_digest"] != previous or row["digest"] != expected:
                raise DurableEmergencyStopError("emergency stop journal integrity verification failed")
            previous=expected
        return previous

    def set_state(self, *, scope: str, stopped: bool, reason: str, budget_grant_ids: tuple[str, ...] = ()) -> None:
        if not isinstance(scope,str) or not scope.strip() or not isinstance(reason,str) or not reason.strip():
            raise DurableEmergencyStopError("scope and reason must be non-empty")
        if type(stopped) is not bool:
            raise DurableEmergencyStopError("stopped must be a boolean")
        if not isinstance(budget_grant_ids, (tuple, list)) or any(
            not isinstance(item, str) or not item.strip() for item in budget_grant_ids
        ):
            raise DurableEmergencyStopError("budget grant IDs must be non-empty strings")
        if len(set(budget_grant_ids)) != len(budget_grant_ids):
            raise DurableEmergencyStopError("duplicate budget grant IDs are not allowed")
        if budget_grant_ids and not stopped:
            raise DurableEmergencyStopError("budget revocations can only be queued with STOP")
        action="STOP" if stopped else "RESUME"
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous=self._verify(db)
            cursor=db.execute("INSERT INTO emergency_stop_events(scope,action,reason,previous_digest,digest) VALUES(?,?,?,?,?)",
                              (scope,action,reason.strip(),previous,""))
            event_id=cursor.lastrowid
            payload={"event_id":event_id,"scope":scope,"action":action,
                     "reason":reason.strip(),"previous_digest":previous}
            digest=hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(",",":")).encode()).hexdigest()
            db.execute("UPDATE emergency_stop_events SET digest=? WHERE event_id=?",(digest,event_id))
            db.execute("""INSERT INTO emergency_stop_state(scope,stopped,reason,version)
                VALUES(?,?,?,1) ON CONFLICT(scope) DO UPDATE SET
                stopped=excluded.stopped,reason=excluded.reason,version=emergency_stop_state.version+1""",
                (scope,int(stopped),reason.strip()))
            if stopped:
                for grant_id in budget_grant_ids:
                    db.execute("""INSERT INTO pending_budget_revocations
                        (grant_id,requested_by_scope,reason,status)
                        VALUES (?,?,?,'pending')
                        ON CONFLICT(grant_id) DO UPDATE SET
                            requested_by_scope=excluded.requested_by_scope,
                            reason=excluded.reason,
                            status='pending',
                            attempts=0,
                            last_error=''""",
                        (grant_id, scope, reason.strip()))
            # Ensure the newly appended row is valid before commit.
            self._verify(db)

    def pending_budget_revocations(self) -> tuple[dict[str, object], ...]:
        with self._connect() as db:
            self._verify(db)
            return tuple(dict(row) for row in db.execute(
                "SELECT grant_id,requested_by_scope,reason,status,attempts,last_error "
                "FROM pending_budget_revocations WHERE status='pending' ORDER BY grant_id"))

    def mark_budget_revocation_completed(self, *, grant_id: str) -> None:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM pending_budget_revocations WHERE grant_id=?", (grant_id,)).fetchone()
            if row is None:
                raise DurableEmergencyStopError("pending budget revocation not found")
            db.execute("UPDATE pending_budget_revocations SET status='completed',attempts=attempts+1,last_error='' WHERE grant_id=?", (grant_id,))

    def mark_budget_revocation_failed(self, *, grant_id: str, error: str) -> None:
        if not isinstance(error, str) or not error.strip():
            error = "unspecified revocation failure"
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM pending_budget_revocations WHERE grant_id=?", (grant_id,)).fetchone()
            if row is None:
                raise DurableEmergencyStopError("pending budget revocation not found")
            db.execute("UPDATE pending_budget_revocations SET attempts=attempts+1,last_error=? WHERE grant_id=?", (error[:1000], grant_id))

    def admit_dispatch(
        self, *, scopes: tuple[str, ...], execution_id: str | None = None,
        provider: str | None = None, idempotency_key: str | None = None,
        payload_digest: str | None = None,
    ) -> bool:
        """Atomically admit work, reserve provider idempotency, and persist its lease.

        When provider idempotency metadata is supplied, the provider/key pair
        is unique across execution IDs. A duplicate key is rejected even when
        a caller generates a fresh execution ID. The payload digest is retained
        to distinguish accidental key reuse for a different request.
        """
        if (not isinstance(scopes, (tuple, list)) or not scopes
                or any(not isinstance(scope, str) or not scope.strip()
                       for scope in scopes)
                or len(set(scopes)) != len(scopes)):
            raise DurableEmergencyStopError("dispatch scopes must be unique non-empty strings")
        if execution_id is not None and (
            not isinstance(execution_id, str) or not execution_id.strip()
        ):
            raise DurableEmergencyStopError("execution_id must be a non-empty string")
        idempotency_values = (provider, idempotency_key, payload_digest)
        if any(value is not None for value in idempotency_values):
            if (not isinstance(execution_id, str) or not execution_id.strip()
                    or any(not isinstance(value, str) or not value.strip()
                           for value in idempotency_values)):
                raise DurableEmergencyStopError(
                    "execution_id, provider, idempotency_key and payload_digest are required together"
                )
            if (len(payload_digest) != 64
                    or any(ch not in "0123456789abcdef" for ch in payload_digest.lower())):
                raise DurableEmergencyStopError("payload_digest must be a SHA-256 hex digest")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._verify(db)
            placeholders = ",".join("?" for _ in scopes)
            row = db.execute(
                f"SELECT scope FROM emergency_stop_state "
                f"WHERE stopped=1 AND scope IN ({placeholders}) LIMIT 1",
                tuple(scopes),
            ).fetchone()
            if row is not None:
                return False
            if provider is not None:
                existing = db.execute(
                    "SELECT execution_id,payload_digest FROM dispatch_idempotency "
                    "WHERE provider=? AND idempotency_key=?",
                    (provider, idempotency_key),
                ).fetchone()
                if existing is not None:
                    if existing["payload_digest"] != payload_digest:
                        raise DurableEmergencyStopError(
                            "provider idempotency key was reused with a different payload"
                        )
                    raise DurableEmergencyStopError(
                        "provider idempotency key already reserved; duplicate dispatch denied"
                    )
                db.execute(
                    "INSERT INTO dispatch_idempotency(provider,idempotency_key,execution_id,payload_digest) "
                    "VALUES(?,?,?,?)",
                    (provider, idempotency_key, execution_id, payload_digest.lower()),
                )
            if execution_id is not None:
                try:
                    db.execute(
                        "INSERT INTO dispatch_leases(execution_id,scopes_json,status) VALUES(?,?, 'active')",
                        (execution_id, json.dumps(list(scopes), separators=(",", ":"))),
                    )
                except sqlite3.IntegrityError as exc:
                    raise DurableEmergencyStopError(
                        "execution already has a durable dispatch lease; replay denied"
                    ) from exc
            return True

    def finish_dispatch(self, *, execution_id: str, status: str) -> None:
        if status not in ("returned", "uncertain"):
            raise DurableEmergencyStopError("dispatch completion status is invalid")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cur = db.execute(
                "UPDATE dispatch_leases SET status=?,finished_at=CURRENT_TIMESTAMP "
                "WHERE execution_id=? AND status='active'",
                (status, execution_id),
            )
            if cur.rowcount != 1:
                raise DurableEmergencyStopError("active dispatch lease not found")

    def unresolved_dispatches(self) -> tuple[dict[str, object], ...]:
        with self._connect() as db:
            return tuple(dict(row) for row in db.execute(
                "SELECT execution_id,scopes_json,status,admitted_at "
                "FROM dispatch_leases WHERE status='active' ORDER BY admitted_at,execution_id"
            ))

    def record_dispatch_reconciliation(
        self, *, execution_id: str, outcome: str, evidence_ref: str,
    ) -> None:
        if outcome not in ("completed", "not_executed", "unknown"):
            raise DurableEmergencyStopError("invalid dispatch reconciliation outcome")
        if not isinstance(evidence_ref, str) or not evidence_ref.strip():
            raise DurableEmergencyStopError("provider evidence reference is required")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            lease = db.execute(
                "SELECT status FROM dispatch_leases WHERE execution_id=?",
                (execution_id,),
            ).fetchone()
            if lease is None or lease["status"] not in ("returned", "uncertain"):
                raise DurableEmergencyStopError("dispatch lease must be finalized before reconciliation")
            try:
                db.execute(
                    "INSERT INTO dispatch_reconciliation(execution_id,outcome,evidence_ref) VALUES(?,?,?)",
                    (execution_id, outcome, evidence_ref.strip()),
                )
            except sqlite3.IntegrityError as exc:
                raise DurableEmergencyStopError("dispatch reconciliation already recorded") from exc

    def finalize_dispatch_reconciliation(
        self, *, execution_id: str, outcome: str, evidence_ref: str,
    ) -> None:
        """Atomically finalize an active lease and persist its provider verdict."""
        if outcome not in ("completed", "not_executed", "unknown"):
            raise DurableEmergencyStopError("invalid dispatch reconciliation outcome")
        if not isinstance(evidence_ref, str) or not evidence_ref.strip():
            raise DurableEmergencyStopError("provider evidence reference is required")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            lease = db.execute(
                "SELECT status FROM dispatch_leases WHERE execution_id=?",
                (execution_id,),
            ).fetchone()
            if lease is None or lease["status"] != "active":
                raise DurableEmergencyStopError("active dispatch lease not found")
            db.execute(
                "UPDATE dispatch_leases SET status=?,finished_at=CURRENT_TIMESTAMP "
                "WHERE execution_id=? AND status='active'",
                ("returned" if outcome == "completed" else "uncertain", execution_id),
            )
            db.execute(
                "INSERT INTO dispatch_reconciliation(execution_id,outcome,evidence_ref) VALUES(?,?,?)",
                (execution_id, outcome, evidence_ref.strip()),
            )

    def dispatch_reconciliations(self) -> tuple[dict[str, object], ...]:
        with self._connect() as db:
            return tuple(dict(row) for row in db.execute(
                "SELECT execution_id,outcome,evidence_ref,reconciled_at "
                "FROM dispatch_reconciliation ORDER BY reconciled_at,execution_id"
            ))

    def is_stopped(self, *, scope: str) -> bool:
        with self._connect() as db:
            self._verify(db)
            row=db.execute("SELECT stopped FROM emergency_stop_state WHERE scope=?",(scope,)).fetchone()
            return bool(row["stopped"]) if row else False

    def active_stops(self) -> dict[str,str]:
        with self._connect() as db:
            self._verify(db)
            return {r["scope"]:r["reason"] for r in db.execute(
                "SELECT scope,reason FROM emergency_stop_state WHERE stopped=1")}

    def events(self) -> tuple[dict[str,object],...]:
        with self._connect() as db:
            self._verify(db)
            return tuple(dict(r) for r in db.execute(
                "SELECT event_id,scope,action,reason,previous_digest,digest FROM emergency_stop_events ORDER BY event_id"))
