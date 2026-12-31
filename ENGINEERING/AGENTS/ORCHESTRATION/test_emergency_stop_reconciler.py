"""Crash recovery tests for Emergency Stop revocation outbox."""
import tempfile, unittest
from pathlib import Path
from ENGINEERING.AGENTS.ORCHESTRATION.durable_emergency_stop import SQLiteEmergencyStopStore
from ENGINEERING.AGENTS.ORCHESTRATION.emergency_stop_reconciler import EmergencyStopReconciler
from ENGINEERING.CORE.IMPLEMENTATION.agent_budget_ledger import AgentResourceBudget, SQLiteAgentBudgetLedger, AgentBudgetError

class EmergencyStopReconcilerTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        root=Path(self.temp.name)
        self.store=SQLiteEmergencyStopStore(database=root/"stop.sqlite")
        self.ledger=SQLiteAgentBudgetLedger(database=root/"budget.sqlite")
        budget=AgentResourceBudget(20,10,10,1000)
        self.ledger.register_root(grant_id="root",budget=budget)
        self.ledger.allocate_child(parent_grant_id="root",child_grant_id="child",budget=AgentResourceBudget(5,2,2,100))
    def tearDown(self): self.temp.cleanup()
    def test_outbox_survives_restart_and_revokes_entire_subtree(self):
        self.store.set_state(scope="orch-1",stopped=True,reason="incident",budget_grant_ids=("root",))
        reopened=SQLiteEmergencyStopStore(database=self.store.database)
        result=EmergencyStopReconciler(durable_store=reopened,budget_ledger=self.ledger).reconcile()
        self.assertEqual(result["completed"],["root"])
        with self.assertRaises(AgentBudgetError): self.ledger.snapshot(grant_id="root")
        self.assertEqual(reopened.pending_budget_revocations(),())
    def test_retry_after_ledger_failure(self):
        self.store.set_state(scope="orch-1",stopped=True,reason="incident",budget_grant_ids=("root",))
        class FlakyLedger:
            def __init__(self,real): self.real=real; self.fail=True
            def revoke_subtree(self,**kwargs):
                if self.fail: raise OSError("temporary failure")
                return self.real.revoke_subtree(**kwargs)
        flaky=FlakyLedger(self.ledger)
        reconciler=EmergencyStopReconciler(durable_store=self.store,budget_ledger=flaky)
        first=reconciler.reconcile()
        self.assertEqual(len(first["failed"]),1)
        self.assertEqual(len(self.store.pending_budget_revocations()),1)
        flaky.fail=False
        second=reconciler.reconcile()
        self.assertEqual(second["completed"],["root"])
        self.assertEqual(self.store.pending_budget_revocations(),())
    def test_dispatch_reconcile_requires_verifiable_provider_evidence(self):
        self.store.admit_dispatch(scopes=("*", "worker-a"), execution_id="exec-unknown")
        without_verifier=EmergencyStopReconciler(
            durable_store=self.store, budget_ledger=self.ledger,
        ).reconcile()
        self.assertEqual(
            without_verifier["dispatch_results"],
            [{"execution_id": "exec-unknown", "outcome": "verification_required"}],
        )
        self.assertEqual(len(self.store.unresolved_dispatches()), 1)

    def test_verified_completed_dispatch_is_recorded_without_replay(self):
        self.store.admit_dispatch(scopes=("*", "worker-a"), execution_id="exec-done")
        calls=[]
        def verifier(**kwargs):
            calls.append(kwargs["execution_id"])
            return {"outcome": "completed", "evidence_ref": "provider:receipt:123"}
        result=EmergencyStopReconciler(
            durable_store=self.store, budget_ledger=self.ledger,
            outcome_verifier=verifier,
        ).reconcile()
        self.assertEqual(calls, ["exec-done"])
        self.assertEqual(result["dispatch_results"][0]["outcome"], "completed")
        self.assertEqual(self.store.unresolved_dispatches(), ())
        self.assertEqual(self.store.dispatch_reconciliations()[0]["evidence_ref"], "provider:receipt:123")

    def test_verified_not_executed_permits_retry_decision_but_never_replays(self):
        self.store.admit_dispatch(scopes=("*", "worker-a"), execution_id="exec-not-run")
        called=[]
        def verifier(**kwargs):
            return {"outcome": "not_executed", "evidence_ref": "provider:lookup:456"}
        result=EmergencyStopReconciler(
            durable_store=self.store, budget_ledger=self.ledger,
            outcome_verifier=verifier,
        ).reconcile()
        self.assertEqual(result["dispatch_results"][0]["retry_permitted"], "true")
        self.assertEqual(called, [])
        self.assertEqual(self.store.unresolved_dispatches(), ())
        self.assertEqual(self.store.dispatch_reconciliations()[0]["outcome"], "not_executed")

    def test_reconciliation_finalization_is_atomic_and_rejects_second_verdict(self):
        self.store.admit_dispatch(scopes=("*", "worker-a"), execution_id="exec-atomic")
        self.store.finalize_dispatch_reconciliation(
            execution_id="exec-atomic", outcome="completed",
            evidence_ref="provider:receipt:atomic",
        )
        self.assertEqual(self.store.unresolved_dispatches(), ())
        self.assertEqual(
            self.store.dispatch_reconciliations()[0]["outcome"], "completed"
        )
        with self.assertRaises(Exception):
            self.store.finalize_dispatch_reconciliation(
                execution_id="exec-atomic", outcome="unknown",
                evidence_ref="provider:receipt:conflict",
            )

    def test_unknown_or_missing_evidence_never_marks_execution_completed(self):
        self.store.admit_dispatch(scopes=("*", "worker-a"), execution_id="exec-no-proof")
        def verifier(**kwargs):
            return {"outcome": "completed", "evidence_ref": ""}
        result=EmergencyStopReconciler(
            durable_store=self.store, budget_ledger=self.ledger,
            outcome_verifier=verifier,
        ).reconcile()
        self.assertEqual(len(result["failed"]), 1)
        self.assertEqual(len(self.store.unresolved_dispatches()), 1)

    def test_stop_and_outbox_are_committed_together(self):
        self.store.set_state(scope="*",stopped=True,reason="all agents",budget_grant_ids=("root",))
        self.assertTrue(self.store.is_stopped(scope="*"))
        self.assertEqual([x["grant_id"] for x in self.store.pending_budget_revocations()],["root"])
if __name__=="__main__": unittest.main()
