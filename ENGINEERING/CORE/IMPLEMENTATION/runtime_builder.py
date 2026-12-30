"""
===============================================================================
Project BRAHMA
Runtime Builder

Constructs the complete BRAHMA Runtime. RuntimeBuilder creates dependencies;
it never executes the Runtime.
===============================================================================
"""
from __future__ import annotations

import uuid
from pathlib import Path

from .runtime_context import RuntimeContext
from .security_manager import SecurityManager
from ENGINEERING.CORE.EVENTBUS.event_bus import EventBus
from .runtime_kernel import RuntimeKernel


class RuntimeBuilder:
    """Builds the RuntimeContext and its core dependencies."""

    def build(
        self, *, session_registry=None, authority_database: str | Path | None = None,
        session_lease=None, session_signature: bytes | None = None,
        authenticated_principal=None, session_id: str | None = None,
        security_manager=None, audit_checkpoint_store=None,
        audit_checkpoint_verifier=None, audit_key_registry=None,
        checkpoint_freshness_verifier=None, timestamp_attestation_provider=None,
        tsa_key_registry=None, timestamp_nonce_replay_store=None,
        trust_root_chain=None, require_trust_root_chain: bool = False,
        require_checkpoint_freshness: bool = False,
        runtime_execution_gateway=None,
        emergency_stop_controller=None,
        agent_budget_ledger=None,
        agent_registry=None,
    ) -> RuntimeContext:
        """Build Runtime services and optionally bind a shared authority journal.

        The signed-session issuer/verifier is deployment-owned and must be
        injected as an already constructed registry. RuntimeBuilder never
        creates signing keys or invents an authenticated Principal.

        Set require_checkpoint_freshness=True in production deployments that
        require TSA-backed checkpoint freshness. The default remains False
        only for explicit compatibility with legacy/test integrations.

        A Runtime execution gateway is accepted only with the exact stop
        controller and budget ledger that its SecureAgentExecutor uses.
        """
        if runtime_execution_gateway is not None:
            if emergency_stop_controller is None or agent_budget_ledger is None:
                raise ValueError(
                    "Runtime execution gateway requires EmergencyStopController and Agent Budget Ledger."
                )
            checker = getattr(emergency_stop_controller, "is_bound_to_budget_ledger", None)
            if not callable(checker) or not checker(agent_budget_ledger):
                raise ValueError(
                    "EmergencyStopController is not bound to the exact supplied Agent Budget Ledger."
                )
            sealed = getattr(runtime_execution_gateway, "is_sealed", None)
            dependencies = getattr(runtime_execution_gateway, "is_bound_to_runtime_dependencies", None)
            if not callable(sealed) or not sealed():
                raise PermissionError("Runtime execution gateway must be sealed before Runtime construction.")
            if not callable(dependencies):
                raise TypeError("Runtime execution gateway must expose full dependency identity verification.")
        if require_trust_root_chain:
            self._verify_trust_root_dependencies(
                trust_root_chain=trust_root_chain,
                audit_key_registry=audit_key_registry,
                tsa_key_registry=tsa_key_registry,
                required=True,
            )
        elif trust_root_chain is not None:
            self._verify_trust_root_dependencies(
                trust_root_chain=trust_root_chain,
                audit_key_registry=audit_key_registry,
                tsa_key_registry=tsa_key_registry,
                required=False,
            )
        if require_checkpoint_freshness:
            required = {
                "session_registry": session_registry,
                "audit_checkpoint_store": audit_checkpoint_store,
                "audit_checkpoint_verifier": audit_checkpoint_verifier,
                "audit_key_registry": audit_key_registry,
                "checkpoint_freshness_verifier": checkpoint_freshness_verifier,
                "timestamp_attestation_provider": timestamp_attestation_provider,
                "tsa_key_registry": tsa_key_registry,
                "timestamp_nonce_replay_store": timestamp_nonce_replay_store,
            }
            missing = [name for name, value in required.items() if value is None]
            if missing:
                raise ValueError(
                    "Production checkpoint freshness enforcement requires: "
                    + ", ".join(missing)
                )
        context = RuntimeContext()
        if runtime_execution_gateway is not None:
            context.runtime_execution_gateway = runtime_execution_gateway
            context.emergency_stop_controller = emergency_stop_controller
            context.agent_budget_ledger = agent_budget_ledger
        context.trust_root_chain = trust_root_chain
        context.audit_key_registry = audit_key_registry
        context.tsa_key_registry = tsa_key_registry
        context.require_trust_root_chain = require_trust_root_chain
        self._initialize_metadata(context)
        if session_id is not None:
            if not isinstance(session_id, str) or not session_id.strip() or session_id != session_id.strip():
                raise ValueError("session_id must be a normalized non-empty string.")
            context.metadata.session_id = session_id
        self._bind_authority_storage(
            context, session_registry=session_registry,
            authority_database=authority_database,
            session_lease=session_lease, session_signature=session_signature,
            authenticated_principal=authenticated_principal,
            audit_checkpoint_store=audit_checkpoint_store,
            audit_checkpoint_verifier=audit_checkpoint_verifier,
            audit_key_registry=audit_key_registry,
            checkpoint_freshness_verifier=checkpoint_freshness_verifier,
            timestamp_attestation_provider=timestamp_attestation_provider,
            tsa_key_registry=tsa_key_registry,
            timestamp_nonce_replay_store=timestamp_nonce_replay_store,
        )
        self._build_configuration(context)
        self._build_registries(context, agent_registry=agent_registry)
        self._build_event_bus(context)
        self._build_memory(context)
        self._build_storage(context)
        self._build_security(context, security_manager=security_manager)
        self._build_observability(context)
        self._build_lifecycle(context)
        self._build_runtime_kernel(context)
        # Register the signed lease only after every Runtime dependency has
        # been constructed and validated. Earlier failure must not leave an
        # active session for a Runtime that never finished building.
        if context.session_registry is not None:
            # Re-check immediately before activation to narrow the gap between
            # initial bootstrap validation and durable session registration.
            context.session_registry.verify_integrity()
            if audit_checkpoint_store is not None:
                checkpoint = context.session_registry.verify_external_audit_checkpoint(
                    checkpoint_store=audit_checkpoint_store,
                    signature_verifier=audit_checkpoint_verifier,
                    key_registry=audit_key_registry,
                )
                if checkpoint_freshness_verifier is not None:
                    self._verify_checkpoint_freshness(
                        context.session_registry, checkpoint,
                        checkpoint_freshness_verifier, timestamp_attestation_provider,
                    )
            context.session_registry.register(session_lease, session_signature)
        return context

    def _bind_authority_storage(
        self, context: RuntimeContext, *, session_registry,
        authority_database: str | Path | None,
        session_lease, session_signature: bytes | None, authenticated_principal,
        audit_checkpoint_store=None, audit_checkpoint_verifier=None,
        audit_key_registry=None, checkpoint_freshness_verifier=None,
        timestamp_attestation_provider=None, tsa_key_registry=None,
        timestamp_nonce_replay_store=None,
    ) -> None:
        """Bind Session Registry and Task State Store to one SQLite file."""
        if session_registry is None:
            if (audit_checkpoint_store is not None or audit_checkpoint_verifier is not None
                    or audit_key_registry is not None or checkpoint_freshness_verifier is not None
                    or timestamp_attestation_provider is not None or tsa_key_registry is not None
                    or timestamp_nonce_replay_store is not None):
                raise ValueError("External audit checkpoint verification requires a trusted session_registry.")
            if (authority_database is not None or session_lease is not None or session_signature is not None
                    or authenticated_principal is not None):
                raise ValueError("Authority database and signed lease require an injected trusted session_registry.")
            return
        database = getattr(session_registry, "database", None)
        if not isinstance(database, str) or not database.strip() or database == ":memory:":
            raise ValueError("Atomic Runtime recovery requires a file-backed Session Registry.")
        integrity_check = getattr(session_registry, "verify_integrity", None)
        if not callable(integrity_check):
            raise TypeError("session_registry must implement verify_integrity().")
        # Integrity is checked before any protected Runtime components are built.
        # A missing/corrupt security journal must never reach session activation.
        integrity_check()
        if (checkpoint_freshness_verifier is None) != (timestamp_attestation_provider is None):
            raise ValueError("Checkpoint freshness verifier and timestamp attestation provider must be supplied together.")
        if checkpoint_freshness_verifier is not None:
            if tsa_key_registry is None or timestamp_nonce_replay_store is None:
                raise ValueError("RuntimeBuilder freshness enforcement requires TSA key registry and remote nonce replay store.")
            if not callable(getattr(tsa_key_registry, "verify_integrity", None)):
                raise TypeError("tsa_key_registry must implement verify_integrity().")
            tsa_key_registry.verify_integrity()
            if not callable(getattr(timestamp_nonce_replay_store, "consume", None)):
                raise TypeError("timestamp_nonce_replay_store must implement consume().")
            if not callable(getattr(checkpoint_freshness_verifier, "assert_security_dependencies", None)):
                raise TypeError("Freshness verifier must support security dependency binding.")
            checkpoint_freshness_verifier.assert_security_dependencies(
                authority_key_registry=tsa_key_registry,
                nonce_replay_store=timestamp_nonce_replay_store,
            )
            if not callable(getattr(checkpoint_freshness_verifier, "verify", None)):
                raise TypeError("checkpoint_freshness_verifier must implement verify().")
            if not callable(timestamp_attestation_provider):
                raise TypeError("timestamp_attestation_provider must be callable.")
            if audit_checkpoint_store is None:
                raise ValueError("Checkpoint freshness enforcement requires an external checkpoint store.")
        if audit_key_registry is not None:
            if not callable(getattr(audit_key_registry, "verify_integrity", None)):
                raise TypeError("audit_key_registry must implement verify_integrity().")
            audit_key_registry.verify_integrity()
            if audit_checkpoint_store is None:
                raise ValueError("Audit key registry requires an external checkpoint store.")
        if (audit_checkpoint_store is None) != (audit_checkpoint_verifier is None) and audit_key_registry is None:
            raise ValueError("External audit checkpoint store and verifier must be supplied together.")
        if audit_checkpoint_store is not None:
            checkpoint = session_registry.verify_external_audit_checkpoint(
                checkpoint_store=audit_checkpoint_store,
                signature_verifier=audit_checkpoint_verifier,
                key_registry=audit_key_registry,
            )
            if checkpoint_freshness_verifier is not None:
                self._verify_checkpoint_freshness(
                    session_registry, checkpoint,
                    checkpoint_freshness_verifier, timestamp_attestation_provider,
                )
        if not callable(getattr(session_registry, "assert_active", None)):
            raise TypeError("session_registry must implement assert_active().")
        if not callable(getattr(session_registry, "session_authority_epoch", None)):
            raise TypeError("session_registry must implement Principal epoch fencing.")
        if not callable(getattr(session_registry, "current_time", None)):
            raise TypeError("session_registry must expose its validated clock.")
        configured_database = str(authority_database) if authority_database is not None else database
        if configured_database == ":memory:":
            raise ValueError("Atomic Runtime recovery cannot use an in-memory database.")
        if Path(configured_database).resolve() != Path(database).resolve():
            raise ValueError("Session Registry and Task State Store must use the same SQLite database file.")
        from ENGINEERING.AGENTS.ORCHESTRATION.task_state_store import SQLiteTaskStateStore
        from ENGINEERING.CORE.IMPLEMENTATION.runtime_session_registry import RuntimeSessionLease
        from ENGINEERING.CORE.IMPLEMENTATION.security_manager import Principal
        if not isinstance(session_lease, RuntimeSessionLease) or not isinstance(session_signature, bytes):
            raise PermissionError("Runtime bootstrap requires a signed RuntimeSessionLease from the trusted control plane.")
        if not isinstance(authenticated_principal, Principal) or not authenticated_principal.authenticated:
            raise PermissionError("Runtime bootstrap requires a trusted authenticated Principal.")
        if authenticated_principal.principal_id != session_lease.principal_id:
            raise PermissionError("Authenticated Principal must match the signed Runtime lease Principal.")
        if session_lease.session_id != context.metadata.session_id:
            raise PermissionError("Signed Runtime lease session_id must match the Runtime instance session_id.")
        context.authenticated_principal = authenticated_principal
        context.session_registry = session_registry
        context.task_state_store = SQLiteTaskStateStore(database)

    @staticmethod
    def _verify_trust_root_dependencies(
        *, trust_root_chain, audit_key_registry, tsa_key_registry,
        required: bool,
    ) -> None:
        """Validate one shared, pinned trust-root chain before Runtime construction."""
        supplied = (trust_root_chain, audit_key_registry, tsa_key_registry)
        if not any(value is not None for value in supplied):
            if required:
                raise ValueError(
                    "Protected Runtime startup requires trust_root_chain, "
                    "audit_key_registry and tsa_key_registry."
                )
            return
        if any(value is None for value in supplied):
            raise ValueError(
                "Trust-root integration requires the chain and both Audit/TSA registries."
            )
        if not callable(getattr(trust_root_chain, "verify_integrity", None)):
            raise TypeError("trust_root_chain must implement verify_integrity().")
        if not callable(getattr(trust_root_chain, "current_root", None)):
            raise TypeError("trust_root_chain must implement current_root().")
        if not callable(getattr(audit_key_registry, "verify_integrity", None)):
            raise TypeError("audit_key_registry must implement verify_integrity().")
        if not callable(getattr(tsa_key_registry, "verify_integrity", None)):
            raise TypeError("tsa_key_registry must implement verify_integrity().")
        if getattr(audit_key_registry, "trust_root_chain", None) is not trust_root_chain:
            raise ValueError("Audit registry is not bound to the Runtime trust-root chain.")
        tsa_chain = getattr(tsa_key_registry, "trust_root_chain", None)
        if tsa_chain is not trust_root_chain:
            raise ValueError("TSA registry is not bound to the Runtime trust-root chain.")
        trust_root_chain.verify_integrity()
        audit_key_registry.verify_integrity()
        tsa_key_registry.verify_integrity()
        current = trust_root_chain.current_root()
        if not isinstance(current, bytes) or len(current) != 32:
            raise RuntimeError("Runtime trust-root chain returned an invalid current root.")

    @staticmethod
    def _verify_checkpoint_freshness(
        session_registry, checkpoint, freshness_verifier, timestamp_attestation_provider,
    ) -> None:
        """Enforce a fresh, checkpoint-bound TSA attestation at each protected gate.

        The provider must return a new (attestation, signature) pair on every
        invocation. The verifier's nonce store rejects reuse. Provider or
        verifier failures propagate and prevent Runtime activation.
        """
        if freshness_verifier is None or timestamp_attestation_provider is None:
            raise PermissionError("Protected Runtime startup requires checkpoint freshness enforcement.")
        from .runtime_checkpoint_freshness import CheckpointTimestampAttestation
        supplied = timestamp_attestation_provider(checkpoint)
        if (not isinstance(supplied, tuple) or len(supplied) != 2
                or not isinstance(supplied[0], CheckpointTimestampAttestation)
                or not isinstance(supplied[1], bytes) or not supplied[1]):
            raise TypeError("Timestamp attestation provider must return (CheckpointTimestampAttestation, signature_bytes).")
        attestation, attestation_signature = supplied
        freshness_verifier.verify(
            checkpoint_payload=checkpoint.canonical_bytes(),
            checkpoint_signature=checkpoint.signature,
            attestation=attestation,
            attestation_signature=attestation_signature,
            now=session_registry.current_time(),
        )

    def _initialize_metadata(self, context: RuntimeContext) -> None:
        context.metadata.session_id = str(uuid.uuid4())

    def _build_configuration(self, context: RuntimeContext) -> None:
        context.configuration = {}

    def _build_registries(self, context: RuntimeContext, *, agent_registry=None) -> None:
        from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_registry import OrchestrationRegistry
        if agent_registry is not None and not callable(getattr(agent_registry, "assert_registered", None)):
            raise TypeError("Injected trusted Agent registry must implement assert_registered().")
        context.service_registry = None
        context.tool_registry = None
        context.provider_registry = None
        # A per-Runtime registry prevents global Agent state from crossing sessions.
        context.agent_registry = agent_registry if agent_registry is not None else OrchestrationRegistry()
        context.workflow_registry = None
        context.plugin_registry = None

    def _build_event_bus(self, context: RuntimeContext) -> None:
        context.event_bus = EventBus()

    def _build_memory(self, context: RuntimeContext) -> None:
        context.memory_manager = None

    def _build_storage(self, context: RuntimeContext) -> None:
        context.storage_manager = None

    def _build_security(self, context: RuntimeContext, *, security_manager=None) -> None:
        # A configured manager is injected only by trusted bootstrap. Otherwise
        # retain the deny-by-default baseline.
        if security_manager is not None:
            if not callable(getattr(security_manager, "initialize", None)):
                raise TypeError("Injected SecurityManager must implement initialize().")
            if not callable(getattr(security_manager, "authorize", None)):
                raise TypeError("Injected SecurityManager must implement authorize().")
            if not callable(getattr(security_manager, "health", None)):
                raise TypeError("Injected SecurityManager must implement health().")
            context.security_manager = security_manager
        else:
            context.security_manager = SecurityManager()

    def _build_observability(self, context: RuntimeContext) -> None:
        context.logger = None
        context.metrics = None
        context.tracer = None

    def _build_lifecycle(self, context: RuntimeContext) -> None:
        context.lifecycle_manager = None

    def _build_runtime_kernel(self, context: RuntimeContext) -> None:
        context.runtime_kernel = RuntimeKernel(context)
