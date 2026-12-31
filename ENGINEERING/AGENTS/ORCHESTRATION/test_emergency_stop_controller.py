"""Security tests for the cooperative Emergency Stop Controller."""
import unittest
from unittest.mock import patch
from ENGINEERING.AGENTS.ORCHESTRATION.emergency_stop_controller import EmergencyStopController, EmergencyStopError
from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_context import OrchestrationContext

class EmergencyStopControllerTests(unittest.TestCase):
    def setUp(self):
        # Delegation fixtures in this suite use synthetic Unix timestamps.
        self._clock = patch(
            "ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_registry.time.time",
            return_value=150,
        )
        self._clock.start()
        self.addCleanup(self._clock.stop)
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

    def test_budget_grant_requires_trusted_ledger_at_registration(self):
        context = OrchestrationContext()
        with self.assertRaisesRegex(EmergencyStopError, "trusted budget ledger"):
            self.controller.register(context, budget_grant_id="budget:unverified")

    def test_budget_checkpoint_rejects_inactive_budget_ancestor(self):
        from ENGINEERING.CORE.IMPLEMENTATION.agent_budget_ledger import (
            AgentBudgetError, AgentResourceBudget, SQLiteAgentBudgetLedger,
        )
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as temp:
            ledger = SQLiteAgentBudgetLedger(database=Path(temp) / "ledger.sqlite")
            limit = AgentResourceBudget(10, 5, 5, 100)
            ledger.register_root(grant_id="budget:root", budget=limit)
            ledger.allocate_child(
                parent_grant_id="budget:root", child_grant_id="budget:child",
                budget=AgentResourceBudget(5, 2, 2, 50),
            )
            controller = EmergencyStopController(
                authorize_stop=lambda **_: True, authorize_resume=lambda **_: True,
                budget_ledger=ledger,
            )
            context = OrchestrationContext()
            controller.register(context, budget_grant_id="budget:child")
            self.assertEqual(
                controller.consume_budget(
                    orchestration_id=context.orchestration_id,
                    amount=AgentResourceBudget(1, 1, 0, 0),
                )["tool_calls"], 1,
            )
            ledger.revoke_subtree(grant_id="budget:root")
            with self.assertRaisesRegex(EmergencyStopError, "budget authority"):
                controller.assert_running(orchestration_id=context.orchestration_id)
            with self.assertRaisesRegex(EmergencyStopError, "budget authority"):
                controller.consume_budget(
                    orchestration_id=context.orchestration_id,
                    amount=AgentResourceBudget(1, 0, 0, 0),
                )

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

    def test_durable_lineage_restores_fresh_contexts_after_restart(self):
        import tempfile
        from pathlib import Path
        from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_grant import AgentDelegationGrant
        from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_registry import SQLiteAgentDelegationRegistry

        with tempfile.TemporaryDirectory() as temp:
            registry = SQLiteAgentDelegationRegistry(database=Path(temp) / "lineage.sqlite")
            root = AgentDelegationGrant(
                grant_id="restore:root", parent_grant_id=None,
                principal_id="principal:restore", parent_agent_id=None,
                child_agent_id="agent:restore-root", task_id="task:restore",
                actions=("agent.delegate", "resource.read"), resources=("resource:restore",),
                issued_at=100, expires_at=300, depth=0, can_delegate=True,
            )
            child = AgentDelegationGrant(
                grant_id="restore:child", parent_grant_id="restore:root",
                principal_id="principal:restore", parent_agent_id="agent:restore-root",
                child_agent_id="agent:restore-child", task_id="task:restore",
                actions=("resource.read",), resources=("resource:restore",),
                issued_at=110, expires_at=250, depth=1, can_delegate=False,
            )
            registry.register_root(root)
            registry.register_child(child, max_depth=2)
            first = OrchestrationContext(orchestration_id="orchestration:root")
            second = OrchestrationContext(orchestration_id="orchestration:child")
            registry.bind_orchestration(
                orchestration_id=first.orchestration_id,
                agent_id="agent:restore-root", grant_id="restore:root",
            )
            registry.bind_orchestration(
                orchestration_id=second.orchestration_id,
                agent_id="agent:restore-child", grant_id="restore:child",
                parent_orchestration_id=first.orchestration_id,
            )
            restarted = EmergencyStopController(
                authorize_stop=lambda **_: True,
                authorize_resume=lambda **_: True,
                delegation_registry=SQLiteAgentDelegationRegistry(
                    database=Path(temp) / "lineage.sqlite"
                ),
            )
            created = []
            def factory(*, orchestration_id, agent_id):
                context = OrchestrationContext(orchestration_id=orchestration_id)
                created.append((orchestration_id, agent_id, context))
                return context
            restored = restarted.restore_orchestration_bindings(
                context_factory=factory, authorize_restore=lambda **_: True,
            )
            self.assertEqual(set(restored), {"orchestration:root", "orchestration:child"})
            self.assertEqual(len(created), 2)
            for orchestration_id in restored:
                restarted.assert_running(orchestration_id=orchestration_id)

    def test_restore_fails_closed_when_a_persisted_grant_is_revoked(self):
        import tempfile
        from pathlib import Path
        from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_grant import AgentDelegationGrant
        from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_registry import SQLiteAgentDelegationRegistry

        with tempfile.TemporaryDirectory() as temp:
            registry = SQLiteAgentDelegationRegistry(database=Path(temp) / "lineage.sqlite")
            root = AgentDelegationGrant(
                grant_id="revoked:root", parent_grant_id=None,
                principal_id="principal:restore", parent_agent_id=None,
                child_agent_id="agent:revoked-root", task_id="task:restore",
                actions=("agent.delegate",), resources=("resource:restore",),
                issued_at=100, expires_at=300, depth=0, can_delegate=True,
            )
            registry.register_root(root)
            registry.bind_orchestration(
                orchestration_id="orchestration:revoked",
                agent_id="agent:revoked-root", grant_id="revoked:root",
            )
            registry.revoke_subtree(grant_id="revoked:root")
            controller = EmergencyStopController(
                authorize_stop=lambda **_: True,
                authorize_resume=lambda **_: True,
                delegation_registry=registry,
            )
            with self.assertRaises(EmergencyStopError):
                controller.restore_orchestration_bindings(
                    context_factory=lambda **kwargs: OrchestrationContext(
                        orchestration_id=kwargs["orchestration_id"]
                    ),
                    authorize_restore=lambda **_: True,
                )
            self.assertEqual(controller._contexts, {})

    def test_restore_requires_fresh_authorization_and_denial_creates_no_context(self):
        import tempfile
        from pathlib import Path
        from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_grant import AgentDelegationGrant
        from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_registry import SQLiteAgentDelegationRegistry

        with tempfile.TemporaryDirectory() as temp:
            registry = SQLiteAgentDelegationRegistry(database=Path(temp) / "lineage.sqlite")
            root = AgentDelegationGrant(
                grant_id="fresh:root", parent_grant_id=None,
                principal_id="principal:fresh", parent_agent_id=None,
                child_agent_id="agent:fresh-root", task_id="task:fresh",
                actions=("agent.delegate", "resource.read"), resources=("resource:fresh",),
                issued_at=100, expires_at=300, depth=0, can_delegate=True,
            )
            registry.register_root(root)
            registry.bind_orchestration(
                orchestration_id="orchestration:fresh",
                agent_id="agent:fresh-root", grant_id="fresh:root",
            )
            controller = EmergencyStopController(
                authorize_stop=lambda **_: True, authorize_resume=lambda **_: True,
                delegation_registry=SQLiteAgentDelegationRegistry(
                    database=Path(temp) / "lineage.sqlite"
                ),
            )
            with self.assertRaisesRegex(EmergencyStopError, "fresh recovery authorization denied"):
                controller.restore_orchestration_bindings(
                    context_factory=lambda **kwargs: OrchestrationContext(
                        orchestration_id=kwargs["orchestration_id"]
                    ),
                    authorize_restore=lambda **_: False,
                )
            self.assertEqual(controller._contexts, {})

    def test_context_factory_identity_mismatch_cancels_unregistered_context(self):
        import tempfile
        from pathlib import Path
        from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_grant import AgentDelegationGrant
        from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_registry import SQLiteAgentDelegationRegistry

        with tempfile.TemporaryDirectory() as temp:
            registry = SQLiteAgentDelegationRegistry(database=Path(temp) / "lineage.sqlite")
            root = AgentDelegationGrant(
                grant_id="identity:root", parent_grant_id=None,
                principal_id="principal:identity", parent_agent_id=None,
                child_agent_id="agent:identity-root", task_id="task:identity",
                actions=("agent.delegate",), resources=("resource:identity",),
                issued_at=100, expires_at=300, depth=0, can_delegate=True,
            )
            registry.register_root(root)
            registry.bind_orchestration(
                orchestration_id="identity:persisted",
                agent_id="agent:identity-root", grant_id="identity:root",
            )
            controller = EmergencyStopController(
                authorize_stop=lambda **_: True, authorize_resume=lambda **_: True,
                delegation_registry=SQLiteAgentDelegationRegistry(
                    database=Path(temp) / "lineage.sqlite"
                ),
            )
            created = []
            def wrong_factory(**_kwargs):
                context = OrchestrationContext(orchestration_id="identity:wrong")
                created.append(context)
                return context
            with self.assertRaisesRegex(EmergencyStopError, "did not preserve persisted"):
                controller.restore_orchestration_bindings(
                    context_factory=wrong_factory, authorize_restore=lambda **_: True,
                )
            self.assertEqual(controller._contexts, {})
            self.assertTrue(created[0].cancellation_requested)

    def test_child_recovery_denial_rolls_back_parent_context(self):
        import tempfile
        from pathlib import Path
        from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_grant import AgentDelegationGrant
        from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_registry import SQLiteAgentDelegationRegistry

        with tempfile.TemporaryDirectory() as temp:
            db_path = Path(temp) / "lineage.sqlite"
            registry = SQLiteAgentDelegationRegistry(database=db_path)
            root = AgentDelegationGrant(
                grant_id="rollback:root", parent_grant_id=None,
                principal_id="principal:rollback", parent_agent_id=None,
                child_agent_id="agent:rollback-root", task_id="task:rollback",
                actions=("agent.delegate", "resource.read"), resources=("resource:rollback",),
                issued_at=100, expires_at=300, depth=0, can_delegate=True,
            )
            child = AgentDelegationGrant(
                grant_id="rollback:child", parent_grant_id="rollback:root",
                principal_id="principal:rollback", parent_agent_id="agent:rollback-root",
                child_agent_id="agent:rollback-child", task_id="task:rollback",
                actions=("resource.read",), resources=("resource:rollback",),
                issued_at=110, expires_at=250, depth=1, can_delegate=False,
            )
            registry.register_root(root)
            registry.register_child(child, max_depth=2)
            registry.bind_orchestration(
                orchestration_id="rollback:parent", agent_id="agent:rollback-root",
                grant_id="rollback:root",
            )
            registry.bind_orchestration(
                orchestration_id="rollback:child", agent_id="agent:rollback-child",
                grant_id="rollback:child", parent_orchestration_id="rollback:parent",
            )
            controller = EmergencyStopController(
                authorize_stop=lambda **_: True, authorize_resume=lambda **_: True,
                delegation_registry=SQLiteAgentDelegationRegistry(database=db_path),
            )
            created = []
            def factory(*, orchestration_id, agent_id):
                context = OrchestrationContext(orchestration_id=orchestration_id)
                created.append(context)
                return context
            def authorize(**kwargs):
                return kwargs["orchestration_id"] == "rollback:parent"
            with self.assertRaisesRegex(EmergencyStopError, "fresh recovery authorization denied"):
                controller.restore_orchestration_bindings(
                    context_factory=factory, authorize_restore=authorize,
                )
            self.assertEqual(controller._contexts, {})
            self.assertEqual(controller._parents, {})
            self.assertEqual(controller._children, {})
            self.assertTrue(created[0].cancellation_requested)

    def test_running_checkpoint_denies_revoked_ancestor_grant(self):
        import tempfile
        from pathlib import Path
        from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_grant import AgentDelegationGrant
        from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_registry import SQLiteAgentDelegationRegistry

        with tempfile.TemporaryDirectory() as temp:
            registry = SQLiteAgentDelegationRegistry(database=Path(temp) / "lineage.sqlite")
            root = AgentDelegationGrant(
                grant_id="checkpoint:root", parent_grant_id=None,
                principal_id="principal:checkpoint", parent_agent_id=None,
                child_agent_id="agent:checkpoint-root", task_id="task:checkpoint",
                actions=("agent.delegate", "resource.read"), resources=("resource:checkpoint",),
                issued_at=100, expires_at=300, depth=0, can_delegate=True,
            )
            child = AgentDelegationGrant(
                grant_id="checkpoint:child", parent_grant_id="checkpoint:root",
                principal_id="principal:checkpoint", parent_agent_id="agent:checkpoint-root",
                child_agent_id="agent:checkpoint-child", task_id="task:checkpoint",
                actions=("resource.read",), resources=("resource:checkpoint",),
                issued_at=110, expires_at=250, depth=1, can_delegate=False,
            )
            registry.register_root(root)
            registry.register_child(child, max_depth=2)
            parent = OrchestrationContext(orchestration_id="checkpoint:parent")
            child_context = OrchestrationContext(orchestration_id="checkpoint:child")
            controller = EmergencyStopController(
                authorize_stop=lambda **_: True, authorize_resume=lambda **_: True,
                delegation_registry=registry,
            )
            controller.register(parent, agent_id="agent:checkpoint-root", delegation_grant_id="checkpoint:root")
            controller.register(
                child_context, agent_id="agent:checkpoint-child",
                delegation_grant_id="checkpoint:child",
                parent_orchestration_id=parent.orchestration_id,
            )
            registry.revoke_subtree(grant_id="checkpoint:root")
            with self.assertRaisesRegex(EmergencyStopError, "delegation authority"):
                controller.assert_running(orchestration_id=child_context.orchestration_id)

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
                actions=("agent.delegate", "memory.read"), resources=("memory:public",),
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
            def snapshot(self, **_kwargs):
                return {"status": "active"}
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



    def test_status_snapshot_reports_local_and_global_stop_state(self):
        snapshot = self.controller.status_snapshot()
        self.assertFalse(snapshot["global_stop_active"])
        self.assertEqual(
            snapshot["registered_orchestrations"],
            (self.context.orchestration_id,),
        )
        self.assertEqual(snapshot["stopped_orchestrations"], ())

        self.controller.request_stop(orchestration_id="*", reason="operator incident")
        snapshot = self.controller.status_snapshot()
        self.assertTrue(snapshot["global_stop_active"])
        self.assertEqual(snapshot["global_stop_reason"], "operator incident")
        self.assertIn(
            self.context.orchestration_id,
            snapshot["cancelled_orchestrations"],
        )

    def test_status_snapshot_fails_closed_when_durable_store_is_unavailable(self):
        class UnavailableStopStore:
            unavailable = False

            def is_stopped(self, *, scope):
                if self.unavailable:
                    raise OSError("database unavailable")
                return False

            def set_state(self, *, scope, stopped, reason=None):
                if self.unavailable:
                    raise OSError("database unavailable")

        store = UnavailableStopStore()
        controller = EmergencyStopController(
            authorize_stop=lambda **_: True,
            authorize_resume=lambda **_: True,
            durable_store=store,
        )
        context = OrchestrationContext()
        controller.register(context)
        store.unavailable = True
        with self.assertRaisesRegex(EmergencyStopError, "status is unknown"):
            controller.status_snapshot()


    def test_emergency_stop_invalidates_pending_capabilities_for_target(self):
        class CapabilityService:
            def __init__(self):
                self.reasons = []
            def invalidate_pending_invocations(self, *, reason):
                self.reasons.append(reason)
                return 3

        service = CapabilityService()
        context = OrchestrationContext()
        self.controller.register(context, capability_service=service)
        self.controller.request_stop(
            orchestration_id=context.orchestration_id,
            reason="operator incident",
        )
        self.assertTrue(context.cancellation_requested)
        self.assertEqual(service.reasons, ["emergency_stop:operator incident"])

    def test_global_emergency_stop_invalidates_each_registered_capability_service(self):
        class CapabilityService:
            def __init__(self):
                self.calls = []
            def invalidate_pending_invocations(self, *, reason):
                self.calls.append(reason)
                return 1

        first_service, second_service = CapabilityService(), CapabilityService()
        first, second = OrchestrationContext(), OrchestrationContext()
        self.controller.register(first, capability_service=first_service)
        self.controller.register(second, capability_service=second_service)
        self.controller.request_stop(orchestration_id="*", reason="global incident")
        self.assertEqual(first_service.calls, ["emergency_stop:global incident"])
        self.assertEqual(second_service.calls, ["emergency_stop:global incident"])
        self.assertTrue(first.cancellation_requested)
        self.assertTrue(second.cancellation_requested)

    def test_emergency_stop_invalidation_failure_is_reported_after_cancellation(self):
        class BrokenCapabilityService:
            def invalidate_pending_invocations(self, *, reason):
                raise OSError("capability store unavailable")

        context = OrchestrationContext()
        self.controller.register(context, capability_service=BrokenCapabilityService())
        with self.assertRaisesRegex(EmergencyStopError, "durable revocation steps failed"):
            self.controller.request_stop(
                orchestration_id=context.orchestration_id,
                reason="invalidation failure",
            )
        self.assertTrue(context.cancellation_requested)
        with self.assertRaises(EmergencyStopError):
            self.controller.assert_running(orchestration_id=context.orchestration_id)


    def test_stop_linearizes_after_inflight_protected_dispatch(self):
        import threading
        import time

        context = OrchestrationContext()
        controller = EmergencyStopController(
            authorize_stop=lambda **_: True,
            authorize_resume=lambda **_: True,
        )
        controller.register(context)
        operation_started = threading.Event()
        release_operation = threading.Event()
        stop_returned = threading.Event()
        outcomes = []

        def protected_operation():
            operation_started.set()
            if not release_operation.wait(timeout=3):
                raise AssertionError("test operation release timed out")
            return "completed"

        def dispatch():
            outcomes.append(controller.execute_if_running(
                orchestration_id=context.orchestration_id,
                operation=protected_operation,
            ))

        def stop():
            controller.request_stop(
                orchestration_id=context.orchestration_id,
                reason="deterministic race test",
            )
            stop_returned.set()

        worker = threading.Thread(target=dispatch)
        worker.start()
        self.assertTrue(operation_started.wait(timeout=2))
        stopper = threading.Thread(target=stop)
        stopper.start()
        time.sleep(0.05)
        self.assertFalse(
            stop_returned.is_set(),
            "STOP must not report completion while protected dispatch is in flight",
        )
        release_operation.set()
        worker.join(timeout=2)
        stopper.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertFalse(stopper.is_alive())
        self.assertEqual(outcomes, ["completed"])
        self.assertTrue(stop_returned.is_set())
        with self.assertRaises(EmergencyStopError):
            controller.execute_if_running(
                orchestration_id=context.orchestration_id,
                operation=lambda: self.fail("operation dispatched after STOP"),
            )

if __name__ == "__main__":
    unittest.main()