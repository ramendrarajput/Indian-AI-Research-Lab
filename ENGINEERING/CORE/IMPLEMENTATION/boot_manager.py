"""
===============================================================================
Project BRAHMA
Boot Manager

File:
    boot_manager.py

Purpose:
    Orchestrates complete Runtime Boot and Shutdown.

Description:
    BootManager is responsible for coordinating the complete runtime
    lifecycle.

    Responsibilities:

        • Build Runtime
        • Execute Startup Sequence
        • Start Runtime Kernel
        • Shutdown Runtime

    BootManager NEVER creates components directly.

    Component creation belongs to RuntimeBuilder.

Author:
    Project BRAHMA
===============================================================================
"""

from __future__ import annotations

import logging
from uuid import uuid4

from .runtime_builder import RuntimeBuilder
from .startup_sequence import StartupSequence
from .shutdown_sequence import ShutdownSequence
from ENGINEERING.AGENTS.ORCHESTRATION.orchestrator import Orchestrator

logger = logging.getLogger(__name__)


class BootManager:
    """
    BRAHMA Runtime Boot Manager.

    Coordinates the complete runtime lifecycle.
    """

    def __init__(
        self, *, session_registry=None, session_lease=None,
        session_signature: bytes | None = None, authenticated_principal=None,
        capability_authority=None, execution_resource: str | None = None,
        security_manager=None, audit_checkpoint_store=None,
        audit_checkpoint_verifier=None, audit_key_registry=None,
        checkpoint_freshness_verifier=None, timestamp_attestation_provider=None,
        tsa_key_registry=None, timestamp_nonce_replay_store=None,
        require_checkpoint_freshness: bool = False,
        emergency_stop_store=None,
        agent_budget_ledger=None,
        emergency_stop_checkpoint_store=None,
        emergency_stop_key_registry=None,
        require_emergency_stop: bool = False,
        tool_bindings=None,
        runtime_execution_gateway=None,
        emergency_stop_controller=None,
        agent_registry=None,
    ) -> None:
        self.context = None
        self._session_registry = session_registry
        self._session_lease = session_lease
        self._session_signature = session_signature
        self._authenticated_principal = authenticated_principal
        self._capability_authority = capability_authority
        self._execution_resource = execution_resource
        self._security_manager = security_manager
        self._audit_checkpoint_store = audit_checkpoint_store
        self._audit_checkpoint_verifier = audit_checkpoint_verifier
        self._audit_key_registry = audit_key_registry
        self._checkpoint_freshness_verifier = checkpoint_freshness_verifier
        self._timestamp_attestation_provider = timestamp_attestation_provider
        self._tsa_key_registry = tsa_key_registry
        self._timestamp_nonce_replay_store = timestamp_nonce_replay_store
        if not isinstance(require_checkpoint_freshness, bool):
            raise TypeError("require_checkpoint_freshness must be a bool.")
        self._require_checkpoint_freshness = require_checkpoint_freshness
        self._tool_bindings = tool_bindings
        self._runtime_execution_gateway = runtime_execution_gateway
        self._emergency_stop_controller = emergency_stop_controller
        self._agent_registry = agent_registry
        if runtime_execution_gateway is not None:
            if emergency_stop_controller is None or agent_budget_ledger is None:
                raise ValueError(
                    "Runtime execution gateway requires the exact EmergencyStopController and Budget Ledger."
                )
            checker = getattr(emergency_stop_controller, "is_bound_to_budget_ledger", None)
            if not callable(checker) or not checker(agent_budget_ledger):
                raise ValueError(
                    "Runtime execution gateway controller must be bound to the supplied exact Budget Ledger."
                )
        if not isinstance(require_emergency_stop, bool):
            raise TypeError("require_emergency_stop must be a bool.")
        if require_emergency_stop and (emergency_stop_store is None or agent_budget_ledger is None):
            raise ValueError("Protected production BootManager requires emergency_stop_store and agent_budget_ledger.")
        if (emergency_stop_store is None) != (agent_budget_ledger is None):
            raise ValueError("emergency_stop_store and agent_budget_ledger must be supplied together.")
        if emergency_stop_store is not None:
            required_stop_methods = ("pending_budget_revocations", "active_stops",
                "mark_budget_revocation_completed", "mark_budget_revocation_failed")
            missing = [name for name in required_stop_methods if not callable(getattr(emergency_stop_store, name, None))]
            if missing:
                raise TypeError("emergency_stop_store missing: " + ", ".join(missing))
            if not callable(getattr(agent_budget_ledger, "revoke_subtree", None)):
                raise TypeError("agent_budget_ledger must implement revoke_subtree().")
        self._emergency_stop_store = emergency_stop_store
        self._agent_budget_ledger = agent_budget_ledger
        self._emergency_stop_checkpoint_store = emergency_stop_checkpoint_store
        self._emergency_stop_key_registry = emergency_stop_key_registry
        if require_emergency_stop and (emergency_stop_checkpoint_store is None or emergency_stop_key_registry is None):
            raise ValueError("Protected production BootManager requires signed Emergency Stop checkpoint store and key registry.")
        if (emergency_stop_checkpoint_store is None) != (emergency_stop_key_registry is None):
            raise ValueError("Emergency Stop checkpoint store and key registry must be supplied together.")
        self._require_emergency_stop = require_emergency_stop
        self._secure_bootstrap = any(value is not None for value in (
            session_registry, session_lease, session_signature,
            authenticated_principal, capability_authority, execution_resource,
            security_manager,
        ))
        if self._require_emergency_stop and not self._secure_bootstrap:
            raise ValueError(
                "Mandatory Emergency Stop production profile requires protected Runtime bootstrap."
            )
        if self._require_checkpoint_freshness and not self._secure_bootstrap:
            raise ValueError("Checkpoint freshness enforcement requires protected Runtime bootstrap.")
        if self._require_checkpoint_freshness:
            required_freshness = {
                "audit_checkpoint_store": self._audit_checkpoint_store,
                "audit_checkpoint_verifier": self._audit_checkpoint_verifier,
                "audit_key_registry": self._audit_key_registry,
                "checkpoint_freshness_verifier": self._checkpoint_freshness_verifier,
                "timestamp_attestation_provider": self._timestamp_attestation_provider,
                "tsa_key_registry": self._tsa_key_registry,
                "timestamp_nonce_replay_store": self._timestamp_nonce_replay_store,
            }
            missing_freshness = [
                name for name, value in required_freshness.items() if value is None
            ]
            if missing_freshness:
                raise ValueError(
                    "Protected Runtime freshness enforcement requires: "
                    + ", ".join(missing_freshness)
                )
        if self._secure_bootstrap and not all(value is not None for value in (
            session_registry, session_lease, session_signature,
            authenticated_principal, capability_authority, execution_resource,
            security_manager,
        )):
            raise ValueError(
                "Protected Runtime bootstrap requires a signed session registry, "
                "lease, signature, authenticated Principal, capability authority, "
                "SecurityManager, and trusted execution resource."
            )
        if execution_resource is not None and (
            not isinstance(execution_resource, str)
            or not execution_resource.strip()
            or execution_resource != execution_resource.strip()
        ):
            raise ValueError("execution_resource must be a normalized non-empty string.")

    # =========================================================================
    # Public API
    # =========================================================================

    def boot(self) -> None:
        """
        Boot the BRAHMA Runtime.
        """

        logger.info("=" * 80)
        logger.info("PROJECT BRAHMA Runtime Boot")
        logger.info("=" * 80)

        try:
            self._reconcile_emergency_stop_before_boot()
            # -----------------------------------------------------------------
            # Build Runtime
            # -----------------------------------------------------------------
            if self._secure_bootstrap:
                session_id = getattr(self._session_lease, "session_id", None)
                self.context = RuntimeBuilder().build(
                    session_registry=self._session_registry,
                    session_lease=self._session_lease,
                    session_signature=self._session_signature,
                    authenticated_principal=self._authenticated_principal,
                    session_id=session_id,
                    security_manager=self._security_manager,
                    audit_checkpoint_store=self._audit_checkpoint_store,
                    audit_checkpoint_verifier=self._audit_checkpoint_verifier,
                    audit_key_registry=self._audit_key_registry,
                    checkpoint_freshness_verifier=self._checkpoint_freshness_verifier,
                    timestamp_attestation_provider=self._timestamp_attestation_provider,
                    tsa_key_registry=self._tsa_key_registry,
                    timestamp_nonce_replay_store=self._timestamp_nonce_replay_store,
                    require_checkpoint_freshness=self._require_checkpoint_freshness,
                    runtime_execution_gateway=self._runtime_execution_gateway,
                    emergency_stop_controller=self._emergency_stop_controller,
                    agent_budget_ledger=self._agent_budget_ledger,
                    agent_registry=self._agent_registry,
                )
            else:
                self.context = RuntimeBuilder().build()

            # -----------------------------------------------------------------
            # Startup
            # -----------------------------------------------------------------
            StartupSequence(self.context).execute()

            # Security dependencies are bound only after the Kernel SAEL is healthy.
            if self._secure_bootstrap:
                self.context.bind_agent_capabilities(
                    authority=self._capability_authority,
                    agent_registry=self.context.agent_registry,
                )
                if self._runtime_execution_gateway is not None:
                    self.context.bind_runtime_execution_gateway(
                        gateway=self._runtime_execution_gateway,
                        stop_controller=self._emergency_stop_controller,
                        budget_ledger=self._agent_budget_ledger,
                    )
                if self._tool_bindings is not None:
                    self.context.bind_tool_access_gateway(bindings=self._tool_bindings)
                self.context.orchestrator = Orchestrator.from_runtime_context(
                    self.context,
                    principal=self._authenticated_principal,
                    resource=self._execution_resource,
                )

            # Start only after every startup component and security binding succeeds.
            self._start_runtime()
        except Exception:
            logger.exception('BRAHMA Runtime boot failed; attempting rollback.')
            try:
                if self._secure_bootstrap:
                    self._revoke_runtime_session("runtime_boot_rollback")
            except Exception:
                logger.exception("Runtime session revocation failed during boot rollback.")
            if self.context is not None:
                try:
                    ShutdownSequence(self.context).execute()
                except Exception:
                    logger.exception('Runtime rollback encountered an additional failure.')
            raise

        logger.info("BRAHMA Runtime is now operational.")


    def _reconcile_emergency_stop_before_boot(self) -> None:
        """Fail closed on unresolved or active durable Emergency Stops."""
        if self._require_emergency_stop and (self._emergency_stop_store is None or self._agent_budget_ledger is None):
            raise PermissionError("Protected production boot requires durable Emergency Stop controls.")
        if self._emergency_stop_store is None:
            return
        if self._require_emergency_stop:
            from ENGINEERING.AGENTS.ORCHESTRATION.emergency_stop_checkpoint import verify_current_emergency_stop_checkpoint
            verify_current_emergency_stop_checkpoint(
                journal_store=self._emergency_stop_store,
                checkpoint_store=self._emergency_stop_checkpoint_store,
                key_registry=self._emergency_stop_key_registry,
            )
        from ENGINEERING.AGENTS.ORCHESTRATION.emergency_stop_reconciler import EmergencyStopReconciler
        result = EmergencyStopReconciler(durable_store=self._emergency_stop_store, budget_ledger=self._agent_budget_ledger).reconcile()
        if result.get("failed") or self._emergency_stop_store.pending_budget_revocations():
            raise PermissionError("Emergency Stop recovery incomplete; Runtime boot denied.")
        if "*" in self._emergency_stop_store.active_stops():
            raise PermissionError("Global Emergency Stop active; Runtime boot denied.")

    # =========================================================================

    def shutdown(self) -> None:
        """
        Shutdown BRAHMA Runtime.
        """

        if self.context is None:

            logger.warning("Runtime not initialized.")

            return

        logger.info("=" * 80)
        logger.info("PROJECT BRAHMA Runtime Shutdown")
        logger.info("=" * 80)

        revocation_error = None
        if self._secure_bootstrap:
            kernel = getattr(self.context, "runtime_kernel", None)
            if kernel is not None:
                kernel.shutdown()
            try:
                self._revoke_runtime_session("runtime_shutdown")
            except Exception as exc:
                revocation_error = exc

        ShutdownSequence(self.context).execute()

        if revocation_error is not None:
            raise RuntimeError(
                "Runtime shutdown completed, but signed session revocation failed."
            ) from revocation_error

        logger.info("BRAHMA Runtime stopped successfully.")

    def _revoke_runtime_session(self, reason: str) -> None:
        """Revoke the signed Runtime session through the trusted registry."""
        context = self.context
        if context is None:
            return
        registry = getattr(context, "session_registry", None)
        session_id = getattr(getattr(context, "metadata", None), "session_id", None)
        if registry is None or not callable(getattr(registry, "revoke", None)):
            raise RuntimeError("Protected Runtime session registry cannot revoke sessions.")
        if not isinstance(session_id, str) or not session_id.strip():
            raise RuntimeError("Protected Runtime has no valid session identifier.")
        registry.revoke(session_id=session_id, reason=reason)

    def execute_agent(self, *, agent, observation, objective, delegation_token=None):
        """Execute an Agent through the trusted Runtime capability boundary.

        This API is available only when BootManager completed protected
        bootstrap. Agent identity is derived from immutable AgentIdentity.uid.
        """
        context = self.context
        if context is None or not self._secure_bootstrap:
            raise PermissionError(
                "Agent execution denied: protected Runtime bootstrap is not configured."
            )
        kernel = context.runtime_kernel
        if kernel is None or not kernel.is_running:
            raise RuntimeError("Runtime Kernel must be running before Agent execution.")
        identity = getattr(agent, "identity", None)
        agent_id = getattr(identity, "uid", None)
        if not isinstance(agent_id, str) or not agent_id.strip() or agent_id != agent_id.strip():
            raise PermissionError("Agent execution denied: canonical AgentIdentity.uid is required.")
        gateway = getattr(context, "runtime_execution_gateway", None)
        if gateway is None or not callable(getattr(gateway, "execute", None)):
            raise PermissionError(
                "Agent execution denied: protected Runtime execution gateway is not bound."
            )
        orchestrator = getattr(context, "orchestrator", None)
        if getattr(orchestrator, "runtime_execution_gateway", None) is not gateway:
            raise PermissionError(
                "Agent execution denied: Orchestrator is not bound to the Runtime execution gateway."
            )
        service = getattr(context, "agent_capability_service", None)
        if service is None or orchestrator is None:
            raise PermissionError("Agent execution denied: Runtime security bindings are incomplete.")

        # A Runtime-owned registry must enroll the exact Agent object before use.
        # This is deliberately not an auto-registration path.
        service.assert_registered_agent(agent)
        task_id = (service.resolve_agent_task(delegation_token, agent=agent)
                    if service.delegation_enabled else str(uuid4()))
        token = service.issue(
            agent_id=agent_id,
            action="agent.execute",
            resource=self._execution_resource,
            task_id=task_id,
            delegation_token=delegation_token,
            agent=agent,
        )
        orchestrator.initialize(observation=observation, objective=objective)
        if context.resolve("tool_access_gateway") is not None:
            orchestrator.context.tool_access = context.bind_agent_tool_access(
                agent=agent, task_id=task_id, delegation_token=delegation_token,
            )
        return orchestrator.execute_pipeline(
            agent, capability_token=token, task_id=task_id,
            delegation_token=delegation_token,
        )

    # =========================================================================

    def _start_runtime(self) -> None:
        """
        Start Runtime Kernel.
        """

        kernel = self.context.runtime_kernel

        if kernel is None:

            logger.warning("Runtime Kernel not available.")

            return

        kernel.start()

    # =========================================================================

    @property
    def runtime(self):
        """
        Return Runtime Context.
        """

        return self.context