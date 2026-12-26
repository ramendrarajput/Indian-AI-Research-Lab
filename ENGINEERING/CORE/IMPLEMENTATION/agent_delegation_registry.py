"""Durable SQLite lineage and descendant-revocation ledger for Agent grants.

Only trusted Runtime code may call this registry after signature verification,
live SAEL authorization, and approval checks. Database membership is not a
cryptographic signature and is not, by itself, execution authorization.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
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
        cursor = db.execute(
            "INSERT INTO agent_delegation_audit "
            "(event_type,grant_id,parent_grant_id,occurred_at,previous_digest,event_digest) "
            "VALUES (?,?,?,?,?,?)",
            (event_type, grant_id, parent_grant_id, occurred_at, previous, ""),
        )
        event_id = int(cursor.lastrowid)
        payload = {
            "event_id": event_id, "event_type": event_type,
            "grant_id": grant_id, "parent_grant_id": parent_grant_id,
            "occurred_at": occurred_at, "previous_digest": previous,
        }
        digest = hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")).hexdigest()
        # Fill digest only at insertion time: table trigger forbids all updates.
        db.execute("DELETE FROM agent_delegation_audit WHERE event_id=?", (event_id,))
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
            row = db.execute(
                "SELECT grant_json,status FROM agent_delegation_grants WHERE grant_id=?",
                (grant.parent_grant_id,),
            ).fetchone()
            if row is None or row["status"] != "active":
                raise PermissionError("parent grant is missing or revoked")
            parent = self._grant_from_json(row["grant_json"])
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
                """WITH RECURSIVE lineage(grant_id,parent_grant_id,status) AS (
                       SELECT grant_id,parent_grant_id,status
                       FROM agent_delegation_grants WHERE grant_id=?
                       UNION ALL
                       SELECT p.grant_id,p.parent_grant_id,p.status
                       FROM agent_delegation_grants p
                       JOIN lineage c ON c.parent_grant_id=p.grant_id
                   )
                   SELECT grant_id,status FROM lineage""",
                (grant_id,),
            ).fetchall()
            if not row or any(item["status"] != "active" for item in row):
                raise PermissionError("delegation grant or an ancestor is revoked or missing")
            grant_row = db.execute(
                "SELECT grant_json FROM agent_delegation_grants WHERE grant_id=?",
                (grant_id,),
            ).fetchone()
            return self._grant_from_json(grant_row["grant_json"])

    def revoke_subtree(self, *, grant_id: str) -> tuple[str, ...]:
        """Atomically revoke a grant and every descendant, with one audit event each."""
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
            return tuple(revoked)

    def audit_events(self) -> list[dict[str, object]]:
        with self._connect() as db:
            self._verify_audit(db)
            return [dict(row) for row in db.execute(
                "SELECT * FROM agent_delegation_audit ORDER BY event_id"
            ).fetchall()]
