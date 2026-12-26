"""End-to-end Runtime capability service tests for signed delegated grants."""
import tempfile
import unittest
from pathlib import Path

from ENGINEERING.CORE.IMPLEMENTATION.agent_capability import AgentCapabilityAuthority
from ENGINEERING.CORE.IMPLEMENTATION.agent_capability_service import AgentCapabilityService
from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_grant import AgentDelegationGrant
from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_registry import SQLiteAgentDelegationRegistry
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import AuthorizationDecision, Principal


class SessionRegistry:
    def assert_active(self, *, session_id, principal_id):
        if session_id != "runtime-session" or principal_id != "principal:trusted":
            raise PermissionError("invalid Runtime session")


class SecurityManager:
    def authorize(self, request):
        return AuthorizationDecision(
            True, "test-allow", request.principal.principal_id,
            request.action, request.resource,
        )


class DelegationServiceIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.clock = [100]
        self.authority = AgentCapabilityAuthority(
            secret=b"delegation-test-secret-material-32bytes",
            clock=lambda: self.clock[0], max_lifetime_seconds=300,
        )
        self.registry = SQLiteAgentDelegationRegistry(
            database=Path(self.temp.name) / "delegations.sqlite"
        )
        self.service = AgentCapabilityService(
            authority=self.authority,
            principal=Principal("principal:trusted", frozenset({"memory.read", "agent.delegate"}), True),
            security_manager=SecurityManager(),
            session_registry=SessionRegistry(),
            session_id="runtime-session",
            delegation_registry=self.registry,
        )
        self.root = AgentDelegationGrant(
            grant_id="grant:root", parent_grant_id=None,
            principal_id="principal:trusted", parent_agent_id=None,
            child_agent_id="agent:parent", task_id="task:one",
            actions=("agent.delegate", "memory.read"),
            resources=("agent:child", "memory:public"),
            issued_at=100, expires_at=250, depth=0, can_delegate=True,
        )
        self.child = AgentDelegationGrant(
            grant_id="grant:child", parent_grant_id="grant:root",
            principal_id="principal:trusted", parent_agent_id="agent:parent",
            child_agent_id="agent:child", task_id="task:one",
            actions=("memory.read",), resources=("memory:public",),
            issued_at=110, expires_at=200, depth=1, can_delegate=False,
        )
        self.root_token = self.authority.sign_delegation_grant(self.root)
        self.child_token = self.authority.sign_delegation_grant(self.child)

    def tearDown(self):
        self.temp.cleanup()

    def test_signed_parent_child_grants_authorize_and_revoke_execution(self):
        self.service.register_root_delegation(self.root_token)
        self.service.register_child_delegation(
            parent_signed_grant=self.root_token,
            child_signed_grant=self.child_token,
            max_depth=3,
        )
        capability = self.service.issue(
            agent_id="agent:child", action="memory.read",
            resource="memory:public", task_id="task:one",
        )
        verified = self.service.verify_for_use(
            capability, agent_id="agent:child", action="memory.read",
            resource="memory:public", task_id="task:one",
            delegation_token=self.child_token,
        )
        self.assertEqual(verified.agent_id, "agent:child")
        self.registry.revoke_subtree(grant_id="grant:root")
        with self.assertRaisesRegex(PermissionError, "revoked"):
            self.service.verify_for_use(
                capability, agent_id="agent:child", action="memory.read",
                resource="memory:public", task_id="task:one",
                delegation_token=self.child_token,
            )

    def test_configured_registry_denies_legacy_use_without_delegation_token(self):
        self.service.register_root_delegation(self.root_token)
        capability = self.authority.issue(
            principal_id="principal:trusted", agent_id="agent:parent",
            action="memory.read", resource="memory:public",
            task_id="task:one",
        )
        with self.assertRaisesRegex(PermissionError, "delegation grant is required"):
            self.service.verify_for_use(
                capability, agent_id="agent:parent", action="memory.read",
                resource="memory:public", task_id="task:one",
            )

    def test_tampered_delegation_signature_is_rejected(self):
        tampered = self.child_token[:-1] + ("A" if self.child_token[-1] != "A" else "B")
        with self.assertRaisesRegex(PermissionError, "signature"):
            self.authority.verify_delegation_grant(tampered)


if __name__ == "__main__":
    unittest.main()
