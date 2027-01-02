"""Runtime and SAEL integration tests for Agent capability service."""
import unittest

from ENGINEERING.CORE.IMPLEMENTATION.agent_capability import (
    AgentCapabilityAuthority, CapabilityError,
)
from ENGINEERING.CORE.IMPLEMENTATION.agent_capability_service import AgentCapabilityService
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import (
    AuthorizationDecision, Principal,
)


class Registry:
    def __init__(self):
        self.active = True
        self.calls = []
        self.listeners = {}

    def register_terminal_listener(self, *, session_id, callback):
        self.listeners.setdefault(session_id, []).append(callback)

    def terminate(self, *, session_id, event="REVOKED"):
        self.active = False
        for callback in tuple(self.listeners.pop(session_id, ())):
            callback(session_id=session_id, event=event)

    def assert_active(self, *, session_id, principal_id):
        self.calls.append((session_id, principal_id))
        if not self.active:
            raise PermissionError("session revoked")


class Security:
    def __init__(self):
        self.allowed = True
        self.calls = []

    def authorize(self, request):
        self.calls.append(request)
        return AuthorizationDecision(
            self.allowed, "test", request.principal.principal_id,
            request.action, request.resource,
        )


class AgentCapabilityServiceTests(unittest.TestCase):
    def setUp(self):
        self.clock = [500]
        self.authority = AgentCapabilityAuthority(
            secret=b"k" * 32, clock=lambda: self.clock[0],
        )
        self.principal = Principal("principal:trusted", frozenset({"memory.read"}), True)
        self.security = Security()
        self.registry = Registry()
        self.service = AgentCapabilityService(
            authority=self.authority, principal=self.principal,
            security_manager=self.security, session_registry=self.registry,
            session_id="runtime-session",
        )
        self.scope = dict(agent_id="agent:one", action="memory.read", resource="memory:public")

    def _envelope_fixture(self):
        from types import SimpleNamespace

        class AgentRegistry:
            def __init__(self, agent):
                self.agent = agent
            def assert_registered(self, agent_id, candidate):
                if agent_id != "agent:envelope" or candidate is not self.agent:
                    raise PermissionError("unregistered Agent")

        agent = SimpleNamespace(identity=SimpleNamespace(uid="agent:envelope"))
        service = AgentCapabilityService(
            authority=self.authority, principal=self.principal,
            security_manager=self.security, session_registry=self.registry,
            session_id="runtime-session", agent_registry=AgentRegistry(agent),
        )
        token = self.authority.issue(
            principal_id=self.principal.principal_id,
            agent_id="agent:envelope", action="agent.execute",
            resource="task:calculator", task_id="task:envelope",
        )
        kwargs = dict(
            agent=agent, capability_token=token, task_id="task:envelope",
            delegation_token=None, orchestration_id="orch:envelope",
            operation_id="calculator.add",
            arguments={"left": 2, "right": 3},
            capability_resource="task:calculator",
        )
        return service, agent, kwargs

    def test_runtime_invocation_envelope_is_one_use_and_replay_is_rejected(self):
        service, agent, issue_kwargs = self._envelope_fixture()
        envelope = service.issue_execution_envelope(**issue_kwargs)
        consume_kwargs = dict(
            agent=agent, orchestration_id="orch:envelope",
            operation_id="calculator.add", arguments={"left": 2, "right": 3},
        )
        attribution = service.consume_execution_envelope(envelope, **consume_kwargs)
        self.assertEqual(attribution["agent_id"], "agent:envelope")
        self.assertEqual(attribution["task_id"], "task:envelope")
        with self.assertRaisesRegex(PermissionError, "unknown, forged, or already consumed"):
            service.consume_execution_envelope(envelope, **consume_kwargs)


    def test_runtime_session_revocation_eagerly_burns_pending_envelope(self):
        service, agent, issue_kwargs = self._envelope_fixture()
        envelope = service.issue_execution_envelope(**issue_kwargs)
        self.assertEqual(len(service._pending_invocations), 1)

        self.registry.terminate(session_id="runtime-session", event="REVOKED")

        self.assertEqual(len(service._pending_invocations), 0)
        with self.assertRaisesRegex(
            PermissionError, "unknown, forged, or already consumed"
        ):
            service.consume_execution_envelope(
                envelope, agent=agent, orchestration_id="orch:envelope",
                operation_id="calculator.add", arguments={"left": 2, "right": 3},
            )


    def test_concurrent_invocation_envelope_consumption_has_exactly_one_winner(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        service, agent, issue_kwargs = self._envelope_fixture()
        envelope = service.issue_execution_envelope(**issue_kwargs)
        barrier = Barrier(2)

        def consume():
            barrier.wait(timeout=5)
            try:
                return service.consume_execution_envelope(
                    envelope, agent=agent, orchestration_id="orch:envelope",
                    operation_id="calculator.add", arguments={"left": 2, "right": 3},
                )
            except PermissionError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: consume(), range(2)))
        winners = [result for result in results if result is not None]
        self.assertEqual(len(winners), 1)
        self.assertEqual(winners[0]["agent_id"], "agent:envelope")

    def test_revoked_durable_delegation_blocks_previously_issued_envelope(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from types import SimpleNamespace
        from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_grant import AgentDelegationGrant
        from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_registry import SQLiteAgentDelegationRegistry

        class AgentRegistry:
            def assert_registered(self, agent_id, candidate):
                if agent_id != "agent:delegated" or candidate is not agent:
                    raise PermissionError("unregistered Agent")

        agent = SimpleNamespace(identity=SimpleNamespace(uid="agent:delegated"))
        grant = AgentDelegationGrant(
            grant_id="grant:revocation-test", parent_grant_id=None,
            principal_id=self.principal.principal_id, parent_agent_id=None,
            child_agent_id="agent:delegated", task_id="task:revocation",
            actions=("agent.execute",), resources=("task:calculator",),
            issued_at=400, expires_at=900, depth=0, can_delegate=False,
        )
        signed_grant = self.authority.sign_delegation_grant(grant)
        with tempfile.TemporaryDirectory() as directory:
            registry = SQLiteAgentDelegationRegistry(
                database=Path(directory) / "delegations.sqlite"
            )
            with patch("ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_registry.time.time", return_value=500):
                registry.register_root(grant)
                service = AgentCapabilityService(
                    authority=self.authority, principal=self.principal,
                    security_manager=self.security, session_registry=self.registry,
                    session_id="runtime-session", delegation_registry=registry,
                    agent_registry=AgentRegistry(),
                )
                capability = self.authority.issue(
                    principal_id=self.principal.principal_id,
                    agent_id="agent:delegated", action="agent.execute",
                    resource="task:calculator", task_id="task:revocation",
                )
                envelope = service.issue_execution_envelope(
                    agent=agent, capability_token=capability,
                    task_id="task:revocation", delegation_token=signed_grant,
                    orchestration_id="orch:revocation",
                    operation_id="calculator.add",
                    arguments={"left": 7, "right": 8},
                    capability_resource="task:calculator",
                )
                registry.revoke_subtree(grant_id=grant.grant_id)
                with self.assertRaisesRegex(PermissionError, "revoked or missing"):
                    service.consume_execution_envelope(
                        envelope, agent=agent,
                        orchestration_id="orch:revocation",
                        operation_id="calculator.add",
                        arguments={"left": 7, "right": 8},
                    )

    def test_runtime_invocation_envelope_rechecks_session_before_consumption(self):
        service, agent, issue_kwargs = self._envelope_fixture()
        envelope = service.issue_execution_envelope(**issue_kwargs)
        self.registry.active = False
        with self.assertRaisesRegex(PermissionError, "session revoked"):
            service.consume_execution_envelope(
                envelope, agent=agent, orchestration_id="orch:envelope",
                operation_id="calculator.add", arguments={"left": 2, "right": 3},
            )

    def test_issue_requires_live_session_and_sael_allow(self):
        token = self.service.issue(**self.scope)
        self.assertTrue(token)
        self.assertEqual(len(self.registry.calls), 1)
        self.assertEqual(len(self.security.calls), 1)

    def test_denied_sael_cannot_mint_capability(self):
        self.security.allowed = False
        with self.assertRaises(PermissionError):
            self.service.issue(**self.scope)

    def test_revoked_runtime_session_cannot_mint_or_use_capability(self):
        token = self.authority.issue(
            principal_id=self.principal.principal_id, **self.scope,
        )
        self.registry.active = False
        with self.assertRaises(PermissionError):
            self.service.issue(**self.scope)
        with self.assertRaises(PermissionError):
            self.service.verify_for_use(token, **self.scope)

    def test_use_rechecks_current_policy_after_token_issuance(self):
        token = self.service.issue(**self.scope)
        self.security.allowed = False
        with self.assertRaises(PermissionError):
            self.service.verify_for_use(token, **self.scope)
        self.assertEqual(len(self.security.calls), 2)

    def test_task_scope_is_checked_before_live_authorization(self):
        token = self.service.issue(**self.scope, task_id="task:alpha")
        self.service.verify_for_use(token, **self.scope, task_id="task:alpha")
        calls_before = len(self.security.calls)
        with self.assertRaises(CapabilityError):
            self.service.verify_for_use(token, **self.scope, task_id="task:beta")
        self.assertEqual(len(self.security.calls), calls_before)

    def test_token_scope_mismatch_is_rejected_before_live_authorization(self):
        token = self.authority.issue(
            principal_id=self.principal.principal_id, **self.scope,
        )
        with self.assertRaises(CapabilityError):
            self.service.verify_for_use(
                token, agent_id="agent:other",
                action="memory.read", resource="memory:public",
            )
        self.assertEqual(len(self.security.calls), 0)


    def test_revoking_root_invalidates_grandchild_invocation_envelope(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from types import SimpleNamespace
        from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_grant import AgentDelegationGrant
        from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_registry import SQLiteAgentDelegationRegistry

        root = AgentDelegationGrant(
            grant_id="grant:tree-root", parent_grant_id=None,
            principal_id=self.principal.principal_id, parent_agent_id=None,
            child_agent_id="agent:tree-root", task_id="task:grandchild",
            actions=("agent.execute",), resources=("task:calculator",),
            issued_at=400, expires_at=900, depth=0, can_delegate=True,
        )
        child = AgentDelegationGrant(
            grant_id="grant:tree-child", parent_grant_id=root.grant_id,
            principal_id=self.principal.principal_id, parent_agent_id=root.child_agent_id,
            child_agent_id="agent:tree-child", task_id=root.task_id,
            actions=("agent.execute",), resources=("task:calculator",),
            issued_at=410, expires_at=800, depth=1, can_delegate=True,
        )
        grandchild = AgentDelegationGrant(
            grant_id="grant:tree-grandchild", parent_grant_id=child.grant_id,
            principal_id=self.principal.principal_id, parent_agent_id=child.child_agent_id,
            child_agent_id="agent:tree-grandchild", task_id=root.task_id,
            actions=("agent.execute",), resources=("task:calculator",),
            issued_at=420, expires_at=700, depth=2, can_delegate=False,
        )

        class AgentRegistry:
            def assert_registered(self, agent_id, candidate):
                if agent_id != "agent:tree-grandchild" or candidate is not agent:
                    raise PermissionError("unregistered Agent")

        agent = SimpleNamespace(identity=SimpleNamespace(uid="agent:tree-grandchild"))
        with tempfile.TemporaryDirectory() as directory:
            registry = SQLiteAgentDelegationRegistry(
                database=Path(directory) / "delegation-tree.sqlite"
            )
            with patch(
                "ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_registry.time.time",
                return_value=500,
            ):
                registry.register_root(root)
                registry.register_child(child, max_depth=3)
                registry.register_child(grandchild, max_depth=3)
                service = AgentCapabilityService(
                    authority=self.authority, principal=self.principal,
                    security_manager=self.security, session_registry=self.registry,
                    session_id="runtime-session", delegation_registry=registry,
                    agent_registry=AgentRegistry(),
                )
                capability = self.authority.issue(
                    principal_id=self.principal.principal_id,
                    agent_id="agent:tree-grandchild", action="agent.execute",
                    resource="task:calculator", task_id="task:grandchild",
                )
                envelope = service.issue_execution_envelope(
                    agent=agent, capability_token=capability,
                    task_id="task:grandchild",
                    delegation_token=self.authority.sign_delegation_grant(grandchild),
                    orchestration_id="orch:grandchild",
                    operation_id="calculator.add",
                    arguments={"left": 11, "right": 13},
                    capability_resource="task:calculator",
                )

                revoked = registry.revoke_subtree(grant_id=root.grant_id)
                self.assertEqual(
                    set(revoked),
                    {"grant:tree-root", "grant:tree-child", "grant:tree-grandchild"},
                )
                with self.assertRaisesRegex(PermissionError, "revoked or missing"):
                    service.consume_execution_envelope(
                        envelope, agent=agent,
                        orchestration_id="orch:grandchild",
                        operation_id="calculator.add",
                        arguments={"left": 11, "right": 13},
                    )


if __name__ == "__main__":
    unittest.main()
