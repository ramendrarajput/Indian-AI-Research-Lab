"""Runtime-enforced Agent capability issuance and live-use verification."""
from __future__ import annotations

from typing import Any

from .agent_capability import AgentCapability, AgentCapabilityAuthority, CapabilityError
from .security_manager import AuthorizationRequest, Principal
from .agent_delegation_grant import validate_child_grant


class AgentCapabilityService:
    """Binds scoped capability tokens to live Runtime identity and Kernel policy.

    A capability is only a short-lived delegation proof. Every use revalidates
    the Runtime session and asks the current SecurityManager policy again.
    """

    def __init__(self, *, authority: AgentCapabilityAuthority,
                 principal: Principal, security_manager: Any,
                 session_registry: Any, session_id: str,
                 delegation_registry: Any | None = None,
                 agent_registry: Any | None = None) -> None:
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
        if delegation_registry is not None and not callable(getattr(delegation_registry, 'resolve_active', None)):
            raise TypeError('delegation_registry must provide resolve_active()')
        self._session_id = session_id
        if agent_registry is not None and not callable(getattr(agent_registry, "assert_registered", None)):
            raise TypeError("agent_registry must provide assert_registered()")
        self._delegation_registry = delegation_registry
        self._agent_registry = agent_registry

    def _authorize_live(
        self, *, action: str, resource: str,
        approval_reference: str | None = None,
    ) -> None:
        self._session_registry.assert_active(
            session_id=self._session_id,
            principal_id=self._principal.principal_id,
        )
        decision = self._security_manager.authorize(AuthorizationRequest(
            principal=self._principal, action=action, resource=resource,
            approval_reference=approval_reference,
        ))
        if getattr(decision, "allowed", decision) is not True:
            raise PermissionError("Kernel SAEL denied Agent capability operation")

    def assert_runtime_binding(
        self, *, principal: Principal, security_manager: Any,
        session_registry: Any, session_id: str,
    ) -> None:
        """Fail closed unless every supplied Runtime dependency is the exact bound object."""
        if principal is not self._principal:
            raise PermissionError("Capability service is bound to a different Runtime Principal")
        if security_manager is not self._security_manager:
            raise PermissionError("Capability service is bound to a different SecurityManager")
        if session_registry is not self._session_registry:
            raise PermissionError("Capability service is bound to a different Session Registry")
        if session_id != self._session_id:
            raise PermissionError("Capability service is bound to a different Runtime session")
        self._session_registry.assert_active(
            session_id=self._session_id,
            principal_id=self._principal.principal_id,
        )

    def is_bound_to_security_manager(self, security_manager: Any) -> bool:
        """Check exact identity of the Runtime Kernel SecurityManager."""
        return security_manager is not None and self._security_manager is security_manager

    def health_snapshot(
        self, *, expected_session_id: str | None = None,
        expected_principal_id: str | None = None,
    ) -> dict[str, Any]:
        """Return non-secret, read-only evidence about live capability dependencies."""
        if expected_session_id is not None and expected_session_id != self._session_id:
            raise PermissionError("capability service is bound to a different Runtime session")
        if (expected_principal_id is not None
                and expected_principal_id != self._principal.principal_id):
            raise PermissionError("capability service is bound to a different Runtime Principal")

        self._session_registry.assert_active(
            session_id=self._session_id,
            principal_id=self._principal.principal_id,
        )
        security_health = self._security_manager.health()
        if security_health not in {"healthy", "emergency_stopped"}:
            raise RuntimeError("Kernel SecurityManager is unavailable")

        delegation_audit_head = None
        if self._delegation_registry is not None:
            # audit_head verifies the append-only chain before returning its digest.
            delegation_audit_head = self._delegation_registry.audit_head()

        return {
            "session_active": True,
            "session_matches_runtime": expected_session_id is None or expected_session_id == self._session_id,
            "principal_matches_runtime": expected_principal_id is None or expected_principal_id == self._principal.principal_id,
            "security_manager_health": security_health,
            "delegation_enabled": self._delegation_registry is not None,
            "delegation_audit_verified": self._delegation_registry is not None,
            "delegation_audit_head": delegation_audit_head,
        }

    def delegation_audit_snapshot(self) -> dict[str, Any]:
        """Return verified, sanitized append-only delegation audit evidence."""
        if self._delegation_registry is None:
            raise RuntimeError("durable delegation registry is unavailable")
        events = self._delegation_registry.audit_events()
        head = self._delegation_registry.audit_head()
        return {
            "verified": True,
            "head_digest": head,
            "event_count": len(events),
            "events": tuple({
                "event_id": int(item["event_id"]),
                "event_type": str(item["event_type"]),
                "grant_id": str(item["grant_id"]),
                "parent_grant_id": item["parent_grant_id"],
                "occurred_at": str(item["occurred_at"]),
                "previous_digest": str(item["previous_digest"]),
                "event_digest": str(item["event_digest"]),
            } for item in events),
        }

    def delegation_bindings_snapshot(self) -> tuple[dict[str, Any], ...]:
        """Return sanitized per-orchestration delegation evidence.

        The registry verifies its audit chain before returning bindings. Each
        grant is independently re-resolved so revoked, expired, or unverifiable
        ancestry is never represented as active.
        """
        if self._delegation_registry is None:
            raise RuntimeError("durable delegation registry is unavailable")
        bindings = self._delegation_registry.orchestration_bindings()
        result: list[dict[str, Any]] = []
        for binding in bindings:
            item = {
                "orchestration_id": binding["orchestration_id"],
                "agent_id": binding["agent_id"],
                "grant_id": binding["grant_id"],
                "parent_orchestration_id": binding["parent_orchestration_id"],
                "budget_grant_id": binding["budget_grant_id"],
                "delegation_status": "INACTIVE_OR_UNVERIFIABLE",
                "task_id": None,
                "expires_at": None,
                "depth": None,
                "action_count": None,
                "resource_count": None,
                "can_delegate": None,
            }
            try:
                grant = self._delegation_registry.resolve_active(
                    grant_id=binding["grant_id"]
                )
                item.update({
                    "delegation_status": "ACTIVE",
                    "task_id": grant.task_id,
                    "expires_at": grant.expires_at,
                    "depth": grant.depth,
                    "action_count": len(grant.actions),
                    "resource_count": len(grant.resources),
                    "can_delegate": grant.can_delegate,
                })
            except Exception:
                # Do not disclose exception text or misrepresent failed checks.
                pass
            result.append(item)
        return tuple(result)

    def issue(self, *, agent_id: str, action: str, resource: str,
              lifetime_seconds: int = 60, task_id: str | None = None,
              delegation_token: str | None = None, agent: Any = None) -> str:
        """Mint a capability only inside the active delegated authority scope.

        When durable delegation is enabled, issuance and use enforce the same
        signed grant, exact Agent/action/resource/task scope, and live lineage.
        """
        if self._agent_registry is not None:
            if agent is None or self.assert_registered_agent(agent) != agent_id:
                raise PermissionError("Capability issuance requires the exact registered Agent object")
        if self._delegation_registry is not None:
            if delegation_token is None:
                raise PermissionError("A signed active delegation grant is required to issue a capability")
            if task_id is None:
                raise PermissionError("Delegated capability issuance requires a task-scoped grant")
            grant = self._authority.verify_delegation_grant(delegation_token)
            active = self._delegation_registry.resolve_active(grant_id=grant.grant_id)
            if active != grant:
                raise PermissionError("Delegation grant differs from durable active record")
            if (grant.principal_id != self._principal.principal_id
                    or grant.child_agent_id != agent_id
                    or grant.task_id != task_id
                    or action not in grant.actions
                    or resource not in grant.resources):
                raise PermissionError("Delegation grant does not authorize capability issuance")
        self._authorize_live(action=action, resource=resource)
        return self._authority.issue(
            principal_id=self._principal.principal_id,
            agent_id=agent_id, action=action, resource=resource,
            lifetime_seconds=lifetime_seconds, task_id=task_id,
        )



    @property
    def delegation_enabled(self) -> bool:
        return self._delegation_registry is not None

    def assert_registered_agent(self, agent: Any) -> str:
        """Bind execution to the exact object held by the trusted Runtime registry."""
        if self._agent_registry is None:
            raise PermissionError("Trusted Runtime Agent Registry is required for Agent tool access")
        identity = getattr(agent, "identity", None)
        agent_id = getattr(identity, "uid", None)
        if not isinstance(agent_id, str) or not agent_id or agent_id != agent_id.strip():
            raise PermissionError("Delegated Agent has no canonical AgentIdentity.uid")
        self._agent_registry.assert_registered(agent_id, agent)
        return agent_id

    def resolve_agent_task(self, delegation_token: str, *, agent: Any) -> str:
        """Resolve a signed, active grant into its immutable task binding."""
        if self._delegation_registry is None:
            raise RuntimeError("A durable delegation registry is required")
        agent_id = self.assert_registered_agent(agent)
        if not isinstance(delegation_token, str) or not delegation_token:
            raise PermissionError("A signed delegation grant is required")
        grant = self._authority.verify_delegation_grant(delegation_token)
        active = self._delegation_registry.resolve_active(grant_id=grant.grant_id)
        if active != grant:
            raise PermissionError("Delegation grant differs from durable active record")
        if (grant.principal_id != self._principal.principal_id
                or grant.child_agent_id != agent_id
                or not isinstance(grant.task_id, str) or not grant.task_id
                or grant.task_id != grant.task_id.strip()):
            raise PermissionError("Delegation grant is not bound to this Agent and Runtime task")
        return grant.task_id

    def register_root_delegation(
        self, signed_grant: str, *, approval_reference: str | None = None,
    ) -> None:
        """Verify and persist a root grant through the trusted Runtime boundary."""
        if self._delegation_registry is None:
            raise RuntimeError("A durable delegation registry is required")
        grant = self._authority.verify_delegation_grant(signed_grant)
        if grant.principal_id != self._principal.principal_id or grant.depth != 0:
            raise PermissionError("Root delegation grant identity does not match Runtime Principal")
        self._authorize_live(
            action="agent.delegate", resource=grant.child_agent_id,
            approval_reference=approval_reference,
        )
        self._delegation_registry.register_root(grant)

    def register_child_delegation(
        self, *, parent_signed_grant: str, child_signed_grant: str,
        max_depth: int, approval_reference: str | None = None,
    ) -> None:
        """Verify parent/child signatures, live parent state, attenuation, and SAEL."""
        if self._delegation_registry is None:
            raise RuntimeError("A durable delegation registry is required")
        parent = self._authority.verify_delegation_grant(parent_signed_grant)
        child = self._authority.verify_delegation_grant(child_signed_grant)
        if parent.principal_id != self._principal.principal_id:
            raise PermissionError("Parent grant Principal does not match Runtime Principal")
        active_parent = self._delegation_registry.resolve_active(grant_id=parent.grant_id)
        if active_parent != parent:
            raise PermissionError("Parent grant does not match durable active lineage")
        validate_child_grant(parent, child, max_depth=max_depth)
        self._authorize_live(
            action="agent.delegate", resource=child.child_agent_id,
            approval_reference=approval_reference,
        )
        self._delegation_registry.register_child(child, max_depth=max_depth)

    def verify_delegated_use(
        self, capability_token: str, *, delegation_token: str,
        agent_id: str, action: str, resource: str, task_id: str,
    ) -> AgentCapability:
        """Require an active signed delegation grant in addition to normal capability."""
        if self._delegation_registry is None:
            raise RuntimeError("A durable delegation registry is required")
        capability = self._authority.verify(
            capability_token, principal_id=self._principal.principal_id,
            agent_id=agent_id, action=action, resource=resource, task_id=task_id,
        )
        grant = self._authority.verify_delegation_grant(delegation_token)
        active = self._delegation_registry.resolve_active(grant_id=grant.grant_id)
        if active != grant:
            raise PermissionError("Delegation grant differs from durable active record")
        if (grant.principal_id != self._principal.principal_id
                or grant.child_agent_id != agent_id
                or grant.task_id != task_id
                or action not in grant.actions
                or resource not in grant.resources):
            raise PermissionError("Delegation grant does not authorize this Agent operation")
        self._authorize_live(action=action, resource=resource)
        return capability

    def verify_for_use(self, token: str, *, agent_id: str,
                       action: str, resource: str,
                       task_id: str | None = None,
                       delegation_token: str | None = None,
                       agent: Any = None) -> AgentCapability:
        if self._agent_registry is not None:
            if agent is None or self.assert_registered_agent(agent) != agent_id:
                raise PermissionError("Capability use requires the exact registered Agent object")
        # When a durable delegation registry is configured, no capability may
        # bypass grant lineage/revocation checks through this legacy entrypoint.
        if self._delegation_registry is not None:
            if delegation_token is None:
                raise PermissionError("A signed active delegation grant is required")
            if task_id is None:
                raise PermissionError("Delegated Runtime use requires a task-scoped capability")
            return self.verify_delegated_use(
                token, delegation_token=delegation_token, agent_id=agent_id,
                action=action, resource=resource, task_id=task_id,
            )
        # Token cryptographic/scope validation precedes the live policy check.
        capability = self._authority.verify(
            token, principal_id=self._principal.principal_id,
            agent_id=agent_id, action=action, resource=resource,
            task_id=task_id,
        )
        self._authorize_live(action=action, resource=resource)
        return capability
