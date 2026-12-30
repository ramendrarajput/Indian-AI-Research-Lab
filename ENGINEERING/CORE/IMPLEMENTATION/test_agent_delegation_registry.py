"""Tests for durable Agent delegation lineage and subtree revocation."""
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_grant import (
    AgentDelegationGrant, DelegationGrantError,
)
from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_registry import (
    SQLiteAgentDelegationRegistry,
)
from ENGINEERING.CORE.IMPLEMENTATION.agent_budget_ledger import (
    AgentBudgetError, AgentResourceBudget, SQLiteAgentBudgetLedger,
)


def make_grant(grant_id, child_agent_id, *, parent=None, actions=None,
               resources=None, issued_at=100, expires_at=200,
               depth=0, can_delegate=True):
    return AgentDelegationGrant(
        grant_id=grant_id,
        parent_grant_id=parent.grant_id if parent else None,
        principal_id=parent.principal_id if parent else "principal:root",
        parent_agent_id=parent.child_agent_id if parent else None,
        child_agent_id=child_agent_id,
        task_id=parent.task_id if parent else "task:one",
        actions=tuple(actions or (parent.actions if parent else ("memory.read", "research.search"))),
        resources=tuple(resources or (parent.resources if parent else ("memory:public", "web:public"))),
        issued_at=issued_at, expires_at=expires_at, depth=depth,
        can_delegate=can_delegate,
    )


class SQLiteAgentDelegationRegistryTests(unittest.TestCase):
    def setUp(self):
        self.clock = patch("ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_registry.time.time", return_value=150)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "delegations.sqlite"
        self.registry = SQLiteAgentDelegationRegistry(database=self.path)
        self.root = make_grant("grant:root", "agent:root")
        self.registry.register_root(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def test_register_and_resolve_root_and_child_after_restart(self):
        child = make_grant(
            "grant:child", "agent:child", parent=self.root,
            actions=("memory.read",), resources=("memory:public",),
            issued_at=110, expires_at=180, depth=1, can_delegate=True,
        )
        self.registry.register_child(child, max_depth=3)
        restarted = SQLiteAgentDelegationRegistry(database=self.path)
        self.assertEqual(restarted.resolve_active(grant_id="grant:child"), child)
        self.assertEqual(restarted.resolve_active(grant_id="grant:root"), self.root)

    def test_expired_child_grant_is_denied_even_when_parent_is_active(self):
        child = make_grant(
            "grant:expired-child", "agent:expired-child", parent=self.root,
            actions=("memory.read",), resources=("memory:public",),
            issued_at=110, expires_at=140, depth=1,
        )
        self.registry.register_child(child, max_depth=3)
        with self.assertRaisesRegex(PermissionError, "expired"):
            self.registry.resolve_active(grant_id="grant:expired-child")
        self.assertEqual(self.registry.resolve_active(grant_id="grant:root"), self.root)

    def test_expired_ancestor_invalidates_descendant_even_if_child_time_is_valid(self):
        expiring_root = make_grant(
            "grant:short-root", "agent:short-root",
            issued_at=100, expires_at=160,
        )
        self.registry.register_root(expiring_root)
        child = make_grant(
            "grant:short-child", "agent:short-child", parent=expiring_root,
            actions=("memory.read",), resources=("memory:public",),
            issued_at=110, expires_at=155, depth=1,
        )
        self.registry.register_child(child, max_depth=3)
        with patch("ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_registry.time.time", return_value=161):
            with self.assertRaisesRegex(PermissionError, "expired"):
                self.registry.resolve_active(grant_id="grant:short-child")

    def test_child_registration_rejects_expired_ancestor(self):
        expiring_root = make_grant(
            "grant:expired-root", "agent:expired-root",
            issued_at=100, expires_at=160,
        )
        self.registry.register_root(expiring_root)
        child = make_grant(
            "grant:expired-ancestor-child", "agent:expired-ancestor-child",
            parent=expiring_root, actions=("memory.read",),
            resources=("memory:public",), issued_at=110, expires_at=190, depth=1,
        )
        with patch("ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_registry.time.time", return_value=161):
            with self.assertRaisesRegex(PermissionError, "expired"):
                self.registry.register_child(child, max_depth=3)

    def test_child_registration_rejects_widening_and_inactive_parent(self):
        widened = make_grant(
            "grant:wide", "agent:wide", parent=self.root,
            actions=("system.shell.execute",), resources=("memory:public",),
            issued_at=110, expires_at=180, depth=1,
        )
        with self.assertRaises(DelegationGrantError):
            self.registry.register_child(widened, max_depth=3)
        self.registry.revoke_subtree(grant_id="grant:root")
        child = make_grant(
            "grant:child", "agent:child", parent=self.root,
            actions=("memory.read",), resources=("memory:public",),
            issued_at=110, expires_at=180, depth=1,
        )
        with self.assertRaisesRegex(PermissionError, "missing or revoked"):
            self.registry.register_child(child, max_depth=3)

    def test_parent_revocation_atomically_revokes_all_descendants(self):
        child = make_grant(
            "grant:child", "agent:child", parent=self.root,
            actions=("memory.read",), resources=("memory:public",),
            issued_at=110, expires_at=180, depth=1, can_delegate=True,
        )
        grandchild = make_grant(
            "grant:grandchild", "agent:grandchild", parent=child,
            actions=("memory.read",), resources=("memory:public",),
            issued_at=120, expires_at=170, depth=2,
        )
        self.registry.register_child(child, max_depth=3)
        self.registry.register_child(grandchild, max_depth=3)
        revoked = self.registry.revoke_subtree(grant_id="grant:child")
        self.assertEqual(set(revoked), {"grant:child", "grant:grandchild"})
        for grant_id in ("grant:child", "grant:grandchild"):
            with self.assertRaisesRegex(PermissionError, "revoked"):
                self.registry.resolve_active(grant_id=grant_id)
        self.assertEqual(self.registry.resolve_active(grant_id="grant:root"), self.root)

    def test_revoking_root_blocks_every_descendant(self):
        child = make_grant(
            "grant:child", "agent:child", parent=self.root,
            actions=("memory.read",), resources=("memory:public",),
            issued_at=110, expires_at=180, depth=1, can_delegate=True,
        )
        grandchild = make_grant(
            "grant:grandchild", "agent:grandchild", parent=child,
            actions=("memory.read",), resources=("memory:public",),
            issued_at=120, expires_at=170, depth=2,
        )
        self.registry.register_child(child, max_depth=3)
        self.registry.register_child(grandchild, max_depth=3)
        revoked = self.registry.revoke_subtree(grant_id="grant:root")
        self.assertEqual(set(revoked), {"grant:root", "grant:child", "grant:grandchild"})
        with self.assertRaises(PermissionError):
            self.registry.resolve_active(grant_id="grant:grandchild")

    def test_delegation_revocation_propagates_to_bound_budget_subtrees(self):
        child = make_grant(
            "grant:revoke-child", "agent:revoke-child", parent=self.root,
            actions=("memory.read",), resources=("memory:public",),
            issued_at=110, expires_at=180, depth=1,
        )
        self.registry.register_child(child, max_depth=3)
        ledger = SQLiteAgentBudgetLedger(
            database=self.path.parent / "revocation-budgets.sqlite3"
        )
        budget = AgentResourceBudget(100, 10, 5, 1000)
        ledger.register_root(grant_id="budget:root", budget=budget)
        ledger.allocate_child(
            parent_grant_id="budget:root", child_grant_id="budget:child",
            budget=AgentResourceBudget(40, 4, 2, 400),
        )
        self.registry.bind_orchestration(
            orchestration_id="orch:revoke-root", agent_id="agent:root",
            grant_id="grant:root", budget_grant_id="budget:root",
            budget_ledger=ledger,
        )
        self.registry.bind_orchestration(
            orchestration_id="orch:revoke-child", agent_id="agent:revoke-child",
            grant_id="grant:revoke-child",
            parent_orchestration_id="orch:revoke-root",
            budget_grant_id="budget:child", budget_ledger=ledger,
        )
        revoked = self.registry.revoke_subtree(
            grant_id="grant:root", budget_ledger=ledger,
        )
        self.assertEqual(set(revoked), {"grant:root", "grant:revoke-child"})
        for budget_id in ("budget:root", "budget:child"):
            with self.assertRaises(AgentBudgetError):
                ledger.snapshot(grant_id=budget_id)

    def test_budget_cleanup_failure_fails_closed_and_can_be_retried(self):
        ledger = SQLiteAgentBudgetLedger(
            database=self.path.parent / "retry-budgets.sqlite3"
        )
        ledger.register_root(
            grant_id="budget:retry-root",
            budget=AgentResourceBudget(10, 2, 1, 100),
        )
        self.registry.bind_orchestration(
            orchestration_id="orch:retry-root", agent_id="agent:root",
            grant_id="grant:root", budget_grant_id="budget:retry-root",
            budget_ledger=ledger,
        )
        with self.assertRaisesRegex(PermissionError, "durable budget cleanup is queued"):
            self.registry.revoke_subtree(grant_id="grant:root")
        with self.assertRaisesRegex(PermissionError, "inactive"):
            self.registry.resolve_active(grant_id="grant:root")
        self.registry.revoke_subtree(
            grant_id="grant:root", budget_ledger=ledger,
        )
        with self.assertRaises(AgentBudgetError):
            ledger.snapshot(grant_id="budget:retry-root")

    def test_budget_revocation_outbox_survives_restart_and_reconciles(self):
        ledger = SQLiteAgentBudgetLedger(
            database=self.path.parent / "outbox-budgets.sqlite3"
        )
        ledger.register_root(
            grant_id="budget:outbox-root",
            budget=AgentResourceBudget(20, 4, 2, 200),
        )
        self.registry.bind_orchestration(
            orchestration_id="orch:outbox-root", agent_id="agent:root",
            grant_id="grant:root", budget_grant_id="budget:outbox-root",
            budget_ledger=ledger,
        )
        with self.assertRaisesRegex(PermissionError, "durable budget cleanup is queued"):
            self.registry.revoke_subtree(grant_id="grant:root")
        pending = self.registry.pending_budget_revocations()
        self.assertEqual(len(pending), 1)
        restarted = SQLiteAgentDelegationRegistry(database=self.path)
        result = restarted.process_budget_revocation_outbox(budget_ledger=ledger)
        self.assertEqual(result, {"processed": 1, "completed": 1, "failed": 0})
        self.assertEqual(restarted.pending_budget_revocations(), [])
        with self.assertRaises(AgentBudgetError):
            ledger.snapshot(grant_id="budget:outbox-root")

    def test_budget_revocation_outbox_retries_failure_and_records_attempt(self):
        ledger = SQLiteAgentBudgetLedger(
            database=self.path.parent / "outbox-retry-budgets.sqlite3"
        )
        ledger.register_root(
            grant_id="budget:outbox-retry",
            budget=AgentResourceBudget(20, 4, 2, 200),
        )
        self.registry.bind_orchestration(
            orchestration_id="orch:outbox-retry", agent_id="agent:root",
            grant_id="grant:root", budget_grant_id="budget:outbox-retry",
            budget_ledger=ledger,
        )
        with self.assertRaisesRegex(PermissionError, "durable budget cleanup is queued"):
            self.registry.revoke_subtree(grant_id="grant:root")
        class FailingLedger:
            def revoke_subtrees(self, *, grant_ids):
                raise RuntimeError("temporary ledger outage")
        result = self.registry.process_budget_revocation_outbox(
            budget_ledger=FailingLedger()
        )
        self.assertEqual(result, {"processed": 1, "completed": 0, "failed": 1})
        pending = self.registry.pending_budget_revocations()
        self.assertEqual(pending[0]["attempts"], 1)
        self.assertIn("temporary ledger outage", pending[0]["last_error"])
        result = self.registry.process_budget_revocation_outbox(budget_ledger=ledger)
        self.assertEqual(result, {"processed": 1, "completed": 1, "failed": 0})
        self.assertEqual(self.registry.pending_budget_revocations(), [])

    def test_outbox_active_lease_blocks_second_worker_and_expiry_recovers_job(self):
        ledger = SQLiteAgentBudgetLedger(
            database=self.path.parent / "leased-outbox-budgets.sqlite3"
        )
        ledger.register_root(
            grant_id="budget:leased",
            budget=AgentResourceBudget(20, 4, 2, 200),
        )
        self.registry.bind_orchestration(
            orchestration_id="orch:leased", agent_id="agent:root",
            grant_id="grant:root", budget_grant_id="budget:leased",
            budget_ledger=ledger,
        )
        with self.assertRaisesRegex(PermissionError, "durable budget cleanup is queued"):
            self.registry.revoke_subtree(grant_id="grant:root")
        with self.registry._connect() as db:
            db.execute(
                """UPDATE agent_budget_revocation_outbox
                   SET claimed_by='worker:other',lease_until=9999999999
                   WHERE status='pending'"""
            )
        blocked = self.registry.process_budget_revocation_outbox(budget_ledger=ledger)
        self.assertEqual(blocked, {"processed": 0, "completed": 0, "failed": 0})
        with self.registry._connect() as db:
            db.execute(
                """UPDATE agent_budget_revocation_outbox
                   SET lease_until=0 WHERE status='pending'"""
            )
        recovered = self.registry.process_budget_revocation_outbox(budget_ledger=ledger)
        self.assertEqual(recovered, {"processed": 1, "completed": 1, "failed": 0})
        self.assertEqual(self.registry.pending_budget_revocations(), [])

    def test_orchestration_binding_requires_budget_ledger_for_budget_grant(self):
        with self.assertRaisesRegex(PermissionError, "budget ledger parent verification"):
            self.registry.bind_orchestration(
                orchestration_id="orch:root-budget", agent_id="agent:root",
                grant_id="grant:root", budget_grant_id="budget:root",
            )

    def test_orchestration_binding_checks_budget_parent_against_delegation_parent(self):
        ledger_path = self.path.parent / "budgets.sqlite3"
        ledger = SQLiteAgentBudgetLedger(database=ledger_path)
        budget = AgentResourceBudget(100, 10, 5, 1000)
        ledger.register_root(grant_id="budget:root", budget=budget)
        ledger.allocate_child(
            parent_grant_id="budget:root", child_grant_id="budget:child",
            budget=AgentResourceBudget(40, 4, 2, 400),
        )
        child = make_grant(
            "grant:budget-child", "agent:budget-child", parent=self.root,
            actions=("memory.read",), resources=("memory:public",),
            issued_at=110, expires_at=180, depth=1,
        )
        self.registry.register_child(child, max_depth=3)
        self.registry.bind_orchestration(
            orchestration_id="orch:budget-root", agent_id="agent:root",
            grant_id="grant:root", budget_grant_id="budget:root",
            budget_ledger=ledger,
        )
        self.registry.bind_orchestration(
            orchestration_id="orch:budget-child", agent_id="agent:budget-child",
            grant_id="grant:budget-child", parent_orchestration_id="orch:budget-root",
            budget_grant_id="budget:child", budget_ledger=ledger,
        )
        with self.assertRaisesRegex(PermissionError, "does not match active delegation lineage"):
            self.registry.bind_orchestration(
                orchestration_id="orch:wrong-budget-child", agent_id="agent:budget-child",
                grant_id="grant:budget-child", parent_orchestration_id="orch:budget-root",
                budget_grant_id="budget:root", budget_ledger=ledger,
            )

    def test_orchestration_binding_rejects_revoked_ancestor(self):
        child = make_grant(
            "grant:binding-child", "agent:binding-child", parent=self.root,
            actions=("memory.read",), resources=("memory:public",),
            issued_at=110, expires_at=180, depth=1,
        )
        self.registry.register_child(child, max_depth=3)
        self.registry.bind_orchestration(
            orchestration_id="orch:root", agent_id="agent:root",
            grant_id="grant:root",
        )
        self.registry.revoke_subtree(grant_id="grant:root")
        with self.assertRaisesRegex(PermissionError, "inactive grant lineage"):
            self.registry.bind_orchestration(
                orchestration_id="orch:child", agent_id="agent:binding-child",
                grant_id="grant:binding-child", parent_orchestration_id="orch:root",
            )

    def test_orchestration_binding_rejects_expired_ancestor(self):
        expiring_root = make_grant(
            "grant:binding-expiring-root", "agent:binding-expiring-root",
            issued_at=100, expires_at=160,
        )
        self.registry.register_root(expiring_root)
        child = make_grant(
            "grant:binding-expiring-child", "agent:binding-expiring-child",
            parent=expiring_root, actions=("memory.read",),
            resources=("memory:public",), issued_at=110, expires_at=180, depth=1,
        )
        self.registry.register_child(child, max_depth=3)
        self.registry.bind_orchestration(
            orchestration_id="orch:expiring-root", agent_id="agent:binding-expiring-root",
            grant_id="grant:binding-expiring-root",
        )
        with patch("ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_registry.time.time", return_value=161):
            with self.assertRaisesRegex(PermissionError, "expired"):
                self.registry.bind_orchestration(
                    orchestration_id="orch:expiring-child",
                    agent_id="agent:binding-expiring-child",
                    grant_id="grant:binding-expiring-child",
                    parent_orchestration_id="orch:expiring-root",
                )

    def test_audit_events_are_hash_chained_and_append_only(self):
        self.assertEqual([e["event_type"] for e in self.registry.audit_events()],
                         ["GRANT_REGISTERED"])
        child = make_grant(
            "grant:child", "agent:child", parent=self.root,
            actions=("memory.read",), resources=("memory:public",),
            issued_at=110, expires_at=180, depth=1,
        )
        self.registry.register_child(child, max_depth=2)
        self.registry.revoke_subtree(grant_id="grant:root")
        events = self.registry.audit_events()
        self.assertEqual([e["event_type"] for e in events],
                         ["GRANT_REGISTERED", "GRANT_REGISTERED", "GRANT_REVOKED", "GRANT_REVOKED"])
        with self.registry._connect() as db:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                db.execute("UPDATE agent_delegation_audit SET event_type='X' WHERE event_id=1")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                db.execute("DELETE FROM agent_delegation_audit WHERE event_id=1")

    def test_audit_head_is_stable_and_changes_after_revocation(self):
        before = self.registry.audit_head()
        self.assertEqual(before, self.registry.audit_head())
        self.registry.revoke_subtree(grant_id="grant:root")
        after = self.registry.audit_head()
        self.assertNotEqual(before, after)
        self.assertEqual(after, self.registry.audit_head())

    def test_audit_tampering_fails_closed(self):
        with self.registry._connect() as db:
            db.execute("DROP TRIGGER agent_delegation_audit_no_update")
            db.execute("UPDATE agent_delegation_audit SET grant_id='grant:tampered' WHERE event_id=1")
        with self.assertRaisesRegex(PermissionError, "integrity"):
            self.registry.resolve_active(grant_id="grant:root")
        with self.assertRaisesRegex(PermissionError, "integrity"):
            self.registry.revoke_subtree(grant_id="grant:root")

    def test_missing_grant_cannot_be_revoked(self):
        with self.assertRaises(KeyError):
            self.registry.revoke_subtree(grant_id="grant:missing")


if __name__ == "__main__":
    unittest.main()
