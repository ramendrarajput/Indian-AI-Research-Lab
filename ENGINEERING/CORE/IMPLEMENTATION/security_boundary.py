"""Reusable fail-closed authorization gates for BRAHMA side-effect boundaries.

Pass a verified Principal from IdentityAuthService at the request boundary.
Never construct principals from model output, prompts, tool output or metadata.
"""
from __future__ import annotations

from functools import wraps
from typing import Any, Callable, Optional

from .security_manager import (
    AuthorizationRequest,
    Principal,
    SecurityManager,
)


class ExecutionGuard:
    """Central gate used immediately before protected reads, writes and execution."""
    def __init__(self, security_manager: SecurityManager):
        if security_manager is None:
            raise ValueError("A SecurityManager is required")
        self._security = security_manager

    def require(
        self,
        principal: Principal,
        *,
        action: str,
        resource: str,
        approval_reference: Optional[str] = None,
    ) -> None:
        self._security.require(AuthorizationRequest(
            principal=principal,
            action=action,
            resource=resource,
            approval_reference=approval_reference,
        ))

    def protect(
        self,
        *,
        action: str,
        resource: str | Callable[..., str],
        principal_arg: str = "principal",
        approval_arg: str = "approval_reference",
    ):
        """Decorator for methods whose call explicitly supplies a verified principal."""
        def decorate(function):
            @wraps(function)
            def wrapped(*args, **kwargs):
                principal = kwargs.get(principal_arg)
                if not isinstance(principal, Principal):
                    raise PermissionError("Verified Principal is required")
                target = resource(*args, **kwargs) if callable(resource) else resource
                approval = kwargs.get(approval_arg)
                self.require(
                    principal, action=action, resource=target,
                    approval_reference=approval,
                )
                return function(*args, **kwargs)
            return wrapped
        return decorate


class SecuredTool:
    """Adapter that enforces authorization immediately before BaseTool.execute."""
    def __init__(
        self, tool: Any, guard: ExecutionGuard, *,
        action: str, resource: str,
    ):
        self._tool = tool
        self._guard = guard
        self._action = action
        self._resource = resource

    def execute(self, *args, principal: Principal, approval_reference=None, **kwargs):
        self._guard.require(
            principal, action=self._action, resource=self._resource,
            approval_reference=approval_reference,
        )
        return self._tool.execute(*args, **kwargs)

    def __getattr__(self, name: str):
        if name == "execute":
            raise AttributeError(name)
        return getattr(self._tool, name)


class SecuredMemory:
    """Authorization adapter for BRAHMA MemoryEngine read/write operations."""
    def __init__(self, memory: Any, guard: ExecutionGuard, *, namespace: str):
        self._memory = memory
        self._guard = guard
        self._namespace = namespace.strip("/")
        if not self._namespace:
            raise ValueError("Memory namespace is required")

    def remember(self, content, *, principal: Principal, **kwargs):
        self._guard.require(principal, action="memory.write", resource=f"memory:{self._namespace}")
        return self._memory.remember(content, **kwargs)

    def recall(self, query: str, *, principal: Principal):
        self._guard.require(principal, action="memory.read", resource=f"memory:{self._namespace}")
        return self._memory.recall(query)

    def recent(self, count: int = 10, *, principal: Principal):
        self._guard.require(principal, action="memory.read", resource=f"memory:{self._namespace}")
        return self._memory.recent(count)

    def clear(self, *, principal: Principal):
        self._guard.require(principal, action="memory.delete", resource=f"memory:{self._namespace}")
        return self._memory.clear()


class SecuredEventPublisher:
    """Authorization adapter for event publication; caller supplies trusted identity."""
    def __init__(self, publisher: Any, guard: ExecutionGuard, *, namespace: str):
        self._publisher = publisher
        self._guard = guard
        self._namespace = namespace.strip("/")
        if not self._namespace:
            raise ValueError("Publisher namespace is required")

    def publish(self, event_type, payload=None, metadata=None, *, principal: Principal,
                approval_reference=None):
        self._guard.require(
            principal, action="event.publish",
            resource=f"event:{self._namespace}",
            approval_reference=approval_reference,
        )
        safe_metadata = dict(metadata or {})
        # Never let caller-supplied metadata overwrite the authenticated identity.
        safe_metadata.pop("principal_id", None)
        safe_metadata["principal_id"] = principal.principal_id
        return self._publisher.publish(event_type, payload, safe_metadata)
