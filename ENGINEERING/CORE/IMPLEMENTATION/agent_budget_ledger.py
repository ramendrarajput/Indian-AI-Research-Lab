"""Durable, concurrency-safe resource budgets for delegated Agents.

This ledger accounts for integer resource units. It is a resource-accounting
primitive, not an authorization system: trusted Runtime code must verify the
signed grant, live SAEL decision, approval, and revocation state before calling
it. Child allocations reserve capacity from the parent atomically.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Mapping


_FIELDS = ("compute_units", "tool_calls", "api_calls", "spend_microunits")


class AgentBudgetError(PermissionError):
    """Raised when a budget is invalid, exhausted, or unavailable."""


@dataclass(frozen=True, slots=True)
class AgentResourceBudget:
    compute_units: int
    tool_calls: int
    api_calls: int
    spend_microunits: int

    def __post_init__(self) -> None:
        for field in _FIELDS:
            value = getattr(self, field)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise AgentBudgetError(f"{field} must be a non-negative integer")

    def to_dict(self) -> dict[str, int]:
        return {field: getattr(self, field) for field in _FIELDS}


class SQLiteAgentBudgetLedger:
    """SQLite budget ledger with atomic child reservations and hash-chain audit.

    A child's entire limit is reserved from its parent's unallocated capacity.
    Child consumption is therefore bounded by that reservation without
    double-counting it against ancestors. Unused reservations are not returned
    automatically; a future explicit release operation must be authorized.
    """

    def __init__(self, *, database: str | Path):
        self.database = str(database)
        Path(self.database).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS agent_budgets (
                    grant_id TEXT PRIMARY KEY,
                    parent_grant_id TEXT REFERENCES agent_budgets(grant_id),
                    status TEXT NOT NULL CHECK(status IN ('active','revoked')),
                    compute_units INTEGER NOT NULL CHECK(compute_units >= 0),
                    tool_calls INTEGER NOT NULL CHECK(tool_calls >= 0),
                    api_calls INTEGER NOT NULL CHECK(api_calls >= 0),
                    spend_microunits INTEGER NOT NULL CHECK(spend_microunits >= 0),
                    used_compute_units INTEGER NOT NULL DEFAULT 0,
                    used_tool_calls INTEGER NOT NULL DEFAULT 0,
                    used_api_calls INTEGER NOT NULL DEFAULT 0,
                    used_spend_microunits INTEGER NOT NULL DEFAULT 0,
                    reserved_compute_units INTEGER NOT NULL DEFAULT 0,
                    reserved_tool_calls INTEGER NOT NULL DEFAULT 0,
                    reserved_api_calls INTEGER NOT NULL DEFAULT 0,
                    reserved_spend_microunits INTEGER NOT NULL DEFAULT 0
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS agent_budget_audit (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    grant_id TEXT NOT NULL,
                    amounts_json TEXT NOT NULL,
                    previous_digest TEXT NOT NULL,
                    event_digest TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS agent_budget_audit_no_update
                BEFORE UPDATE ON agent_budget_audit
                BEGIN SELECT RAISE(ABORT, 'budget audit is append-only'); END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS agent_budget_audit_no_delete
                BEFORE DELETE ON agent_budget_audit
                BEGIN SELECT RAISE(ABORT, 'budget audit is append-only'); END
            """)

    def _connect(self):
        db = sqlite3.connect(self.database, timeout=15.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @staticmethod
    def _verify_audit(db: sqlite3.Connection) -> str:
        previous = "0" * 64
        rows = db.execute(
            "SELECT event_id,event_type,grant_id,amounts_json,previous_digest,event_digest "
            "FROM agent_budget_audit ORDER BY event_id"
        ).fetchall()
        for row in rows:
            payload = {
                "event_id": int(row["event_id"]),
                "event_type": row["event_type"],
                "grant_id": row["grant_id"],
                "amounts_json": row["amounts_json"],
                "previous_digest": previous,
            }
            expected = hashlib.sha256(json.dumps(
                payload, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")).hexdigest()
            if row["previous_digest"] != previous or row["event_digest"] != expected:
                raise AgentBudgetError("budget audit integrity verification failed")
            previous = expected
        return previous

    @classmethod
    def _audit(cls, db: sqlite3.Connection, event_type: str,
               grant_id: str, amounts: Mapping[str, int]) -> None:
        previous = cls._verify_audit(db)
        event_id = int(db.execute(
            "SELECT COALESCE(MAX(event_id),0)+1 FROM agent_budget_audit"
        ).fetchone()[0])
        amounts_json = json.dumps(dict(amounts), sort_keys=True, separators=(",", ":"))
        payload = {
            "event_id": event_id, "event_type": event_type,
            "grant_id": grant_id, "amounts_json": amounts_json,
            "previous_digest": previous,
        }
        digest = hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")).hexdigest()
        db.execute(
            "INSERT INTO agent_budget_audit "
            "(event_id,event_type,grant_id,amounts_json,previous_digest,event_digest) "
            "VALUES (?,?,?,?,?,?)",
            (event_id, event_type, grant_id, amounts_json, previous, digest),
        )

    @staticmethod
    def _lineage_active(db: sqlite3.Connection, grant_id: str) -> None:
        rows = db.execute("""
            WITH RECURSIVE lineage(grant_id,parent_grant_id,status) AS (
                SELECT grant_id,parent_grant_id,status
                FROM agent_budgets WHERE grant_id=?
                UNION ALL
                SELECT p.grant_id,p.parent_grant_id,p.status
                FROM agent_budgets p JOIN lineage c ON c.parent_grant_id=p.grant_id
            )
            SELECT status FROM lineage
        """, (grant_id,)).fetchall()
        if not rows or any(row["status"] != "active" for row in rows):
            raise AgentBudgetError("budget grant or an ancestor is unavailable")

    def register_root(self, *, grant_id: str, budget: AgentResourceBudget) -> None:
        if not isinstance(grant_id, str) or not grant_id.strip():
            raise AgentBudgetError("grant_id must be non-empty")
        if not isinstance(budget, AgentResourceBudget):
            raise AgentBudgetError("budget must be an AgentResourceBudget")
        amounts = budget.to_dict()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._verify_audit(db)
            db.execute(
                "INSERT INTO agent_budgets "
                "(grant_id,parent_grant_id,status,compute_units,tool_calls,api_calls,spend_microunits) "
                "VALUES (?,NULL,'active',?,?,?,?)",
                (grant_id, *(amounts[field] for field in _FIELDS)),
            )
            self._audit(db, "ROOT_REGISTERED", grant_id, amounts)

    def allocate_child(self, *, parent_grant_id: str, child_grant_id: str,
                       budget: AgentResourceBudget) -> None:
        if not isinstance(budget, AgentResourceBudget):
            raise AgentBudgetError("budget must be an AgentResourceBudget")
        if not isinstance(child_grant_id, str) or not child_grant_id.strip():
            raise AgentBudgetError("child_grant_id must be non-empty")
        amounts = budget.to_dict()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._verify_audit(db)
            self._lineage_active(db, parent_grant_id)
            parent = db.execute(
                "SELECT * FROM agent_budgets WHERE grant_id=?", (parent_grant_id,)
            ).fetchone()
            for field in _FIELDS:
                available = (parent[field] - parent["used_" + field]
                             - parent["reserved_" + field])
                if amounts[field] > available:
                    raise AgentBudgetError(f"child {field} exceeds parent remaining budget")
            db.execute(
                "INSERT INTO agent_budgets "
                "(grant_id,parent_grant_id,status,compute_units,tool_calls,api_calls,spend_microunits) "
                "VALUES (?,?,'active',?,?,?,?)",
                (child_grant_id, parent_grant_id,
                 *(amounts[field] for field in _FIELDS)),
            )
            for field in _FIELDS:
                db.execute(
                    f"UPDATE agent_budgets SET reserved_{field}=reserved_{field}+? WHERE grant_id=?",
                    (amounts[field], parent_grant_id),
                )
            self._audit(db, "CHILD_BUDGET_RESERVED", child_grant_id, amounts)

    def consume(self, *, grant_id: str, amount: AgentResourceBudget) -> dict[str, int]:
        if not isinstance(amount, AgentResourceBudget):
            raise AgentBudgetError("amount must be an AgentResourceBudget")
        amounts = amount.to_dict()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._verify_audit(db)
            self._lineage_active(db, grant_id)
            row = db.execute(
                "SELECT * FROM agent_budgets WHERE grant_id=?", (grant_id,)
            ).fetchone()
            for field in _FIELDS:
                if row["used_" + field] + row["reserved_" + field] + amounts[field] > row[field]:
                    raise AgentBudgetError(f"{field} budget exhausted or reserved for descendants")
            for field in _FIELDS:
                db.execute(
                    f"UPDATE agent_budgets SET used_{field}=used_{field}+? WHERE grant_id=?",
                    (amounts[field], grant_id),
                )
            self._audit(db, "BUDGET_CONSUMED", grant_id, amounts)
            return {field: row["used_" + field] + amounts[field] for field in _FIELDS}

    def snapshot(self, *, grant_id: str) -> dict[str, dict[str, int]]:
        with self._connect() as db:
            self._verify_audit(db)
            self._lineage_active(db, grant_id)
            row = db.execute(
                "SELECT * FROM agent_budgets WHERE grant_id=?", (grant_id,)
            ).fetchone()
            return {
                "limit": {field: row[field] for field in _FIELDS},
                "used": {"compute_units": row["used_compute_units"],
                         "tool_calls": row["used_tool_calls"],
                         "api_calls": row["used_api_calls"],
                         "spend_microunits": row["used_spend_microunits"]},
                "reserved": {"compute_units": row["reserved_compute_units"],
                             "tool_calls": row["reserved_tool_calls"],
                             "api_calls": row["reserved_api_calls"],
                             "spend_microunits": row["reserved_spend_microunits"]},
            }


    def assert_parent(self, *, grant_id: str,
                     expected_parent_grant_id: str | None) -> None:
        """Verify an active budget grant is attached to the expected parent.

        This is a read-only binding check. It verifies the budget audit chain,
        the grant's full active ancestry, and its immediate parent identity.
        """
        if not isinstance(grant_id, str) or not grant_id.strip():
            raise AgentBudgetError("grant_id must be non-empty")
        with self._connect() as db:
            self._verify_audit(db)
            self._lineage_active(db, grant_id)
            row = db.execute(
                "SELECT parent_grant_id FROM agent_budgets WHERE grant_id=?",
                (grant_id,),
            ).fetchone()
            if row is None or row["parent_grant_id"] != expected_parent_grant_id:
                raise AgentBudgetError("budget grant parent does not match delegation lineage")

    def revoke_subtrees(self, *, grant_ids: tuple[str, ...] | list[str]) -> list[str]:
        """Atomically revoke the union of multiple budget subtrees in one ledger."""
        if (not isinstance(grant_ids, (tuple, list)) or not grant_ids
                or any(not isinstance(item, str) or not item.strip() for item in grant_ids)):
            raise AgentBudgetError("grant_ids must contain non-empty identifiers")
        roots = tuple(dict.fromkeys(grant_ids))
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._verify_audit(db)
            placeholders = ",".join("?" for _ in roots)
            found = db.execute(
                f"SELECT grant_id FROM agent_budgets WHERE grant_id IN ({placeholders})",
                roots,
            ).fetchall()
            if len(found) != len(roots):
                raise AgentBudgetError("one or more budget grants were not found")
            rows = db.execute(
                f"""WITH RECURSIVE subtree(grant_id) AS (
                       SELECT grant_id FROM agent_budgets WHERE grant_id IN ({placeholders})
                       UNION
                       SELECT child.grant_id FROM agent_budgets child
                       JOIN subtree parent ON child.parent_grant_id=parent.grant_id
                   )
                   SELECT grant_id FROM subtree ORDER BY grant_id""",
                roots,
            ).fetchall()
            revoked = [row["grant_id"] for row in rows]
            marks = ",".join("?" for _ in revoked)
            db.execute(
                f"UPDATE agent_budgets SET status='revoked' WHERE grant_id IN ({marks})",
                revoked,
            )
            self._audit(
                db, "SUBTREES_REVOKED", ",".join(roots),
                {"revoked_count": len(revoked), "root_count": len(roots)},
            )
            return revoked

    def revoke_subtree(self, *, grant_id: str) -> list[str]:
        """Atomically revoke a grant and every descendant budget record."""
        return self.revoke_subtrees(grant_ids=(grant_id,))

    def audit_events(self) -> list[dict[str, object]]:
        with self._connect() as db:
            self._verify_audit(db)
            return [dict(row) for row in db.execute(
                "SELECT * FROM agent_budget_audit ORDER BY event_id"
            ).fetchall()]
