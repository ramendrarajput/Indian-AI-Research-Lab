"""Runtime-enforced Agent capability issuance and live-use verification."""
from __future__ import annotations

from typing import Any
from dataclasses import dataclass
import hashlib
import json
import secrets
from threading import RLock

from .agent_capability import AgentCapability, AgentCapabilityAuthority, CapabilityError
from .security_manager import AuthorizationRequest, Principal
from .agent_delegation_grant import validate_child_grant


@dataclass(frozen=True)
class RuntimeInvocationEnvelope:
    """Opaque, one-use attribution issued by the trusted Runtime capability service."""
    nonce: str
    agent_id: str
    task_id: str
    orchestration_id: str
    principal_id: str
    runtime_session_id: str
    operation_id: str
    arguments_digest: str
    capability_resource: str
    delegation_grant_id: str | None
    delegation_token_digest: str | None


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
        self._invocation_lock = RLock()
        # nonce -> (exact envelope object, exact Agent, capability token, delegation token)
        self._pending_invocations: dict[str, tuple[RuntimeInvocationEnvelope, Any, str, str | None]] = {}
        register_listener = getattr(session_registry, "register_terminal_listener", None)
        if callable(register_listener):
            register_listener(
                session_id=session_id,
                callback=self._on_runtime_session_terminal,
            )

    def _on_runtime_session_terminal(self, *, session_id: str, event: str) -> None:
        """Eagerly burn this service's pending envelopes on session termination."""
        if session_id != self._session_id:
            return
        self.invalidate_pending_invocations(
            reason=f"runtime_session_{event.lower()}",
        )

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




    @staticmethod
    def _canonical_arguments_digest(arguments: Any) -> str:
        if not isinstance(arguments, dict) and not hasattr(arguments, "items"):
            raise PermissionError("Invocation arguments must be a JSON mapping")
        try:
            encoded = json.dumps(
                dict(arguments), sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise PermissionError("Invocation arguments must be canonical JSON") from exc
        return hashlib.sha256(encoded).hexdigest()

    def issue_execution_envelope(
        self, *, agent: Any, capability_token: str, task_id: str,
        delegation_token: str | None, orchestration_id: str,
        operation_id: str, arguments: Any, capability_resource: str,
    ) -> RuntimeInvocationEnvelope:
        """Issue one-use execution attribution after rechecking all live Runtime authority."""
        agent_id = self.assert_registered_agent(agent)
        if any(not isinstance(value, str) or not value.strip()
               for value in (task_id, orchestration_id, operation_id, capability_resource)):
            raise PermissionError("Invocation task, orchestration and operation IDs are required")
        self.verify_for_use(
            capability_token, agent_id=agent_id, action="agent.execute",
            resource=capability_resource,
            task_id=task_id, delegation_token=delegation_token, agent=agent,
        )
        grant_id = None
        delegation_digest = None
        if self._delegation_registry is not None:
            if not isinstance(delegation_token, str) or not delegation_token:
                raise PermissionError("A signed delegation grant is required")
            grant = self._authority.verify_delegation_grant(delegation_token)
            active = self._delegation_registry.resolve_active(grant_id=grant.grant_id)
            if active != grant:
                raise PermissionError("Delegation grant is not the active durable grant")
            grant_id = grant.grant_id
            delegation_digest = hashlib.sha256(delegation_token.encode("utf-8")).hexdigest()
        envelope = RuntimeInvocationEnvelope(
            nonce=secrets.token_urlsafe(32), agent_id=agent_id, task_id=task_id,
            orchestration_id=orchestration_id,
            principal_id=self._principal.principal_id,
            runtime_session_id=self._session_id, operation_id=operation_id,
            arguments_digest=self._canonical_arguments_digest(arguments),
            capability_resource=capability_resource,
            delegation_grant_id=grant_id,
            delegation_token_digest=delegation_digest,
        )
        with self._invocation_lock:
            self._pending_invocations[envelope.nonce] = (
                envelope, agent, capability_token, delegation_token,
            )
        return envelope

    def consume_execution_envelope(
        self, envelope: RuntimeInvocationEnvelope, *, agent: Any,
        orchestration_id: str, operation_id: str, arguments: Any,
    ) -> dict[str, Any]:
        """Validate and consume the exact issued envelope once, immediately before dispatch."""
        if not isinstance(envelope, RuntimeInvocationEnvelope):
            raise PermissionError("A Runtime-issued invocation envelope is required")
        digest = self._canonical_arguments_digest(arguments)
        with self._invocation_lock:
            pending = self._pending_invocations.get(envelope.nonce)
            if pending is None or pending[0] is not envelope:
                raise PermissionError("Invocation envelope is unknown, forged, or already consumed")
            _, registered_agent, capability_token, delegation_token = pending
            if agent is not registered_agent or envelope.agent_id != self.assert_registered_agent(agent):
                raise PermissionError("Invocation envelope Agent identity mismatch")
            if (envelope.orchestration_id != orchestration_id
                    or envelope.operation_id != operation_id
                    or envelope.arguments_digest != digest
                    or envelope.principal_id != self._principal.principal_id
                    or envelope.runtime_session_id != self._session_id):
                raise PermissionError("Invocation envelope scope mismatch")
            try:
                self.verify_for_use(
                    capability_token, agent_id=envelope.agent_id,
                    action="agent.execute",
                    resource=envelope.capability_resource,
                    task_id=envelope.task_id, delegation_token=delegation_token,
                    agent=agent,
                )
                if self._delegation_registry is not None:
                    if not isinstance(delegation_token, str):
                        raise PermissionError("Delegation grant is unavailable")
                    grant = self._authority.verify_delegation_grant(delegation_token)
                    active = self._delegation_registry.resolve_active(grant_id=grant.grant_id)
                    if (active != grant or grant.grant_id != envelope.delegation_grant_id
                            or hashlib.sha256(delegation_token.encode("utf-8")).hexdigest()
                            != envelope.delegation_token_digest):
                        raise PermissionError("Invocation delegation grant changed or was revoked")
            except Exception:
                # A failed live authorization check permanently burns this
                # pending envelope. It must never become usable if authority
                # or delegation state changes later in the Runtime lifetime.
                del self._pending_invocations[envelope.nonce]
                raise
            del self._pending_invocations[envelope.nonce]
        return {
            "agent_id": envelope.agent_id,
            "task_id": envelope.task_id,
            "orchestration_id": envelope.orchestration_id,
            "principal_id": envelope.principal_id,
            "runtime_session_id": envelope.runtime_session_id,
            "delegation_grant_id": envelope.delegation_grant_id,
            "delegation_token_digest": envelope.delegation_token_digest,
            "operation_id": envelope.operation_id,
            "arguments_digest": envelope.arguments_digest,
            "capability_resource": envelope.capability_resource,
        }

    def invalidate_pending_invocations(self, *, reason: str) -> int:
        """Burn every unconsumed Runtime invocation envelope.

        This is a trusted control-plane hook for Runtime shutdown, session
        revocation, or an administrative authority-change workflow. It does
        not restore or reissue any capability.
        """
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("invalidation reason is required")
        with self._invocation_lock:
            count = len(self._pending_invocations)
            self._pending_invocations.clear()
            return count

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
