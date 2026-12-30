"""Adversarial tests for durable Agent resource budget accounting."""
import tempfile
import threading
import unittest
from pathlib import Path

from ENGINEERING.CORE.IMPLEMENTATION.agent_budget_ledger import (
    AgentBudgetError, AgentResourceBudget, SQLiteAgentBudgetLedger,
)


class AgentBudgetLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "budgets.sqlite3"
        self.ledger = SQLiteAgentBudgetLedger(database=self.db)
        self.root = AgentResourceBudget(100, 20, 10, 1_000_000)
        self.ledger.register_root(grant_id="root", budget=self.root)

    def tearDown(self):
        self.temp.cleanup()

    def budget(self, compute=0, tools=0, apis=0, spend=0):
        return AgentResourceBudget(compute, tools, apis, spend)

    def test_child_budget_is_reserved_from_parent(self):
        self.ledger.allocate_child(parent_grant_id="root", child_grant_id="child",
                                   budget=self.budget(60, 10, 5, 600_000))
        snapshot = self.ledger.snapshot(grant_id="root")
        self.assertEqual(snapshot["reserved"]["compute_units"], 60)
        with self.assertRaises(AgentBudgetError):
            self.ledger.allocate_child(parent_grant_id="root", child_grant_id="child2",
                                       budget=self.budget(41, 0, 0, 0))

    def test_child_consumption_cannot_exceed_its_allocation(self):
        self.ledger.allocate_child(parent_grant_id="root", child_grant_id="child",
                                   budget=self.budget(5, 2, 1, 100))
        self.ledger.consume(grant_id="child", amount=self.budget(5, 2, 1, 100))
        with self.assertRaises(AgentBudgetError):
            self.ledger.consume(grant_id="child", amount=self.budget(compute=1))

    def test_parent_consumption_respects_child_reservations(self):
        self.ledger.allocate_child(parent_grant_id="root", child_grant_id="child",
                                   budget=self.budget(compute=70))
        with self.assertRaises(AgentBudgetError):
            self.ledger.consume(grant_id="root", amount=self.budget(compute=31))

    def test_concurrent_child_allocations_cannot_oversubscribe(self):
        outcomes = []
        barrier = threading.Barrier(2)

        def allocate(name):
            barrier.wait()
            try:
                self.ledger.allocate_child(
                    parent_grant_id="root", child_grant_id=name,
                    budget=self.budget(compute=60),
                )
                outcomes.append("accepted")
            except AgentBudgetError:
                outcomes.append("denied")

        threads = [threading.Thread(target=allocate, args=(name,))
                   for name in ("child-a", "child-b")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertCountEqual(outcomes, ["accepted", "denied"])
        self.assertEqual(self.ledger.snapshot(grant_id="root")["reserved"]["compute_units"], 60)

    def test_restart_preserves_usage_and_reservations(self):
        self.ledger.allocate_child(parent_grant_id="root", child_grant_id="child",
                                   budget=self.budget(tools=4))
        self.ledger.consume(grant_id="child", amount=self.budget(tools=2))
        reopened = SQLiteAgentBudgetLedger(database=self.db)
        snap = reopened.snapshot(grant_id="child")
        self.assertEqual(snap["used"]["tool_calls"], 2)
        self.assertEqual(snap["limit"]["tool_calls"], 4)

    def test_invalid_boolean_or_negative_budget_is_rejected(self):
        for args in ((True, 0, 0, 0), (-1, 0, 0, 0)):
            with self.assertRaises(AgentBudgetError):
                AgentResourceBudget(*args)

    def test_budget_audit_is_append_only_and_verified(self):
        self.ledger.consume(grant_id="root", amount=self.budget(tools=1))
        with self.assertRaises(Exception):
            with self.ledger._connect() as db:
                db.execute("UPDATE agent_budget_audit SET event_type='FORGED' WHERE event_id=1")
        events = self.ledger.audit_events()
        self.assertEqual([event["event_type"] for event in events],
                         ["ROOT_REGISTERED", "BUDGET_CONSUMED"])


    def test_parent_cannot_spend_capacity_reserved_for_child_after_partial_use(self):
        self.ledger.allocate_child(parent_grant_id="root", child_grant_id="child",
                                   budget=self.budget(compute=80))
        self.ledger.consume(grant_id="root", amount=self.budget(compute=20))
        with self.assertRaises(AgentBudgetError):
            self.ledger.consume(grant_id="root", amount=self.budget(compute=1))

    def test_audit_tampering_is_detected_even_if_database_trigger_is_bypassed(self):
        self.ledger.consume(grant_id="root", amount=self.budget(apis=1))
        with self.ledger._connect() as db:
            db.execute("DROP TRIGGER agent_budget_audit_no_update")
            db.execute("UPDATE agent_budget_audit SET amounts_json='{}' WHERE event_id=1")
        with self.assertRaisesRegex(AgentBudgetError, "audit integrity"):
            self.ledger.audit_events()


    def test_revoke_subtree_blocks_child_and_grandchild(self):
        self.ledger.allocate_child(parent_grant_id="root", child_grant_id="child",
                                   budget=self.budget(compute=50))
        self.ledger.allocate_child(parent_grant_id="child", child_grant_id="grandchild",
                                   budget=self.budget(compute=20))
        revoked = self.ledger.revoke_subtree(grant_id="child")
        self.assertCountEqual(revoked, ["child", "grandchild"])
        for grant_id in ("child", "grandchild"):
            with self.assertRaises(AgentBudgetError):
                self.ledger.consume(grant_id=grant_id, amount=self.budget(compute=1))

    def test_budget_grant_parent_must_match_expected_delegation_parent(self):
        self.ledger.allocate_child(
            parent_grant_id="root", child_grant_id="child",
            budget=self.budget(compute=10),
        )
        self.ledger.assert_parent(
            grant_id="child", expected_parent_grant_id="root",
        )
        with self.assertRaisesRegex(AgentBudgetError, "parent does not match"):
            self.ledger.assert_parent(
                grant_id="child", expected_parent_grant_id="other-root",
            )

    def test_budget_parent_check_rejects_revoked_lineage(self):
        self.ledger.allocate_child(
            parent_grant_id="root", child_grant_id="child",
            budget=self.budget(compute=10),
        )
        self.ledger.revoke_subtree(grant_id="root")
        with self.assertRaisesRegex(AgentBudgetError, "unavailable"):
            self.ledger.assert_parent(
                grant_id="child", expected_parent_grant_id="root",
            )

    def test_revoking_unknown_grant_fails_closed(self):
        with self.assertRaises(AgentBudgetError):
            self.ledger.revoke_subtree(grant_id="missing")


if __name__ == "__main__":
    unittest.main()
