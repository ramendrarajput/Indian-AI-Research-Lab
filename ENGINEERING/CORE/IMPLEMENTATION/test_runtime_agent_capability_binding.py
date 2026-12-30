"""Runtime bootstrap binding tests for the Agent capability service."""
import tempfile
import unittest
from pathlib import Path

from ENGINEERING.CORE.IMPLEMENTATION.agent_capability import AgentCapabilityAuthority
from ENGINEERING.CORE.IMPLEMENTATION.runtime_builder import RuntimeBuilder
from ENGINEERING.CORE.IMPLEMENTATION.runtime_session_registry import RuntimeSessionLease
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import Principal


class RegistryStub:
    def __init__(self, database):
        self.database = str(database)
    def assert_registered(self, agent_id, agent):
        raise PermissionError("No Agent is enrolled in this test registry")
    def assert_active(self, *, session_id, principal_id):
        return None
    def session_authority_epoch(self, principal_id):
        return 0
    def current_time(self):
        return 100
    def register(self, lease, signature):
        self.registered = (lease, signature)


class RuntimeAgentCapabilityBindingTests(unittest.TestCase):
    def build_context(self, directory):
        database = Path(directory) / "authority.sqlite3"
        registry = RegistryStub(database)
        principal = Principal("principal:trusted", frozenset({"memory.read"}), True)
        lease = RuntimeSessionLease(
            issuer="control-plane", session_id="runtime-1",
            principal_id=principal.principal_id, issued_at=90, expires_at=200,
            authority_epoch=0, contract_version=2,
        )
        context = RuntimeBuilder().build(
            session_registry=registry, authority_database=database,
            session_lease=lease, session_signature=b"signature",
            authenticated_principal=principal, session_id="runtime-1",
        )
        context.security_manager.initialize()
        class TrustedAgentRegistry:
            def __init__(self):
                self.registered = {}
            def assert_registered(self, agent_id, agent):
                if self.registered.get(agent_id) is not agent:
                    raise PermissionError("Agent is not enrolled in this bootstrap test")
        context.agent_registry = TrustedAgentRegistry()
        return context

    def test_capability_service_binds_only_after_trusted_runtime_bootstrap(self):
        with tempfile.TemporaryDirectory() as directory:
            context = self.build_context(directory)
            service = context.bind_agent_capabilities(
                authority=AgentCapabilityAuthority(secret=b"z" * 32),
                agent_registry=context.agent_registry,
            )
            self.assertIs(context.agent_capability_service, service)
            self.assertIs(context.resolve("agent_capability_service"), service)
            agent = type("Agent", (), {"identity": type("Identity", (), {"uid": "agent:one"})()})()
            context.agent_registry.registered["agent:one"] = agent
            token = service.issue(
                agent_id="agent:one", action="memory.read",
                resource="memory:public", agent=agent,
            )
            self.assertTrue(token)
            with self.assertRaises(PermissionError):
                service.issue(
                    agent_id="agent:unregistered", action="memory.read",
                    resource="memory:public", agent=agent,
                )

    def test_binding_without_trusted_session_fails_closed(self):
        from ENGINEERING.CORE.IMPLEMENTATION.runtime_context import RuntimeContext
        context = RuntimeContext()
        context.security_manager = type("Healthy", (), {"health": lambda self: "healthy"})()
        with self.assertRaises(PermissionError):
            context.bind_agent_capabilities(
                authority=AgentCapabilityAuthority(secret=b"z" * 32),
                agent_registry=type("TrustedAgentRegistry", (), {"assert_registered": lambda self, agent_id, agent: None})(),
            )


if __name__ == "__main__":
    unittest.main()
