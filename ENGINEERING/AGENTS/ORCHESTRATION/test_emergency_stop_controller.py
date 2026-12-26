"""Security tests for the cooperative Emergency Stop Controller."""
import unittest
from ENGINEERING.AGENTS.ORCHESTRATION.emergency_stop_controller import EmergencyStopController, EmergencyStopError
from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_context import OrchestrationContext

class EmergencyStopControllerTests(unittest.TestCase):
    def setUp(self):
        self.allowed = True
        def authorize(**_kwargs):
            return self.allowed
        self.controller = EmergencyStopController(authorize_stop=authorize, authorize_resume=authorize)
        self.context = OrchestrationContext()
        self.controller.register(self.context)

    def test_stop_cancels_registered_context(self):
        self.controller.request_stop(orchestration_id=self.context.orchestration_id, reason="operator request")
        self.assertTrue(self.context.cancellation_requested)
        with self.assertRaises(EmergencyStopError):
            self.controller.assert_running(orchestration_id=self.context.orchestration_id)

    def test_global_stop_cancels_all_registered_contexts(self):
        other = OrchestrationContext()
        self.controller.register(other)
        self.controller.request_stop(orchestration_id="*", reason="incident")
        self.assertTrue(self.context.cancellation_requested)
        self.assertTrue(other.cancellation_requested)

    def test_unauthorized_stop_is_denied(self):
        self.allowed = False
        with self.assertRaises(EmergencyStopError):
            self.controller.request_stop(orchestration_id=self.context.orchestration_id, reason="unauthorized")
        self.assertFalse(self.context.cancellation_requested)

    def test_unknown_orchestration_is_denied(self):
        with self.assertRaises(EmergencyStopError):
            self.controller.request_stop(orchestration_id="unknown", reason="stop")

    def test_resume_requires_authorization_and_fresh_context(self):
        self.controller.request_stop(orchestration_id="*", reason="incident")
        self.allowed = False
        with self.assertRaises(EmergencyStopError):
            self.controller.resume(orchestration_id="*", reason="not approved")
        self.allowed = True
        self.controller.resume(orchestration_id="*", reason="approved recovery")
        with self.assertRaises(EmergencyStopError):
            self.controller.assert_running(orchestration_id=self.context.orchestration_id)

    def test_missing_authorizer_is_rejected(self):
        with self.assertRaises(TypeError):
            EmergencyStopController(authorize_stop=None, authorize_resume=lambda **_: True)

    def test_stop_revokes_registered_budget_subtree(self):
        from ENGINEERING.CORE.IMPLEMENTATION.agent_budget_ledger import (
            AgentBudgetError, AgentResourceBudget, SQLiteAgentBudgetLedger,
        )
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as temp:
            ledger = SQLiteAgentBudgetLedger(database=Path(temp) / "ledger.sqlite")
            budget = AgentResourceBudget(10, 5, 5, 100)
            ledger.register_root(grant_id="root", budget=budget)
            ledger.allocate_child(parent_grant_id="root", child_grant_id="child", budget=budget)
            controller = EmergencyStopController(
                authorize_stop=lambda **_: True,
                authorize_resume=lambda **_: True,
                budget_ledger=ledger,
            )
            context = OrchestrationContext()
            controller.register(context, budget_grant_id="root")
            controller.request_stop(orchestration_id=context.orchestration_id, reason="incident")
            with self.assertRaises(AgentBudgetError):
                ledger.snapshot(grant_id="child")

    def test_budget_revocation_failure_does_not_prevent_cancellation(self):
        class BrokenLedger:
            def revoke_subtree(self, **_kwargs):
                raise RuntimeError("ledger unavailable")
        context = OrchestrationContext()
        controller = EmergencyStopController(
            authorize_stop=lambda **_: True, authorize_resume=lambda **_: True,
            budget_ledger=BrokenLedger(),
        )
        controller.register(context, budget_grant_id="grant")
        with self.assertRaises(EmergencyStopError):
            controller.request_stop(orchestration_id=context.orchestration_id, reason="incident")
        self.assertTrue(context.cancellation_requested)


    def test_durable_stop_survives_controller_restart_and_blocks_registration(self):
        import tempfile
        from pathlib import Path
        from ENGINEERING.AGENTS.ORCHESTRATION.durable_emergency_stop import SQLiteEmergencyStopStore
        with tempfile.TemporaryDirectory() as temp:
            store = SQLiteEmergencyStopStore(database=Path(temp) / "stop.sqlite")
            store.set_state(scope="*", stopped=True, reason="persisted incident")
            restarted = EmergencyStopController(
                authorize_stop=lambda **_: True,
                authorize_resume=lambda **_: True,
                durable_store=SQLiteEmergencyStopStore(database=Path(temp) / "stop.sqlite"),
            )
            fresh = OrchestrationContext()
            restarted.register(fresh)
            self.assertTrue(fresh.cancellation_requested)
            with self.assertRaises(EmergencyStopError):
                restarted.assert_running(orchestration_id=fresh.orchestration_id)

    def test_durable_store_failure_fails_closed_at_checkpoint(self):
        class BrokenStore:
            def is_stopped(self, **_kwargs):
                raise OSError("database unavailable")
            def set_state(self, **_kwargs):
                raise OSError("database unavailable")
        controller = EmergencyStopController(
            authorize_stop=lambda **_: True, authorize_resume=lambda **_: True,
            durable_store=BrokenStore(),
        )
        context = OrchestrationContext()
        with self.assertRaises(EmergencyStopError):
            controller.register(context)

if __name__ == "__main__":
    unittest.main()
