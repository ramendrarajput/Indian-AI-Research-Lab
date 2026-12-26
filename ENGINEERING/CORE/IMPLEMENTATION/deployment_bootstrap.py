"""Deployment-owned composition for protected Runtime bootstrap.

This helper composes existing trusted authentication and lease boundaries.
It is not an OAuth/OIDC adapter and does not verify provider assertions itself.
"""
from __future__ import annotations

import uuid
from typing import Callable


class ProtectedRuntimeBootstrapProvider:
    """Build BootManager inputs from injected deployment trust components.

    The assertion supplier, authenticator, policy resolver, audit sink, lease
    signer/issuer, signature-verifying Session Registry, capability authority,
    and SecurityManager are all deployment-owned. No credentials or policy
    grants are created by this class.
    """

    def __init__(
        self,
        *,
        assertion_supplier: Callable[[], object],
        principal_boundary,
        lease_issuer,
        session_registry,
        capability_authority,
        execution_resource: str,
        security_manager,
        session_id_factory: Callable[[], str] | None = None,
        lease_lifetime_seconds: int = 900,
        audit_checkpoint_store=None,
        audit_checkpoint_verifier=None,
        audit_key_registry=None,
        checkpoint_freshness_verifier=None,
        timestamp_attestation_provider=None,
        tsa_key_registry=None,
        timestamp_nonce_replay_store=None,
        require_checkpoint_freshness: bool = False,
        emergency_stop_store=None,
        agent_budget_ledger=None,
        require_emergency_stop: bool = False,
    ) -> None:
        if not callable(assertion_supplier):
            raise TypeError("assertion_supplier must be callable")
        if not callable(getattr(principal_boundary, "authenticate_and_issue_lease", None)):
            raise TypeError("principal_boundary must implement authenticate_and_issue_lease()")
        if not callable(getattr(lease_issuer, "issue", None)):
            raise TypeError("lease_issuer must implement issue()")
        if not callable(getattr(session_registry, "register", None)):
            raise TypeError("session_registry must implement register()")
        if not callable(getattr(capability_authority, "issue", None)) or not callable(
            getattr(capability_authority, "verify", None)
        ):
            raise TypeError(
                "capability_authority must implement issue() and verify()"
            )
        if not isinstance(execution_resource, str) or not execution_resource.strip() or execution_resource != execution_resource.strip():
            raise ValueError("execution_resource must be a normalized non-empty string")
        if not callable(getattr(security_manager, "authorize", None)):
            raise TypeError("security_manager must implement authorize()")
        if not callable(getattr(security_manager, "initialize", None)) or not callable(getattr(security_manager, "health", None)):
            raise TypeError("security_manager must implement initialize() and health()")
        if isinstance(lease_lifetime_seconds, bool) or not isinstance(lease_lifetime_seconds, int) or lease_lifetime_seconds < 1:
            raise ValueError("lease_lifetime_seconds must be a positive integer")
        factory = session_id_factory or (lambda: uuid.uuid4().hex)
        if not callable(factory):
            raise TypeError("session_id_factory must be callable")

        self._assertion_supplier = assertion_supplier
        self._principal_boundary = principal_boundary
        self._lease_issuer = lease_issuer
        self._session_registry = session_registry
        self._capability_authority = capability_authority
        self._execution_resource = execution_resource
        self._security_manager = security_manager
        self._session_id_factory = factory
        if not isinstance(require_checkpoint_freshness, bool):
            raise TypeError("require_checkpoint_freshness must be a bool")
        freshness_components = {
            "audit_checkpoint_store": audit_checkpoint_store,
            "audit_checkpoint_verifier": audit_checkpoint_verifier,
            "audit_key_registry": audit_key_registry,
            "checkpoint_freshness_verifier": checkpoint_freshness_verifier,
            "timestamp_attestation_provider": timestamp_attestation_provider,
            "tsa_key_registry": tsa_key_registry,
            "timestamp_nonce_replay_store": timestamp_nonce_replay_store,
        }
        if require_checkpoint_freshness:
            missing = [name for name, value in freshness_components.items() if value is None]
            if missing:
                raise ValueError(
                    "Protected deployment freshness enforcement requires: " + ", ".join(missing)
                )
        self._freshness_components = freshness_components
        self._audit_checkpoint_verifier = audit_checkpoint_verifier
        self._require_checkpoint_freshness = require_checkpoint_freshness
        if not isinstance(require_emergency_stop, bool):
            raise TypeError("require_emergency_stop must be a bool")
        if require_emergency_stop and (
            emergency_stop_store is None or agent_budget_ledger is None
        ):
            raise ValueError(
                "Protected production bootstrap requires emergency_stop_store "
                "and agent_budget_ledger"
            )
        if (emergency_stop_store is None) != (agent_budget_ledger is None):
            raise ValueError("emergency_stop_store and agent_budget_ledger must be supplied together")
        if emergency_stop_store is not None:
            required = ("pending_budget_revocations", "mark_budget_revocation_completed",
                        "mark_budget_revocation_failed", "active_stops")
            missing = [name for name in required if not callable(getattr(emergency_stop_store, name, None))]
            if missing:
                raise TypeError("emergency_stop_store missing: " + ", ".join(missing))
            if not callable(getattr(agent_budget_ledger, "revoke_subtree", None)):
                raise TypeError("agent_budget_ledger must implement revoke_subtree()")
        self._emergency_stop_store = emergency_stop_store
        self._agent_budget_ledger = agent_budget_ledger
        self._require_emergency_stop = require_emergency_stop
        self._lease_lifetime_seconds = lease_lifetime_seconds

    def __call__(self) -> dict:
        """Reconcile durable Emergency Stops before issuing protected boot inputs."""
        if self._emergency_stop_store is not None:
            from ENGINEERING.AGENTS.ORCHESTRATION.emergency_stop_reconciler import EmergencyStopReconciler
            recovery = EmergencyStopReconciler(
                durable_store=self._emergency_stop_store,
                budget_ledger=self._agent_budget_ledger,
            ).reconcile()
            if recovery.get("failed") or self._emergency_stop_store.pending_budget_revocations():
                raise PermissionError("Emergency Stop recovery incomplete; Runtime bootstrap denied")
            if "*" in self._emergency_stop_store.active_stops():
                raise PermissionError("Global Emergency Stop active; Runtime bootstrap denied")
        session_id = self._session_id_factory()
        if not isinstance(session_id, str) or not session_id.strip() or session_id != session_id.strip():
            raise ValueError("session_id_factory returned an invalid session ID")

        assertion = self._assertion_supplier()
        authenticated = self._principal_boundary.authenticate_and_issue_lease(
            assertion,
            session_id=session_id,
            lease_issuer=self._lease_issuer,
            lifetime_seconds=self._lease_lifetime_seconds,
        )
        principal = getattr(authenticated, "principal", None)
        lease = getattr(authenticated, "lease", None)
        signature = getattr(authenticated, "signature", None)
        if (
            principal is None
            or not getattr(principal, "authenticated", False)
            or getattr(lease, "session_id", None) != session_id
            or getattr(lease, "principal_id", None) != getattr(principal, "principal_id", None)
            or not isinstance(signature, bytes)
            or not signature
        ):
            raise PermissionError("Trusted authentication boundary returned an invalid Runtime session")

        result = {
            "session_registry": self._session_registry,
            "session_lease": lease,
            "session_signature": signature,
            "authenticated_principal": principal,
            "capability_authority": self._capability_authority,
            "execution_resource": self._execution_resource,
            "security_manager": self._security_manager,
        }
        if self._require_checkpoint_freshness or any(
            value is not None for value in self._freshness_components.values()
        ) or self._audit_checkpoint_verifier is not None:
            result.update(self._freshness_components)
            result["audit_checkpoint_verifier"] = self._audit_checkpoint_verifier
            result["require_checkpoint_freshness"] = self._require_checkpoint_freshness
        return result
