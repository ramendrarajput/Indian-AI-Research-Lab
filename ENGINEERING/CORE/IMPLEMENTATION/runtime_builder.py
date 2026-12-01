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
import os
import json

from .runtime_context import RuntimeContext
from .security_manager import SecurityManager, PolicyRule
from .identity_auth import IdentityAuthService
from .security_integrations import SQLiteAuditSink, SignedApprovalProvider
from .security_boundary import ExecutionGuard


class RuntimeBuilder:
    """Builds the RuntimeContext and its core dependencies."""

    def build(self) -> RuntimeContext:
        context = RuntimeContext()
        self._initialize_metadata(context)
        self._build_configuration(context)
        self._build_registries(context)
        self._build_event_bus(context)
        self._build_memory(context)
        self._build_storage(context)
        self._build_security(context)
        self._build_observability(context)
        self._build_lifecycle(context)
        self._build_runtime_kernel(context)
        return context

    def _initialize_metadata(self, context: RuntimeContext) -> None:
        context.metadata.session_id = str(uuid.uuid4())

    def _build_configuration(self, context: RuntimeContext) -> None:
        context.configuration = {}

    def _build_registries(self, context: RuntimeContext) -> None:
        context.service_registry = None
        context.tool_registry = None
        context.provider_registry = None
        context.agent_registry = None
        context.workflow_registry = None
        context.plugin_registry = None

    def _build_event_bus(self, context: RuntimeContext) -> None:
        context.event_bus = None

    def _build_memory(self, context: RuntimeContext) -> None:
        context.memory_manager = None

    def _build_storage(self, context: RuntimeContext) -> None:
        context.storage_manager = None

    def _build_security(self, context: RuntimeContext) -> None:
        # Safe baseline: no grants are configured. Without a signing key, the
        # SecurityManager has no principal verifier and denies all authenticated
        # requests rather than trusting a caller-supplied boolean.
        signing_key = os.getenv("BRAHMA_AUTH_SIGNING_KEY")
        audit_path = os.getenv("BRAHMA_SECURITY_AUDIT_DB", "data/security_audit.sqlite3")
        audit_sink = SQLiteAuditSink(audit_path)
        approval_key = os.getenv("BRAHMA_APPROVAL_SIGNING_KEY")
        approval_provider = (
            SignedApprovalProvider(
                os.getenv("BRAHMA_APPROVAL_DB", "data/security_approvals.sqlite3"),
                approval_key,
            ) if approval_key else None
        )
        verifier = None
        if signing_key:
            context.identity_auth = IdentityAuthService(
                os.getenv("BRAHMA_AUTH_DB", "data/identity.sqlite3"),
                signing_key=signing_key,
            )
            verifier = context.identity_auth.verify_access_token
        policy_path = os.getenv("BRAHMA_AUTH_POLICY_FILE")
        rules = ()
        if policy_path:
            with open(policy_path, "r", encoding="utf-8") as policy_file:
                raw_rules = json.load(policy_file)
            if not isinstance(raw_rules, list):
                raise RuntimeError("BRAHMA_AUTH_POLICY_FILE must contain a JSON list")
            try:
                rules = tuple(PolicyRule(**item) for item in raw_rules)
            except (TypeError, ValueError) as exc:
                raise RuntimeError("Invalid BRAHMA authorization policy file") from exc
        context.security_manager = SecurityManager(
            rules=rules,
            approval_provider=approval_provider,
            audit_sink=audit_sink,
            principal_verifier=verifier,
        )
        context.execution_guard = ExecutionGuard(context.security_manager)

    def _build_observability(self, context: RuntimeContext) -> None:
        context.logger = None
        context.metrics = None
        context.tracer = None

    def _build_lifecycle(self, context: RuntimeContext) -> None:
        context.lifecycle_manager = None

    def _build_runtime_kernel(self, context: RuntimeContext) -> None:
        context.runtime_kernel = None
