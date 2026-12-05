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

from .runtime_context import RuntimeContext
from .security_manager import SecurityManager
from ENGINEERING.CORE.EVENTBUS.event_bus import EventBus
from .runtime_kernel import RuntimeKernel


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
        context.event_bus = EventBus()

    def _build_memory(self, context: RuntimeContext) -> None:
        context.memory_manager = None

    def _build_storage(self, context: RuntimeContext) -> None:
        context.storage_manager = None

    def _build_security(self, context: RuntimeContext) -> None:
        # Safe baseline: no grants are configured, so authorization denies by default.
        context.security_manager = SecurityManager()

    def _build_observability(self, context: RuntimeContext) -> None:
        context.logger = None
        context.metrics = None
        context.tracer = None

    def _build_lifecycle(self, context: RuntimeContext) -> None:
        context.lifecycle_manager = None

    def _build_runtime_kernel(self, context: RuntimeContext) -> None:
        context.runtime_kernel = RuntimeKernel(context)
