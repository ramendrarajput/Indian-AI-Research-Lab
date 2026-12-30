"""Runtime-owned, capability-checked dispatch gateway for Agent side effects."""
from __future__ import annotations

from dataclasses import dataclass
import math
from types import MappingProxyType
from typing import Any, Callable, Mapping


def _freeze_payload(value: Any, *, depth: int = 0) -> Any:
    """Copy JSON-like input into a recursively immutable, bounded value tree."""
    if depth > 32:
        raise ValueError("tool payload exceeds maximum nesting depth")
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("tool payload numbers must be finite")
        return value
    if isinstance(value, Mapping):
        frozen = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError("tool payload object keys must be strings")
            frozen[key] = _freeze_payload(item, depth=depth + 1)
        return MappingProxyType(frozen)
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_payload(item, depth=depth + 1) for item in value)
    raise TypeError("tool payload must contain only JSON-compatible values")


@dataclass(frozen=True, slots=True)
class ToolBinding:
    """Trusted bootstrap binding; never construct from Agent-controlled input."""
    tool_id: str
    action: str
    resource: str
    handler: Callable[[Mapping[str, Any]], Any]

    def __post_init__(self) -> None:
        for name in ("tool_id", "action", "resource"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value or value != value.strip():
                raise ValueError(f"{name} must be a non-empty canonical string")
        if not callable(self.handler):
            raise TypeError("tool handler must be callable")


class ToolAccessGateway:
    """Dispatch only pre-registered tools after live scoped capability checks.

    The gateway accepts no handler from the caller. Tool bindings are supplied
    by trusted Runtime composition, preventing Agents from substituting a
    privileged callable after authorization.
    """

    def __init__(self, *, capability_service: Any, bindings: Mapping[str, ToolBinding]) -> None:
        verifier = getattr(capability_service, "verify_for_use", None)
        if not callable(verifier):
            raise TypeError("Runtime AgentCapabilityService is required")
        if not isinstance(bindings, Mapping) or not bindings:
            raise ValueError("at least one trusted tool binding is required")
        normalized: dict[str, ToolBinding] = {}
        for key, binding in bindings.items():
            if not isinstance(binding, ToolBinding) or key != binding.tool_id:
                raise ValueError("tool registry keys must match trusted ToolBinding.tool_id")
            if key in normalized:
                raise ValueError("duplicate tool ID")
            normalized[key] = binding
        self._capability_service = capability_service
        self._bindings = MappingProxyType(normalized)

    def invoke(self, *, capability_token: str, agent_id: str, tool_id: str,
               payload: Mapping[str, Any], agent: Any = None,
               task_id: str | None = None,
               delegation_token: str | None = None) -> Any:
        """Authorize exact Agent/action/resource scope immediately before dispatch."""
        if not isinstance(capability_token, str) or not capability_token:
            raise PermissionError("Tool invocation requires a Runtime capability")
        if not isinstance(agent_id, str) or not agent_id or agent_id != agent_id.strip():
            raise PermissionError("Tool invocation requires a canonical Agent ID")
        if not isinstance(tool_id, str) or not tool_id or tool_id != tool_id.strip():
            raise PermissionError("Tool invocation requires a canonical tool ID")
        if not isinstance(payload, Mapping):
            raise TypeError("tool payload must be a mapping")
        binding = self._bindings.get(tool_id)
        if binding is None:
            raise PermissionError("Tool is not registered by trusted Runtime composition")
        # Rechecks signature, exact scope, live Runtime session, and current SAEL.
        self._capability_service.verify_for_use(
            capability_token, agent_id=agent_id, action=binding.action,
            resource=binding.resource, agent=agent, task_id=task_id,
            delegation_token=delegation_token,
        )
        # Handler is fetched only from immutable trusted registry, never caller input.
        frozen_payload = _freeze_payload(payload)
        return binding.handler(frozen_payload)

    @property
    def registered_tool_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._bindings))

    def bind_agent(self, *, agent_id: str, agent: Any = None,
                   task_id: str | None = None,
                   delegation_token: str | None = None) -> "AgentToolAccess":
        """Create a facade that revalidates the exact registered Agent on every call."""
        if not isinstance(agent_id, str) or not agent_id or agent_id != agent_id.strip():
            raise PermissionError("Agent binding requires a canonical Agent ID")
        verifier = getattr(self._capability_service, "assert_registered_agent", None)
        if not callable(verifier) or agent is None:
            raise PermissionError("A trusted registered Agent object is required")
        if verifier(agent) != agent_id:
            raise PermissionError("Agent object identity does not match requested binding")
        if delegation_token is not None:
            resolver = getattr(self._capability_service, "resolve_agent_task", None)
            if not callable(resolver):
                raise PermissionError("Trusted delegation task resolver is required")
            resolved_task = resolver(delegation_token, agent=agent)
            if task_id is not None and task_id != resolved_task:
                raise PermissionError("Requested task differs from signed delegation grant")
            task_id = resolved_task
        if getattr(self._capability_service, "delegation_enabled", False):
            if delegation_token is None or task_id is None:
                raise PermissionError("Delegated Agent tool access requires signed grant and task")
        if task_id is not None and (not isinstance(task_id, str) or not task_id or task_id != task_id.strip()):
            raise PermissionError("Agent tool binding requires a canonical task ID")
        return AgentToolAccess(gateway=self, agent_id=agent_id, agent=agent,
                               task_id=task_id, delegation_token=delegation_token)


class AgentToolAccess:
    """Agent-facing facade: exposes tool IDs, never tokens, handlers, or identity setters."""

    __slots__ = ("__gateway", "__agent_id", "__agent", "__task_id", "__delegation_token")

    def __init__(self, *, gateway: ToolAccessGateway, agent_id: str, agent: Any,
                 task_id: str | None, delegation_token: str | None) -> None:
        self.__gateway = gateway
        self.__agent_id = agent_id
        self.__agent = agent
        self.__task_id = task_id
        self.__delegation_token = delegation_token

    def invoke(self, *, tool_id: str, payload: Mapping[str, Any]) -> Any:
        verifier = getattr(self.__gateway._capability_service, "assert_registered_agent", None)
        if not callable(verifier) or verifier(self.__agent) != self.__agent_id:
            raise PermissionError("Agent registration or identity changed; tool invocation denied")
        binding = self.__gateway._bindings.get(tool_id)
        if binding is None:
            raise PermissionError("Tool is not registered by trusted Runtime composition")
        token = self.__gateway._capability_service.issue(
            agent_id=self.__agent_id, action=binding.action,
            resource=binding.resource, agent=self.__agent,
            task_id=self.__task_id, delegation_token=self.__delegation_token,
        )
        return self.__gateway.invoke(
            capability_token=token, agent_id=self.__agent_id,
            tool_id=tool_id, payload=payload, agent=self.__agent,
            task_id=self.__task_id, delegation_token=self.__delegation_token,
        )

    @property
    def registered_tool_ids(self) -> tuple[str, ...]:
        return self.__gateway.registered_tool_ids
