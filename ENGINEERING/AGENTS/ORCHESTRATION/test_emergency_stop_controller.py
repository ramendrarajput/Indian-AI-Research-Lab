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

    def test_parent_stop_cancels_registered_descendants_and_revokes_grant_lineage(self):
        import tempfile
        from pathlib import Path
        from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_grant import AgentDelegationGrant
        from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_registry import SQLiteAgentDelegationRegistry

        with tempfile.TemporaryDirectory() as temp:
            registry = SQLiteAgentDelegationRegistry(
                database=Path(temp) / "delegations.sqlite",
            )
            root = AgentDelegationGrant(
                grant_id="grant:root", parent_grant_id=None,
                principal_id="principal:one", parent_agent_id=None,
                child_agent_id="agent:root", task_id="task:one",
                actions=("agent.delegate", "memory.read"),
                resources=("memory:public",), issued_at=100, expires_at=300,
                depth=0, can_delegate=True,
            )
            child = AgentDelegationGrant(
                grant_id="grant:child", parent_grant_id="grant:root",
                principal_id="principal:one", parent_agent_id="agent:root",
                child_agent_id="agent:child", task_id="task:one",
                actions=("memory.read",), resources=("memory:public",),
                issued_at=110, expires_at=250, depth=1, can_delegate=False,
            )
            registry.register_root(root)
            registry.register_child(child, max_depth=2)
            controller = EmergencyStopController(
                authorize_stop=lambda **_: True,
                authorize_resume=lambda **_: True,
                delegation_registry=registry,
            )
            parent_context = OrchestrationContext()
            child_context = OrchestrationContext()
            controller.register(
                parent_context, agent_id="agent:root",
                delegation_grant_id="grant:root",
            )
            controller.register(
                child_context, agent_id="agent:child",
                delegation_grant_id="grant:child",
                parent_orchestration_id=parent_context.orchestration_id,
            )
            controller.request_stop(
                orchestration_id=parent_context.orchestration_id,
                reason="parent incident",
            )
            self.assertTrue(parent_context.cancellation_requested)
            self.assertTrue(child_context.cancellation_requested)
            with self.assertRaisesRegex(PermissionError, "revoked"):
                registry.resolve_active(grant_id="grant:child")

    def test_global_stop_revokes_all_independent_delegation_roots(self):
        from types import SimpleNamespace

        class Registry:
            def __init__(self):
                self.active = {"root:a", "root:b"}
                self.revoked = []
            def resolve_active(self, *, grant_id):
                if grant_id not in self.active:
                    raise PermissionError("revoked")
                return SimpleNamespace(
                    grant_id=grant_id,
                    parent_grant_id=None,
                    child_agent_id="agent:" + grant_id,
                    depth=0,
                )
            def revoke_subtree(self, *, grant_id):
                self.revoked.append(grant_id)
                self.active.discard(grant_id)

        registry = Registry()
        controller = EmergencyStopController(
            authorize_stop=lambda **_: True,
            authorize_resume=lambda **_: True,
            delegation_registry=registry,
        )
        first, second = OrchestrationContext(), OrchestrationContext()
        controller.register(first, agent_id="agent:root:a", delegation_grant_id="root:a")
        controller.register(second, agent_id="agent:root:b", delegation_grant_id="root:b")
        controller.request_stop(orchestration_id="*", reason="global incident")
        self.assertEqual(set(registry.revoked), {"root:a", "root:b"})
        self.assertTrue(first.cancellation_requested)
        self.assertTrue(second.cancellation_requested)

    def test_child_registration_rejects_unrelated_parent_grant(self):
        import tempfile
        from pathlib import Path
        from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_grant import AgentDelegationGrant
        from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_registry import SQLiteAgentDelegationRegistry

        with tempfile.TemporaryDirectory() as temp:
            registry = SQLiteAgentDelegationRegistry(database=Path(temp) / "delegations.sqlite")
            root = AgentDelegationGrant(
                grant_id="grant:root", parent_grant_id=None,
                principal_id="principal:one", parent_agent_id=None,
                child_agent_id="agent:root", task_id="task:one",
                actions=("agent.delegate",), resources=("memory:public",),
                issued_at=100, expires_at=300, depth=0, can_delegate=True,
            )
            registry.register_root(root)
            controller = EmergencyStopController(
                authorize_stop=lambda **_: True, authorize_resume=lambda **_: True,
                delegation_registry=registry,
            )
            parent = OrchestrationContext()
            unrelated = OrchestrationContext()
            controller.register(parent, agent_id="agent:root", delegation_grant_id="grant:root")
            controller.register(unrelated)
            child = OrchestrationContext()
            child_grant = AgentDelegationGrant(
                grant_id="grant:child", parent_grant_id="grant:root",
                principal_id="principal:one", parent_agent_id="agent:root",
                child_agent_id="agent:child", task_id="task:one",
                actions=("memory.read",), resources=("memory:public",),
                issued_at=110, expires_at=250, depth=1, can_delegate=False,
            )
            registry.register_child(child_grant, max_depth=2)
            with self.assertRaisesRegex(EmergencyStopError, "does not descend"):
                controller.register(
                    child, agent_id="agent:child", delegation_grant_id="grant:child",
                    parent_orchestration_id=unrelated.orchestration_id,
                )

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
