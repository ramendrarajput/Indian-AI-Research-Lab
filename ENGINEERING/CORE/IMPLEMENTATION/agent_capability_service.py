"""Runtime-enforced Agent capability issuance and live-use verification."""
from __future__ import annotations

from typing import Any

from .agent_capability import AgentCapability, AgentCapabilityAuthority, CapabilityError
from .security_manager import AuthorizationRequest, Principal


class AgentCapabilityService:
    """Binds scoped capability tokens to live Runtime identity and Kernel policy.

    A capability is only a short-lived delegation proof. Every use revalidates
    the Runtime session and asks the current SecurityManager policy again.
    """

    def __init__(self, *, authority: AgentCapabilityAuthority,
                 principal: Principal, security_manager: Any,
                 session_registry: Any, session_id: str) -> None:
        if not isinstance(authority, AgentCapabilityAuthority):
            raise TypeError("authority must be an AgentCapabilityAuthority")
        if not isinstance(principal, Principal) or not principal.authenticated:
            raise PermissionError("Agent capabilities require a trusted authenticated Principal")
        if security_manager is None or not callable(getattr(security_manager, "authorize", None)):
            raise TypeError("A live Kernel SecurityManager is required")
        if session_registry is None or not callable(getattr(session_registry, "assert_active", None)):
            raise TypeError("A live Runtime Session Registry is required")
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("Runtime session ID must be non-empty")
        self._authority = authority
        self._principal = principal
        self._security_manager = security_manager
        self._session_registry = session_registry
        self._session_id = session_id

    def _authorize_live(self, *, action: str, resource: str) -> None:
        self._session_registry.assert_active(
            session_id=self._session_id,
            principal_id=self._principal.principal_id,
        )
        decision = self._security_manager.authorize(AuthorizationRequest(
            principal=self._principal, action=action, resource=resource,
        ))
        if getattr(decision, "allowed", decision) is not True:
            raise PermissionError("Kernel SAEL denied Agent capability operation")

    def issue(self, *, agent_id: str, action: str, resource: str,
              lifetime_seconds: int = 60, task_id: str | None = None) -> str:
        self._authorize_live(action=action, resource=resource)
        return self._authority.issue(
            principal_id=self._principal.principal_id,
            agent_id=agent_id, action=action, resource=resource,
            lifetime_seconds=lifetime_seconds, task_id=task_id,
        )

    def verify_for_use(self, token: str, *, agent_id: str,
                       action: str, resource: str,
                       task_id: str | None = None) -> AgentCapability:
        # Token cryptographic/scope validation precedes the live policy check.
        capability = self._authority.verify(
            token, principal_id=self._principal.principal_id,
            agent_id=agent_id, action=action, resource=resource,
            task_id=task_id,
        )
        self._authorize_live(action=action, resource=resource)
        return capability
