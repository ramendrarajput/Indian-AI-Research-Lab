from types import SimpleNamespace
import pytest

from ENGINEERING.CORE.IMPLEMENTATION.tool_access_gateway import ToolAccessGateway, ToolBinding


class FakeCapabilityService:
    def __init__(self):
        self.calls = []
        self.error = None

    def verify_for_use(self, token, **scope):
        self.calls.append((token, scope))
        if self.error:
            raise self.error
        return SimpleNamespace(agent_id=scope["agent_id"])


def test_gateway_verifies_exact_scope_before_dispatch():
    service = FakeCapabilityService()
    seen = []
    gateway = ToolAccessGateway(capability_service=service, bindings={
        "notes.read": ToolBinding("notes.read", "memory.read", "resource:notes",
                                  lambda payload: seen.append(dict(payload)) or "ok")
    })
    result = gateway.invoke(capability_token="opaque", agent_id="agent-a",
                            tool_id="notes.read", payload={"key": "x"})
    assert result == "ok"
    assert seen == [{"key": "x"}]
    assert service.calls == [("opaque", {"agent_id": "agent-a",
                                "action": "memory.read", "resource": "resource:notes"})]


def test_gateway_denies_unknown_tool_without_dispatch():
    service = FakeCapabilityService()
    gateway = ToolAccessGateway(capability_service=service, bindings={
        "notes.read": ToolBinding("notes.read", "memory.read", "resource:notes", lambda _: "ok")
    })
    with pytest.raises(PermissionError):
        gateway.invoke(capability_token="opaque", agent_id="agent-a",
                       tool_id="admin.delete", payload={})
    assert service.calls == []


def test_gateway_denies_when_live_capability_or_policy_check_fails():
    service = FakeCapabilityService()
    service.error = PermissionError("revoked")
    called = []
    gateway = ToolAccessGateway(capability_service=service, bindings={
        "notes.read": ToolBinding("notes.read", "memory.read", "resource:notes",
                                  lambda _: called.append(True))
    })
    with pytest.raises(PermissionError):
        gateway.invoke(capability_token="opaque", agent_id="agent-a",
                       tool_id="notes.read", payload={})
    assert called == []


def test_gateway_rejects_agent_supplied_handler_and_invalid_registry():
    service = FakeCapabilityService()
    with pytest.raises(ValueError):
        ToolAccessGateway(capability_service=service, bindings={})
    with pytest.raises(TypeError):
        ToolBinding("notes.read", "memory.read", "resource:notes", None)


def test_gateway_returns_immutable_registered_tool_inventory():
    gateway = ToolAccessGateway(capability_service=FakeCapabilityService(), bindings={
        "notes.read": ToolBinding("notes.read", "memory.read", "resource:notes", lambda _: "ok")
    })
    assert gateway.registered_tool_ids == ("notes.read",)

def test_agent_facade_binds_identity_and_issues_exact_tool_capability():
    class IssuingCapabilityService(FakeCapabilityService):
        def issue(self, **scope):
            self.issued = scope
            return "issued-token"

    service = IssuingCapabilityService()
    seen = []
    gateway = ToolAccessGateway(capability_service=service, bindings={
        "notes.read": ToolBinding("notes.read", "memory.read", "resource:notes",
                                  lambda payload: seen.append(dict(payload)) or "ok")
    })
    agent_tools = gateway.bind_agent(agent_id="agent-bound")
    assert agent_tools.invoke(tool_id="notes.read", payload={"key": "x"}) == "ok"
    assert service.issued == {
        "agent_id": "agent-bound", "action": "memory.read", "resource": "resource:notes"
    }
    assert service.calls == [("issued-token", {
        "agent_id": "agent-bound", "action": "memory.read", "resource": "resource:notes"
    })]
    assert seen == [{"key": "x"}]


def test_agent_facade_rejects_unknown_tool_without_issuing_capability():
    class IssuingCapabilityService(FakeCapabilityService):
        def issue(self, **scope):
            raise AssertionError("unknown tool must be rejected before capability issuance")

    gateway = ToolAccessGateway(capability_service=IssuingCapabilityService(), bindings={
        "notes.read": ToolBinding("notes.read", "memory.read", "resource:notes", lambda _: "ok")
    })
    agent_tools = gateway.bind_agent(agent_id="agent-bound")
    with pytest.raises(PermissionError):
        agent_tools.invoke(tool_id="admin.delete", payload={})


def test_agent_facade_rejects_noncanonical_bound_identity():
    gateway = ToolAccessGateway(capability_service=FakeCapabilityService(), bindings={
        "notes.read": ToolBinding("notes.read", "memory.read", "resource:notes", lambda _: "ok")
    })
    with pytest.raises(PermissionError):
        gateway.bind_agent(agent_id=" agent-spoof ")

def test_runtime_context_binds_gateway_only_after_security_dependencies_exist():
    from ENGINEERING.CORE.IMPLEMENTATION.runtime_context import RuntimeContext

    context = RuntimeContext()
    with pytest.raises(RuntimeError):
        context.bind_tool_access_gateway(bindings={
            "notes.read": ToolBinding("notes.read", "memory.read", "resource:notes", lambda _: "ok")
        })
    context.agent_capability_service = FakeCapabilityService()
    context.security_manager = SimpleNamespace(health=lambda: "unhealthy")
    context.session_registry = object()
    with pytest.raises(RuntimeError):
        context.bind_tool_access_gateway(bindings={
            "notes.read": ToolBinding("notes.read", "memory.read", "resource:notes", lambda _: "ok")
        })
    context.security_manager = SimpleNamespace(health=lambda: "healthy")
    gateway = context.bind_tool_access_gateway(bindings={
        "notes.read": ToolBinding("notes.read", "memory.read", "resource:notes", lambda _: "ok")
    })
    assert context.resolve("tool_access_gateway") is gateway
    assert context.bind_agent_tool_access(agent_id="agent-runtime").registered_tool_ids == ("notes.read",)


def test_runtime_context_does_not_create_agent_tool_facade_without_gateway():
    from ENGINEERING.CORE.IMPLEMENTATION.runtime_context import RuntimeContext

    context = RuntimeContext()
    with pytest.raises(RuntimeError):
        context.bind_agent_tool_access(agent_id="agent-runtime")

