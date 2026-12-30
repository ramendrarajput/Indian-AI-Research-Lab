"""
===============================================================================
Project BRAHMA
Runtime Context

Central execution context shared across the BRAHMA Runtime.
===============================================================================
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from pathlib import Path
from uuid import uuid4


@dataclass(slots=True)
class RuntimeMetadata:
    runtime_name: str = "BRAHMA Runtime"
    runtime_version: str = "1.0.0"
    started_at: datetime = field(default_factory=datetime.utcnow)
    # Unique Runtime instance identifier; an identifier is not authentication.
    session_id: str = field(default_factory=lambda: str(uuid4()))


@dataclass(slots=True)
class RuntimeContext:
    """Global execution context; components communicate through this object."""

    metadata: RuntimeMetadata = field(default_factory=RuntimeMetadata)
    configuration: Any = None

    service_registry: Any = None
    tool_registry: Any = None
    provider_registry: Any = None
    agent_registry: Any = None
    workflow_registry: Any = None
    plugin_registry: Any = None

    event_bus: Any = None
    lifecycle_manager: Any = None
    runtime_kernel: Any = None
    # Protected Orchestrator bound after Kernel security initialization.
    orchestrator: Any = None
    scheduler: Any = None
    cache: Any = None

    memory_manager: Any = None
    logger: Any = None
    metrics: Any = None
    tracer: Any = None

    # Single Kernel security enforcement point.
    security_manager: Any = None
    # Principal returned by the trusted authentication boundary; never inferred from Runtime input.
    authenticated_principal: Any = None
    # Signed Runtime session lease registry; injected by trusted bootstrap.
    session_registry: Any = None
    # Deployment-pinned trust-root transition chain and registries verified before startup.
    trust_root_chain: Any = None
    audit_key_registry: Any = None
    tsa_key_registry: Any = None
    require_trust_root_chain: bool = False
    # Durable task journal; shares the Session Registry database when bound.
    task_state_store: Any = None
    # Runtime-bound Agent capability service; never expose its signing secret to Agents.
    agent_capability_service: Any = None
    # Durable delegation lineage registry injected by trusted Runtime bootstrap.
    agent_delegation_registry: Any = None
    # Sealed Runtime-owned operation gateway; never exposed as an Agent handler registry.
    runtime_execution_gateway: Any = None
    emergency_stop_controller: Any = None
    agent_budget_ledger: Any = None
    # Trusted root grant reserved for this Runtime orchestration session.
    agent_budget_grant_id: str | None = None
    storage_manager: Any = None

    state: dict[str, Any] = field(default_factory=dict)
    shared_objects: dict[str, Any] = field(default_factory=dict)

    def set_state(self, key: str, value: Any) -> None:
        self.state[key] = value

    def get_state(self, key: str, default: Any = None) -> Any:
        return self.state.get(key, default)

    def register(self, name: str, obj: Any) -> None:
        self.shared_objects[name] = obj

    def resolve(self, name: str) -> Any:
        return self.shared_objects.get(name)

    def bind_scientific_revalidation_queue(
        self, *, database: str | Path, principal: Any,
    ) -> Any:
        """Bind the durable revalidation queue to the trusted Runtime Principal."""
        from ENGINEERING.CORE.IMPLEMENTATION.security_manager import (
            Principal,
        )
        from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_revalidation_queue import (
            SQLiteScientificRevalidationQueue,
        )

        if not isinstance(principal, Principal) or not principal.authenticated:
            raise PermissionError("Revalidation queue requires an authenticated Principal.")
        if self.authenticated_principal is not principal:
            raise PermissionError("Queue principal must be the exact authenticated Runtime Principal.")
        if self.security_manager is None or self.security_manager.health() != "healthy":
            raise RuntimeError("Kernel SecurityManager must be healthy before queue binding.")

        def authorize(**request: Any) -> Any:
            if request.get("principal_id") != principal.principal_id:
                raise PermissionError("Requested principal does not match Runtime principal.")
            from ENGINEERING.CORE.IMPLEMENTATION.security_manager import AuthorizationRequest
            return self.security_manager.authorize(AuthorizationRequest(
                principal=principal,
                action=request["action"],
                resource=request["resource"],
                approval_reference=request.get("approval_reference"),
            ))

        queue = SQLiteScientificRevalidationQueue(
            database, authorizer=authorize, principal_id=principal.principal_id,
        )
        self.register("scientific_revalidation_queue", queue)
        return queue

    def bind_scientific_revalidation_executor(
        self, *, queue: Any, runner: Any,
    ) -> Any:
        """Bind an executor to this Runtime's already SAEL-bound queue.

        The runner must be a trusted Runtime integration, never an Agent-supplied
        callback. Execution still requires a fresh approval reference per claim.
        """
        from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_revalidation_executor import (
            ScientificRevalidationExecutor,
        )
        if queue is not self.resolve("scientific_revalidation_queue"):
            raise PermissionError("Executor requires this Runtime's bound revalidation queue.")
        if not callable(runner):
            raise TypeError("runner must be a trusted Runtime callable.")
        executor = ScientificRevalidationExecutor(queue=queue, runner=runner)
        self.register("scientific_revalidation_executor", executor)
        return executor

    def bind_scientific_revalidation_service(
        self, *, model_loader: Any, knowledge_graph: Any = None,
        evidence_max_age: Any = None, source_contents_loader: Any = None,
    ) -> Any:
        """Bind the trusted validator to the Runtime's SAEL-protected history."""
        from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_revalidation_service import (
            ScientificRevalidationService,
        )
        history = self.resolve("scientific_validation_history_gateway")
        if history is None:
            raise RuntimeError("SAEL-protected scientific validation history must be bound first.")
        service = ScientificRevalidationService(
            model_loader=model_loader, validation_history=history,
            knowledge_graph=knowledge_graph, evidence_max_age=evidence_max_age,
            source_contents_loader=source_contents_loader,
        )
        self.register("scientific_revalidation_service", service)
        return service

    def bind_memory_access(
        self,
        *,
        memory: Any,
        principal: Any,
        audit_database: str | Path = "memory_read_audit.db",
        mutation_audit_database: str | Path = "memory_mutation_audit.db",
        write_audit_database: str | Path = "memory_write_audit.db",
        provenance_keyring: Any = None,
        provenance_secret_provider: Any = None,
        authenticated_revocation_controller: Any = None,
    ) -> Any:
        """Bind the Memory facade using a trusted principal and Kernel SAEL.

        The caller must supply the authenticated principal obtained from the
        Runtime's trusted authentication/bootstrap boundary. No principal is
        inferred from agent-controlled input. An unconfigured SecurityManager
        remains deny-by-default because it has no matching policy rules.
        """
        from ENGINEERING.CORE.IMPLEMENTATION.security_manager import (
            AuthorizationRequest,
            Principal,
        )
        from ENGINEERING.MEMORY.memory_access_facade import MemoryAccessFacade
        from ENGINEERING.AGENTS.ORCHESTRATION.authorized_memory_gateway import (
            SQLiteMemoryReadAuditStore,
            SQLiteMemoryMutationAuditStore,
        )
        from ENGINEERING.AGENTS.ORCHESTRATION.verified_memory_gateway import (
            SQLiteMemoryWriteAuditStore,
            TrustedMemoryWriteReconciler,
            HMACProvenanceKeyring,
        )

        if not isinstance(principal, Principal):
            raise TypeError("principal must be a trusted SecurityManager Principal")
        if not principal.authenticated:
            raise PermissionError("Memory access requires an authenticated principal")
        if self.authenticated_principal is not principal:
            raise PermissionError(
                "Memory principal must be the exact authenticated Runtime Principal."
            )
        if self.security_manager is None:
            raise RuntimeError("Kernel SecurityManager is unavailable")
        if self.security_manager.health() != "healthy":
            raise RuntimeError("Kernel SecurityManager is not healthy")

        if provenance_keyring is not None and provenance_secret_provider is not None:
            raise ValueError("Supply either provenance_keyring or provenance_secret_provider, not both.")
        if authenticated_revocation_controller is not None and provenance_secret_provider is None:
            raise ValueError("Authenticated revocation bootstrap requires a provenance secret provider.")
        if provenance_secret_provider is not None:
            provenance_keyring = HMACProvenanceKeyring.from_secret_provider(
                provenance_secret_provider,
                authenticated_revocation_controller=authenticated_revocation_controller,
            )
        elif authenticated_revocation_controller is not None:
            raise ValueError("Authenticated revocation controller cannot be used without a secret provider.")
        if not isinstance(provenance_keyring, HMACProvenanceKeyring):
            raise TypeError("Runtime Memory binding requires a deployment-injected HMAC keyring or secret provider.")

        def authorize(**request: Any) -> Any:
            if request.get("principal_id") not in (None, principal.principal_id):
                raise PermissionError("Requested principal does not match Runtime principal")
            return self.security_manager.authorize(
                AuthorizationRequest(
                    principal=principal,
                    action=request["action"],
                    resource=request["resource"],
                )
            )

        audit_store = SQLiteMemoryReadAuditStore(audit_database)
        mutation_audit_store = SQLiteMemoryMutationAuditStore(mutation_audit_database)
        write_audit_store = SQLiteMemoryWriteAuditStore(write_audit_database)
        write_reconciler = TrustedMemoryWriteReconciler(
            memory=memory, audit_store=write_audit_store,
            provenance_keyring=provenance_keyring,
        )
        facade = MemoryAccessFacade(
            memory=memory,
            principal_id=principal.principal_id,
            read_authorizer=authorize,
            write_authorizer=authorize,
            audit_sink=audit_store,
            mutation_authorizer=authorize,
            mutation_audit=mutation_audit_store,
            write_audit_sink=write_audit_store,
            provenance_keyring=provenance_keyring,
        )
        self.memory_manager = facade
        self.register("memory_access_facade", facade)
        self.register("provenance_keyring", provenance_keyring)
        if authenticated_revocation_controller is not None:
            self.register("authenticated_revocation_controller", authenticated_revocation_controller)
        self.register("memory_read_audit_store", audit_store)
        self.register("memory_mutation_audit_store", mutation_audit_store)
        self.register("memory_write_audit_store", write_audit_store)
        self.register("memory_write_reconciler", write_reconciler)
        return facade

    def bind_knowledge_access(
        self, *, knowledge_graph: Any, principal: Any,
        audit_database: str | Path = "knowledge_access_audit.db",
    ) -> Any:
        """Bind Knowledge Graph access to the trusted Runtime Principal and SAEL."""
        from ENGINEERING.CORE.IMPLEMENTATION.security_manager import (
            AuthorizationRequest, Principal,
        )
        from ENGINEERING.KNOWLEDGE.authorized_knowledge_gateway import (
            AuthorizedKnowledgeGateway, SQLiteKnowledgeAccessAuditStore,
        )

        trusted_principal = self.authenticated_principal
        if not isinstance(principal, Principal) or not principal.authenticated:
            raise PermissionError("Knowledge access requires an authenticated SecurityManager Principal.")
        if trusted_principal is not principal:
            raise PermissionError("Knowledge principal must be the exact authenticated Runtime Principal.")
        if self.security_manager is None or self.security_manager.health() != "healthy":
            raise RuntimeError("Kernel SecurityManager must be healthy before Knowledge binding.")

        def authorize(**request: Any) -> Any:
            if request.get("principal_id") != principal.principal_id:
                raise PermissionError("Requested principal does not match Runtime principal.")
            return self.security_manager.authorize(AuthorizationRequest(
                principal=principal, action=request["action"], resource=request["resource"],
            ))

        audit_store = SQLiteKnowledgeAccessAuditStore(audit_database)
        facade = AuthorizedKnowledgeGateway(
            knowledge_graph=knowledge_graph, authorizer=authorize,
            audit_sink=audit_store,
        )
        self.register("knowledge_access_gateway", facade)
        self.register("knowledge_access_audit_store", audit_store)
        return facade

    def bind_scientific_validation_history_access(
        self, *, history: Any, principal: Any,
        audit_database: str | Path = "scientific_validation_history_access_audit.db",
    ) -> Any:
        """Bind validation history behind the trusted Runtime Principal and SAEL."""
        from ENGINEERING.CORE.IMPLEMENTATION.security_manager import (
            AuthorizationRequest, Principal,
        )
        from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_validation_history_gateway import (
            AuthorizedScientificValidationHistory,
            SQLiteScientificHistoryAccessAuditStore,
        )

        trusted_principal = self.authenticated_principal
        if not isinstance(principal, Principal) or not principal.authenticated:
            raise PermissionError("Scientific history access requires an authenticated Principal.")
        if trusted_principal is not principal:
            raise PermissionError("Scientific history principal must be the exact authenticated Runtime Principal.")
        if self.security_manager is None or self.security_manager.health() != "healthy":
            raise RuntimeError("Kernel SecurityManager must be healthy before scientific history binding.")

        def authorize(**request: Any) -> Any:
            if request.get("principal_id") != principal.principal_id:
                raise PermissionError("Requested principal does not match Runtime principal.")
            return self.security_manager.authorize(AuthorizationRequest(
                principal=principal, action=request["action"], resource=request["resource"],
            ))

        audit_store = SQLiteScientificHistoryAccessAuditStore(audit_database)
        facade = AuthorizedScientificValidationHistory(
            history=history, principal_id=principal.principal_id,
            authorizer=authorize, audit_sink=audit_store,
        )
        self.register("scientific_validation_history_gateway", facade)
        self.register("scientific_validation_history_access_audit_store", audit_store)
        return facade

    def clear(self) -> None:
        self.state.clear()
        self.shared_objects.clear()

    def bind_tool_access_gateway(self, *, bindings: Any) -> Any:
        """Bind trusted tool handlers after protected capability bootstrap.

        Bindings must be created by trusted Runtime composition, never by an Agent.
        """
        from .tool_access_gateway import ToolAccessGateway

        if self.agent_capability_service is None:
            raise RuntimeError("Runtime AgentCapabilityService must be bound before tools.")
        if self.security_manager is None or self.security_manager.health() != "healthy":
            raise RuntimeError("Kernel SecurityManager must be healthy before tool binding.")
        if self.session_registry is None:
            raise RuntimeError("Signed Runtime Session Registry is required for tool binding.")
        gateway = ToolAccessGateway(
            capability_service=self.agent_capability_service, bindings=bindings,
        )
        self.register("tool_access_gateway", gateway)
        return gateway

    def bind_agent_tool_access(self, *, agent: Any, task_id: str | None = None,
                               delegation_token: str | None = None) -> Any:
        """Bind tool access only to the exact Agent object in the trusted registry.

        Agent-controlled identity strings are never accepted as authority.
        The capability service must have been bootstrapped with a trusted
        Agent registry; missing registry or identity mismatch fails closed.
        """
        gateway = self.resolve("tool_access_gateway")
        if gateway is None:
            raise RuntimeError("Runtime Tool Access Gateway has not been bound.")
        capability_service = self.agent_capability_service
        if capability_service is None:
            raise RuntimeError("Runtime AgentCapabilityService has not been bound.")
        verifier = getattr(capability_service, "assert_registered_agent", None)
        if not callable(verifier):
            raise PermissionError("Trusted Agent registry verification is required.")
        agent_id = verifier(agent)
        if not isinstance(agent_id, str) or not agent_id or agent_id != agent_id.strip():
            raise PermissionError("Trusted Agent registry returned a non-canonical identity.")
        return gateway.bind_agent(
            agent_id=agent_id, agent=agent, task_id=task_id,
            delegation_token=delegation_token,
        )

    def bind_runtime_execution_gateway(
        self, *, gateway: Any, stop_controller: Any, budget_ledger: Any,
    ) -> Any:
        """Bind only a sealed gateway sharing all exact Runtime security dependencies."""
        if self.security_manager is None or self.security_manager.health() != "healthy":
            raise RuntimeError("Kernel SecurityManager must be healthy before execution gateway binding.")
        if not callable(getattr(gateway, "is_sealed", None)) or not gateway.is_sealed():
            raise PermissionError("Runtime execution gateway must be sealed before binding.")
        verifier = getattr(gateway, "is_bound_to_runtime_dependencies", None)
        if not callable(verifier):
            raise TypeError("Runtime execution gateway must expose full dependency identity verification.")
        if not verifier(
            security_manager=self.security_manager,
            stop_controller=stop_controller,
            budget_ledger=budget_ledger,
        ):
            raise PermissionError("Runtime execution gateway is not bound to the exact Runtime security dependencies.")
        self.emergency_stop_controller = stop_controller
        self.agent_budget_ledger = budget_ledger
        self.runtime_execution_gateway = gateway
        self.register("emergency_stop_controller", stop_controller)
        self.register("agent_budget_ledger", budget_ledger)
        self.register("runtime_execution_gateway", gateway)
        return gateway

    def bind_agent_capabilities(
        self, *, authority: Any, agent_registry: Any,
        delegation_registry: Any = None,
    ) -> Any:
        """Bind a deployment-owned capability signer to trusted Runtime identity.

        The signing authority is injected by trusted bootstrap. It is never
        registered in the Agent registry or exposed as an Agent dependency.
        """
        from .agent_capability import AgentCapabilityAuthority
        from .agent_capability_service import AgentCapabilityService
        from .security_manager import Principal

        principal = self.authenticated_principal
        if not isinstance(principal, Principal) or not principal.authenticated:
            raise PermissionError("Agent capability binding requires the trusted Runtime Principal.")
        if self.session_registry is None:
            raise PermissionError("Agent capability binding requires a signed Runtime Session Registry.")
        if self.security_manager is None or self.security_manager.health() != "healthy":
            raise RuntimeError("Kernel SecurityManager must be healthy before capability binding.")
        if not isinstance(authority, AgentCapabilityAuthority):
            raise TypeError("A deployment-owned AgentCapabilityAuthority is required.")
        if agent_registry is None or not callable(getattr(agent_registry, "assert_registered", None)):
            raise PermissionError("A trusted Runtime Agent Registry is required for capability binding.")
        if delegation_registry is not None:
            if not callable(getattr(delegation_registry, "resolve_active", None)):
                raise TypeError("Delegation registry must provide resolve_active().")
            for method in ("register_root", "register_child", "revoke_subtree",
                           "bind_orchestration", "audit_head", "audit_events",
                           "orchestration_bindings"):
                if not callable(getattr(delegation_registry, method, None)):
                    raise TypeError(f"Delegation registry must provide {method}().")
        service = AgentCapabilityService(
            authority=authority, principal=principal,
            security_manager=self.security_manager,
            session_registry=self.session_registry,
            session_id=self.metadata.session_id,
            delegation_registry=delegation_registry,
            agent_registry=agent_registry,
        )
        gateway = self.runtime_execution_gateway
        if gateway is not None:
            binder = getattr(gateway, "bind_agent_capability_service", None)
            if not callable(binder):
                raise PermissionError(
                    "Runtime execution gateway cannot bind the trusted AgentCapabilityService."
                )
            binder(
                service=service, principal=principal,
                session_registry=self.session_registry,
                session_id=self.metadata.session_id,
            )
        self.agent_capability_service = service
        self.agent_delegation_registry = delegation_registry
        self.register("agent_capability_service", service)
        if delegation_registry is not None:
            self.register("agent_delegation_registry", delegation_registry)
        return service
