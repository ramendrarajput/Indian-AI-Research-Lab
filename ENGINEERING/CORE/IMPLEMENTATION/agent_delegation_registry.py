"""Durable SQLite lineage and descendant-revocation ledger for Agent grants.

Only trusted Runtime code may call this registry after signature verification,
live SAEL authorization, and approval checks. Database membership is not a
cryptographic signature and is not, by itself, execution authorization.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .agent_delegation_grant import (
    AgentDelegationGrant, DelegationGrantError, validate_child_grant,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SQLiteAgentDelegationRegistry:
    """Transactional grant lineage, status, and append-only hash-chain audit."""

    def __init__(self, *, database: str | Path):
        self.database = str(database)
        Path(self.database).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS agent_delegation_grants (
                    grant_id TEXT PRIMARY KEY,
                    parent_grant_id TEXT REFERENCES agent_delegation_grants(grant_id),
                    parent_agent_id TEXT,
                    child_agent_id TEXT NOT NULL,
                    principal_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    depth INTEGER NOT NULL CHECK(depth >= 0),
                    issued_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL,
                    grant_json TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('active','revoked'))
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_agent_delegation_parent
                ON agent_delegation_grants(parent_grant_id,status)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS agent_orchestration_bindings (
                    orchestration_id TEXT PRIMARY KEY,
                    agent_id TEXT NOT NULL,
                    grant_id TEXT NOT NULL REFERENCES agent_delegation_grants(grant_id),
                    parent_orchestration_id TEXT REFERENCES agent_orchestration_bindings(orchestration_id),
                    budget_grant_id TEXT
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS agent_delegation_audit (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    grant_id TEXT NOT NULL,
                    parent_grant_id TEXT,
                    occurred_at TEXT NOT NULL,
                    previous_digest TEXT NOT NULL,
                    event_digest TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS agent_budget_revocation_outbox (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    delegation_root_id TEXT NOT NULL,
                    budget_grant_id TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending','completed')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    completed_at TEXT,
                    claimed_by TEXT,
                    lease_until REAL,
                    UNIQUE(delegation_root_id,budget_grant_id)
                )
            """)
            columns = {row["name"] for row in db.execute(
                "PRAGMA table_info(agent_budget_revocation_outbox)"
            ).fetchall()}
            if "claimed_by" not in columns:
                db.execute("ALTER TABLE agent_budget_revocation_outbox ADD COLUMN claimed_by TEXT")
            if "lease_until" not in columns:
                db.execute("ALTER TABLE agent_budget_revocation_outbox ADD COLUMN lease_until REAL")
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_budget_revocation_outbox_pending
                ON agent_budget_revocation_outbox(status,event_id)
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS agent_delegation_audit_no_update
                BEFORE UPDATE ON agent_delegation_audit
                BEGIN SELECT RAISE(ABORT, 'delegation audit is append-only'); END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS agent_delegation_audit_no_delete
                BEFORE DELETE ON agent_delegation_audit
                BEGIN SELECT RAISE(ABORT, 'delegation audit is append-only'); END
            """)

    def _connect(self):
        db = sqlite3.connect(self.database, timeout=10.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @staticmethod
    def _grant_from_json(raw: str) -> AgentDelegationGrant:
        data = json.loads(raw)
        if data.get("v") != 1:
            raise DelegationGrantError("unsupported stored delegation grant")
        return AgentDelegationGrant(
            grant_id=data["grant_id"],
            parent_grant_id=data["parent_grant_id"],
            principal_id=data["principal_id"],
            parent_agent_id=data["parent_agent_id"],
            child_agent_id=data["child_agent_id"],
            task_id=data["task_id"],
            actions=tuple(data["actions"]),
            resources=tuple(data["resources"]),
            issued_at=data["issued_at"],
            expires_at=data["expires_at"],
            depth=data["depth"],
            can_delegate=data["can_delegate"],
            version=data["v"],
        )

    @staticmethod
    def _verify_audit(db: sqlite3.Connection) -> str:
        previous = "0" * 64
        rows = db.execute(
            "SELECT event_id,event_type,grant_id,parent_grant_id,occurred_at,"
            "previous_digest,event_digest FROM agent_delegation_audit ORDER BY event_id"
        ).fetchall()
        for row in rows:
            payload = {
                "event_id": int(row["event_id"]),
                "event_type": row["event_type"],
                "grant_id": row["grant_id"],
                "parent_grant_id": row["parent_grant_id"],
                "occurred_at": row["occurred_at"],
                "previous_digest": previous,
            }
            expected = hashlib.sha256(json.dumps(
                payload, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")).hexdigest()
            if row["previous_digest"] != previous or row["event_digest"] != expected:
                raise PermissionError("delegation audit journal integrity verification failed")
            previous = expected
        return previous

    @classmethod
    def _append_audit(cls, db: sqlite3.Connection, *, event_type: str,
                      grant_id: str, parent_grant_id: str | None) -> None:
        previous = cls._verify_audit(db)
        occurred_at = _utc_now()
        event_id = int(db.execute(
            "SELECT COALESCE(MAX(event_id),0)+1 FROM agent_delegation_audit"
        ).fetchone()[0])
        payload = {
            "event_id": event_id, "event_type": event_type,
            "grant_id": grant_id, "parent_grant_id": parent_grant_id,
            "occurred_at": occurred_at, "previous_digest": previous,
        }
        digest = hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")).hexdigest()
        db.execute(
            "INSERT INTO agent_delegation_audit "
            "(event_id,event_type,grant_id,parent_grant_id,occurred_at,previous_digest,event_digest) "
            "VALUES (?,?,?,?,?,?,?)",
            (event_id, event_type, grant_id, parent_grant_id, occurred_at, previous, digest),
        )

    def register_root(self, grant: AgentDelegationGrant) -> None:
        """Persist a root grant. Caller must verify its signature and authority."""
        if not isinstance(grant, AgentDelegationGrant) or grant.depth != 0:
            raise DelegationGrantError("register_root requires a root grant")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._verify_audit(db)
            db.execute(
                "INSERT INTO agent_delegation_grants VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (grant.grant_id, None, None, grant.child_agent_id,
                 grant.principal_id, grant.task_id, grant.depth,
                 grant.issued_at, grant.expires_at,
                 json.dumps(grant.to_dict(), sort_keys=True, separators=(",", ":")),
                 "active"),
            )
            self._append_audit(db, event_type="GRANT_REGISTERED",
                               grant_id=grant.grant_id, parent_grant_id=None)

    def register_child(self, grant: AgentDelegationGrant, *, max_depth: int) -> None:
        """Atomically validate lineage against an active parent and persist child."""
        if not isinstance(grant, AgentDelegationGrant) or grant.depth == 0:
            raise DelegationGrantError("register_child requires a child grant")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._verify_audit(db)
            lineage = db.execute(
                """WITH RECURSIVE lineage(grant_id,parent_grant_id,status,grant_json) AS (
                       SELECT grant_id,parent_grant_id,status,grant_json
                       FROM agent_delegation_grants WHERE grant_id=?
                       UNION ALL
                       SELECT parent.grant_id,parent.parent_grant_id,parent.status,parent.grant_json
                       FROM agent_delegation_grants parent
                       JOIN lineage child ON child.parent_grant_id=parent.grant_id
                   )
                   SELECT grant_id,status,grant_json FROM lineage""",
                (grant.parent_grant_id,),
            ).fetchall()
            if not lineage or any(item["status"] != "active" for item in lineage):
                raise PermissionError("parent grant lineage is missing or revoked")
            now = int(time.time())
            ancestors = [self._grant_from_json(item["grant_json"]) for item in lineage]
            if any(item.issued_at > now or now >= item.expires_at for item in ancestors):
                raise PermissionError("parent grant lineage is expired or not yet valid")
            parent = next(item for item in ancestors if item.grant_id == grant.parent_grant_id)
            validate_child_grant(parent, grant, max_depth=max_depth)
            db.execute(
                "INSERT INTO agent_delegation_grants VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (grant.grant_id, grant.parent_grant_id, grant.parent_agent_id,
                 grant.child_agent_id, grant.principal_id, grant.task_id,
                 grant.depth, grant.issued_at, grant.expires_at,
                 json.dumps(grant.to_dict(), sort_keys=True, separators=(",", ":")),
                 "active"),
            )
            self._append_audit(db, event_type="GRANT_REGISTERED",
                               grant_id=grant.grant_id,
                               parent_grant_id=grant.parent_grant_id)

    def resolve_active(self, *, grant_id: str) -> AgentDelegationGrant:
        """Return a grant only if it and every ancestor remain active."""
        with self._connect() as db:
            self._verify_audit(db)
            row = db.execute(
                """WITH RECURSIVE lineage(grant_id,parent_grant_id,status,grant_json) AS (
                       SELECT grant_id,parent_grant_id,status,grant_json
                       FROM agent_delegation_grants WHERE grant_id=?
                       UNION ALL
                       SELECT p.grant_id,p.parent_grant_id,p.status,p.grant_json
                       FROM agent_delegation_grants p
                       JOIN lineage c ON c.parent_grant_id=p.grant_id
                   )
                   SELECT grant_id,parent_grant_id,status,grant_json FROM lineage""",
                (grant_id,),
            ).fetchall()
            if not row or any(item["status"] != "active" for item in row):
                raise PermissionError("delegation grant or an ancestor is revoked or missing")
            now = int(time.time())
            grants = [self._grant_from_json(item["grant_json"]) for item in row]
            if any(grant.issued_at > now or now >= grant.expires_at for grant in grants):
                raise PermissionError("delegation grant or an ancestor is expired or not yet valid")
            return next(grant for grant in grants if grant.grant_id == grant_id)

    def audit_head(self) -> str:
        """Return the verified digest anchoring the append-only delegation audit."""
        with self._connect() as db:
            return self._verify_audit(db)

    def revoke_subtree(
        self, *, grant_id: str, budget_ledger: object | None = None,
    ) -> tuple[str, ...]:
        """Revoke delegation descendants first, then fail-closed budget cleanup.

        The two SQLite databases cannot share a transaction. Delegation is
        therefore committed first (the authorization source of truth); if
        budget cleanup fails, execution remains denied and the operation can
        safely be retried to complete budget revocation.
        """
        budget_grant_ids: tuple[str, ...] = ()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._verify_audit(db)
            rows = db.execute(
                """WITH RECURSIVE descendants(grant_id,depth) AS (
                       SELECT grant_id,0 FROM agent_delegation_grants WHERE grant_id=?
                       UNION ALL
                       SELECT child.grant_id,d.depth+1
                       FROM agent_delegation_grants child
                       JOIN descendants d ON child.parent_grant_id=d.grant_id
                   )
                   SELECT grant_id,depth FROM descendants
                   ORDER BY depth DESC,grant_id ASC""",
                (grant_id,),
            ).fetchall()
            if not rows:
                raise KeyError("delegation grant does not exist")
            grant_ids = tuple(row["grant_id"] for row in rows)
            placeholders = ",".join("?" for _ in grant_ids)
            budget_rows = db.execute(
                f"SELECT DISTINCT budget_grant_id FROM agent_orchestration_bindings "
                f"WHERE grant_id IN ({placeholders}) AND budget_grant_id IS NOT NULL",
                grant_ids,
            ).fetchall()
            budget_grant_ids = tuple(row["budget_grant_id"] for row in budget_rows)
            revoked = []
            for row in rows:
                current = db.execute(
                    "SELECT parent_grant_id,status FROM agent_delegation_grants WHERE grant_id=?",
                    (row["grant_id"],),
                ).fetchone()
                if current["status"] == "active":
                    db.execute(
                        "UPDATE agent_delegation_grants SET status='revoked' WHERE grant_id=?",
                        (row["grant_id"],),
                    )
                    self._append_audit(
                        db, event_type="GRANT_REVOKED",
                        grant_id=row["grant_id"],
                        parent_grant_id=current["parent_grant_id"],
                    )
                    revoked.append(row["grant_id"])
            for budget_id in budget_grant_ids:
                db.execute(
                    """INSERT OR IGNORE INTO agent_budget_revocation_outbox
                       (delegation_root_id,budget_grant_id,status,attempts,created_at)
                       VALUES (?,?, 'pending',0,?)""",
                    (grant_id, budget_id, _utc_now()),
                )
        if budget_grant_ids:
            if budget_ledger is None:
                raise PermissionError(
                    "delegation revoked; durable budget cleanup is queued"
                )
            self.process_budget_revocation_outbox(budget_ledger=budget_ledger)
        return tuple(revoked)

    def process_budget_revocation_outbox(
        self, *, budget_ledger: object, limit: int = 50,
        lease_seconds: int = 60,
    ) -> dict[str, int]:
        """Claim and process durable cleanup jobs with crash-recoverable leases."""
        if not callable(getattr(budget_ledger, "revoke_subtrees", None)):
            raise TypeError("budget_ledger must support revoke_subtrees")
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be a positive integer")
        if (not isinstance(lease_seconds, int) or isinstance(lease_seconds, bool)
                or lease_seconds < 1):
            raise ValueError("lease_seconds must be a positive integer")
        now = time.time()
        worker_id = uuid.uuid4().hex
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            jobs = db.execute(
                """SELECT event_id,delegation_root_id,budget_grant_id
                   FROM agent_budget_revocation_outbox
                   WHERE status='pending'
                     AND (claimed_by IS NULL OR lease_until IS NULL OR lease_until<=?)
                   ORDER BY event_id LIMIT ?""",
                (now, limit),
            ).fetchall()
            ids = [job["event_id"] for job in jobs]
            if ids:
                marks = ",".join("?" for _ in ids)
                db.execute(
                    f"""UPDATE agent_budget_revocation_outbox
                        SET claimed_by=?,lease_until=?
                        WHERE event_id IN ({marks}) AND status='pending'
                          AND (claimed_by IS NULL OR lease_until IS NULL OR lease_until<=?)""",
                    (worker_id, now + lease_seconds, *ids, now),
                )
                jobs = db.execute(
                    f"""SELECT event_id,delegation_root_id,budget_grant_id
                        FROM agent_budget_revocation_outbox
                        WHERE event_id IN ({marks}) AND claimed_by=? AND status='pending'
                        ORDER BY event_id""",
                    (*ids, worker_id),
                ).fetchall()
        completed = failed = 0
        for job in jobs:
            try:
                budget_ledger.revoke_subtrees(grant_ids=(job["budget_grant_id"],))
            except Exception as exc:
                with self._connect() as db:
                    db.execute("BEGIN IMMEDIATE")
                    cursor = db.execute(
                        """UPDATE agent_budget_revocation_outbox
                           SET attempts=attempts+1,last_error=?,
                               claimed_by=NULL,lease_until=NULL
                           WHERE event_id=? AND claimed_by=? AND status='pending'""",
                        (f"{type(exc).__name__}: {exc}"[:1000], job["event_id"], worker_id),
                    )
                    if cursor.rowcount:
                        self._append_audit(
                            db, event_type="BUDGET_REVOCATION_RETRY_FAILED",
                            grant_id=job["delegation_root_id"], parent_grant_id=None,
                        )
                failed += 1
            else:
                with self._connect() as db:
                    db.execute("BEGIN IMMEDIATE")
                    cursor = db.execute(
                        """UPDATE agent_budget_revocation_outbox
                           SET status='completed',attempts=attempts+1,
                               last_error=NULL,completed_at=?,
                               claimed_by=NULL,lease_until=NULL
                           WHERE event_id=? AND claimed_by=? AND status='pending'""",
                        (_utc_now(), job["event_id"], worker_id),
                    )
                    if cursor.rowcount:
                        self._append_audit(
                            db, event_type="BUDGET_REVOCATION_COMPLETED",
                            grant_id=job["delegation_root_id"], parent_grant_id=None,
                        )
                        completed += 1
        return {"processed": len(jobs), "completed": completed, "failed": failed}

    def pending_budget_revocations(self) -> list[dict[str, object]]:
        """Return durable pending cleanup work for monitoring/reconciliation."""
        with self._connect() as db:
            self._verify_audit(db)
            return [dict(row) for row in db.execute(
                """SELECT event_id,delegation_root_id,budget_grant_id,
                          attempts,last_error,created_at
                   FROM agent_budget_revocation_outbox
                   WHERE status='pending' ORDER BY event_id"""
            ).fetchall()]

    def bind_orchestration(
        self, *, orchestration_id: str, agent_id: str, grant_id: str,
        parent_orchestration_id: str | None = None,
        budget_grant_id: str | None = None,
        budget_ledger: object | None = None,
    ) -> None:
        """Durably bind a Runtime orchestration identity to its verified grant lineage."""
        values = (orchestration_id, agent_id, grant_id)
        if any(not isinstance(value, str) or not value.strip() for value in values):
            raise ValueError("orchestration, Agent, and grant identifiers are required")
        if parent_orchestration_id is not None and (
            not isinstance(parent_orchestration_id, str) or not parent_orchestration_id.strip()
        ):
            raise ValueError("parent_orchestration_id must be canonical")
        if budget_grant_id is not None and (
            not isinstance(budget_grant_id, str) or not budget_grant_id.strip()
        ):
            raise ValueError("budget_grant_id must be canonical")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._verify_audit(db)
            lineage = db.execute(
                """WITH RECURSIVE lineage(grant_id,parent_grant_id,status,grant_json) AS (
                       SELECT grant_id,parent_grant_id,status,grant_json
                       FROM agent_delegation_grants WHERE grant_id=?
                       UNION ALL
                       SELECT parent.grant_id,parent.parent_grant_id,parent.status,parent.grant_json
                       FROM agent_delegation_grants parent
                       JOIN lineage child ON child.parent_grant_id=parent.grant_id
                   )
                   SELECT grant_id,status,grant_json FROM lineage""",
                (grant_id,),
            ).fetchall()
            now = int(time.time())
            if not lineage or any(item["status"] != "active" for item in lineage):
                raise PermissionError("cannot bind orchestration to inactive grant lineage")
            lineage_grants = [self._grant_from_json(item["grant_json"]) for item in lineage]
            if any(item.issued_at > now or now >= item.expires_at for item in lineage_grants):
                raise PermissionError("cannot bind orchestration to expired or not-yet-valid grant lineage")
            grant = next(item for item in lineage_grants if item.grant_id == grant_id)
            if grant.child_agent_id != agent_id:
                raise PermissionError("orchestration Agent identity does not match grant")
            if grant.depth == 0:
                if parent_orchestration_id is not None:
                    raise PermissionError("root grant cannot bind to a parent orchestration")
            else:
                if parent_orchestration_id is None:
                    raise PermissionError("child grant requires durable parent orchestration binding")
                parent = db.execute(
                    "SELECT agent_id,grant_id,budget_grant_id "
                    "FROM agent_orchestration_bindings WHERE orchestration_id=?",
                    (parent_orchestration_id,),
                ).fetchone()
                if (parent is None
                        or parent["grant_id"] != grant.parent_grant_id
                        or parent["agent_id"] != grant.parent_agent_id):
                    raise PermissionError("parent orchestration binding does not match child grant")
            if budget_grant_id is not None:
                if budget_ledger is None or not callable(
                    getattr(budget_ledger, "assert_parent", None)
                ):
                    raise PermissionError(
                        "budget ledger parent verification is required for budget-bound orchestration"
                    )
                expected_budget_parent = (
                    parent["budget_grant_id"] if grant.depth > 0 else None
                )
                try:
                    budget_ledger.assert_parent(
                        grant_id=budget_grant_id,
                        expected_parent_grant_id=expected_budget_parent,
                    )
                except Exception as exc:
                    raise PermissionError(
                        "orchestration budget grant does not match active delegation lineage"
                    ) from exc
            existing = db.execute(
                "SELECT agent_id,grant_id,parent_orchestration_id,budget_grant_id "
                "FROM agent_orchestration_bindings WHERE orchestration_id=?",
                (orchestration_id,),
            ).fetchone()
            expected = (agent_id, grant_id, parent_orchestration_id, budget_grant_id)
            if existing is not None:
                actual = tuple(existing[key] for key in (
                    "agent_id", "grant_id", "parent_orchestration_id", "budget_grant_id"
                ))
                if actual != expected:
                    raise PermissionError("orchestration identity binding cannot be changed")
                return
            db.execute(
                "INSERT INTO agent_orchestration_bindings "
                "(orchestration_id,agent_id,grant_id,parent_orchestration_id,budget_grant_id) "
                "VALUES (?,?,?,?,?)",
                (orchestration_id, agent_id, grant_id, parent_orchestration_id, budget_grant_id),
            )

    def orchestration_bindings(self) -> tuple[dict[str, str | None], ...]:
        """Return durable orchestration lineage; callers must revalidate each grant."""
        with self._connect() as db:
            self._verify_audit(db)
            rows = db.execute(
                "SELECT orchestration_id,agent_id,grant_id,parent_orchestration_id,budget_grant_id "
                "FROM agent_orchestration_bindings ORDER BY orchestration_id"
            ).fetchall()
            return tuple(dict(row) for row in rows)

    def audit_events(self) -> list[dict[str, object]]:
        with self._connect() as db:
            self._verify_audit(db)
            return [dict(row) for row in db.execute(
                "SELECT * FROM agent_delegation_audit ORDER BY event_id"
            ).fetchall()]
