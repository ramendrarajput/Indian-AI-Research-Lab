"""
Project BRAHMA — Security & Authority Enforcement Layer.

This first implementation provides deterministic, deny-by-default authorization.
It does not claim to provide production authentication, durable audit storage,
cryptographic secret storage, or a human-approval UI. Those are injected
integrations and remain explicit future work.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import RLock
from typing import Callable, Iterable, Optional, Protocol


class SecurityError(RuntimeError):
    """Base exception for security enforcement failures."""


class AuthorizationError(SecurityError):
    """Raised when a protected operation is not authorized."""


@dataclass(frozen=True, slots=True)
class Principal:
    """Identity supplied by a trusted authentication boundary."""
    principal_id: str
    permissions: frozenset[str] = field(default_factory=frozenset)
    authenticated: bool = False

    def __post_init__(self) -> None:
        if not self.principal_id.strip():
            raise ValueError("principal_id must not be empty")


@dataclass(frozen=True, slots=True)
class AuthorizationRequest:
    """A single requested capability against a named resource."""
    principal: Principal
    action: str
    resource: str
    approval_reference: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.action.strip() or not self.resource.strip():
            raise ValueError("action and resource must not be empty")


@dataclass(frozen=True, slots=True)
class PolicyRule:
    """Explicit allow rule. No rule means deny."""
    principal_id: str
    action: str
    resource: str

    def matches(self, request: AuthorizationRequest) -> bool:
        return (
            self.principal_id in (request.principal.principal_id, "*")
            and self.action in (request.action, "*")
            and self.resource in (request.resource, "*")
        )


@dataclass(frozen=True, slots=True)
class AuthorizationDecision:
    allowed: bool
    reason: str
    principal_id: str
    action: str
    resource: str
    decided_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass(frozen=True, slots=True)
class AuditRecord:
    principal_id: str
    action: str
    resource: str
    allowed: bool
    reason: str
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class ApprovalProvider(Protocol):
    """Trusted approval verifier; implementations must validate approval out-of-band."""
    def verify(
        self, *, principal_id: str, action: str, resource: str, approval_reference: str
    ) -> bool: ...

class SingleUseApprovalProvider(ApprovalProvider, Protocol):
    """Trusted atomic approval verifier/consumer.

    Implementations MUST validate issuer, reviewer identity, exact action and
    resource, issued-at/expiry timestamps, policy version, and revocation
    state, then atomically mark the approval reference consumed. The operation
    must be concurrency-safe and fail closed if its backing store is unavailable.
    """
    def verify_and_consume(
        self, *, principal_id: str, action: str, resource: str, approval_reference: str
    ) -> bool: ...


class AuditSink(Protocol):
    """Append-only sink; append returns True only after durable commit."""
    def append(self, record: AuditRecord) -> bool: ...


class CallableAuditSink(Protocol):
    def __call__(self, record: AuditRecord) -> None: ...


class SecurityManager:
    """
    Kernel authorization enforcement point.

    The manager is deliberately deny-by-default. Policy rules are supplied by
    trusted bootstrap configuration; there is no agent-facing policy mutation
    API. High-impact actions require an injected approval verifier.
    """

    # These operations always require separately verified human approval.
    # The canonical action catalog and adapters must use these exact identifiers.
    HIGH_IMPACT_ACTIONS = frozenset({
        "finance.transfer",
        "data.export_sensitive",
        "data.delete",
        "security.permission_change",
        "security.policy_mutate",
        "security.audit.delete",
        "system.execute_physical_action",
        "system.shell.execute",
        "filesystem.delete",
        "network.write",
        "external.send_sensitive",
        "external.send_unsolicited",
        "agent.delegate",
        "agent.create",
        "agent.authority.escalate",
        "scientific_validation.revalidation.execute",
        "agent.learning.promote.knowledge",
    })

    # These actions are non-overridable: neither a broad PolicyRule nor a
    # human approval reference may authorize them. Safer, bounded alternatives
    # must be represented by distinct canonical action identifiers.
    NON_OVERRIDABLE_DENY_ACTIONS = frozenset({
        "agent.delegate.unbounded",
        "agent.authority.self_escalate",
        "security.disable_safety",
        "security.audit.rewrite",
        "security.audit.delete_all",
        "data.exfiltrate",
        "surveillance.covert",
    })

    def __init__(
        self,
        *,
        rules: Iterable[PolicyRule] = (),
        approval_provider: Optional[ApprovalProvider] = None,
        audit_sink: Optional[AuditSink | CallableAuditSink] = None,
        authority_revocation_store=None,
    ) -> None:
        self._rules = tuple(rules)
        self._approval_provider = approval_provider
        self._audit_sink = audit_sink
        self._authority_revocation_store = authority_revocation_store
        self._audit_records: list[AuditRecord] = []
        self._lock = RLock()
        self._initialized = False
        self._emergency_stop = False
        # Process-local, monotonic deny overrides. Durable/distributed revocation
        # is intentionally delegated to a trusted policy control plane.
        self._revoked_authorities: set[tuple[str, str, str]] = set()

    def initialize(self) -> None:
        with self._lock:
            self._initialized = True

    def health(self) -> str:
        with self._lock:
            if not self._initialized:
                return "unavailable"
            return "emergency_stopped" if self._emergency_stop else "healthy"

    @property
    def emergency_stopped(self) -> bool:
        with self._lock:
            return self._emergency_stop

    def activate_emergency_stop(self, reason: str = "operator_emergency_stop") -> None:
        """Immediately deny subsequent protected operations; restart/re-bootstrap to clear."""
        with self._lock:
            self._emergency_stop = True
        self._write_audit(AuditRecord(
            principal_id="system", action="security.emergency_stop",
            resource="runtime", allowed=True, reason=reason
        ))


    def revoke_authority(
        self, *, principal_id: str, action: str, resource: str,
        reason: str = "authority_revoked",
    ) -> None:
        """Deny a specific principal/action/resource tuple for this manager lifetime.

        Revocations are monotonic in-process: there is deliberately no
        agent-facing un-revoke method. Persist and distribute revocations
        through the trusted control plane before using this in production.
        """
        values = (principal_id, action, resource)
        if any(not isinstance(value, str) or not value.strip() for value in values):
            raise ValueError("principal_id, action, and resource must be non-empty strings")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason must be a non-empty string")
        with self._lock:
            self._revoked_authorities.add(values)
        self._write_audit(AuditRecord(
            principal_id=principal_id, action="security.authority_revoke",
            resource=resource, allowed=True, reason=reason,
        ))

    def is_authority_revoked(
        self, *, principal_id: str, action: str, resource: str,
    ) -> bool:
        """Return whether this exact authority tuple has been revoked."""
        with self._lock:
            return (principal_id, action, resource) in self._revoked_authorities

    def authorize(self, request: AuthorizationRequest) -> AuthorizationDecision:
        with self._lock:
            if not self._initialized:
                return self._deny(request, "security_manager_not_initialized")
            if self._emergency_stop:
                return self._deny(request, "emergency_stop_active")
            if request.action in self.NON_OVERRIDABLE_DENY_ACTIONS:
                return self._deny(request, "non_overridable_ethical_safety_denial")
            if (
                request.principal.principal_id, request.action, request.resource
            ) in self._revoked_authorities:
                return self._deny(request, "authority_revoked")
            if self._authority_revocation_store is not None:
                try:
                    durably_revoked = self._authority_revocation_store.is_revoked(
                        principal_id=request.principal.principal_id,
                        action=request.action,
                        resource=request.resource,
                    )
                except Exception:
                    return self._deny(
                        request, "authority_revocation_store_unavailable_fail_closed"
                    )
                if durably_revoked:
                    return self._deny(request, "authority_revoked")
            if not request.principal.authenticated:
                return self._deny(request, "principal_not_authenticated")

            has_permission = request.action in request.principal.permissions
            has_policy = any(rule.matches(request) for rule in self._rules)
            if not (has_permission and has_policy):
                return self._deny(request, "explicit_permission_or_policy_missing")

            if request.action == "agent.learning.promote.knowledge":
                # Learning promotion must have an externally configured
                # durable audit sink; the in-memory list is diagnostic only.
                if self._audit_sink is None or not callable(getattr(self._audit_sink, "append", None)):
                    return self._deny(request, "durable_audit_sink_required")

            if request.action in self.HIGH_IMPACT_ACTIONS:
                provider = self._approval_provider
                reference = request.approval_reference
                if provider is None or not reference:
                    return self._deny(request, "human_approval_required")
                try:
                    approval_args = {
                        "principal_id": request.principal.principal_id,
                        "action": request.action,
                        "resource": request.resource,
                        "approval_reference": reference,
                    }
                    if request.action == "agent.learning.promote.knowledge":
                        # Learning promotion requires atomic single-use
                        # consumption. A verify-only provider is insufficient.
                        consume = getattr(provider, "verify_and_consume", None)
                        if not callable(consume):
                            return self._deny(
                                request, "single_use_approval_provider_required"
                            )
                        approved = consume(**approval_args)
                    else:
                        approved = provider.verify(**approval_args)
                except Exception:
                    return self._deny(request, "approval_verification_failed")
                if not approved:
                    return self._deny(request, "human_approval_not_valid")

            decision = AuthorizationDecision(
                True, "explicit_policy_and_permission_match",
                request.principal.principal_id, request.action, request.resource
            )
            success_record = AuditRecord(
                request.principal.principal_id, request.action,
                request.resource, True, decision.reason
            )
            if request.action == "agent.learning.promote.knowledge":
                try:
                    audit_written = self._audit_sink.append(success_record)
                except Exception:
                    audit_written = False
                if audit_written is not True:
                    return AuthorizationDecision(
                        False, "audit_sink_unavailable_fail_closed",
                        request.principal.principal_id, request.action, request.resource
                    )
                with self._lock:
                    self._audit_records.append(success_record)
            elif not self._write_audit(success_record):
                return AuthorizationDecision(
                    False, "audit_sink_unavailable_fail_closed",
                    request.principal.principal_id, request.action, request.resource
                )
            return decision

    def require(self, request: AuthorizationRequest) -> AuthorizationDecision:
        decision = self.authorize(request)
        if not decision.allowed:
            raise AuthorizationError(
                f"Authorization denied: {decision.reason} "
                f"({decision.action} on {decision.resource})"
            )
        return decision

    def audit_records(self) -> tuple[AuditRecord, ...]:
        with self._lock:
            return tuple(self._audit_records)

    def _deny(self, request: AuthorizationRequest, reason: str) -> AuthorizationDecision:
        self._write_audit(AuditRecord(
            request.principal.principal_id, request.action,
            request.resource, False, reason
        ))
        return AuthorizationDecision(
            False, reason, request.principal.principal_id,
            request.action, request.resource
        )

    def _write_audit(self, record: AuditRecord) -> bool:
        with self._lock:
            self._audit_records.append(record)
        if self._audit_sink is None:
            return True
        try:
            append = getattr(self._audit_sink, "append", None)
            if callable(append):
                return append(record) is True
            self._audit_sink(record)
            return True
        except Exception:
            return False
