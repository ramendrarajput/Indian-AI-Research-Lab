"""
===============================================================================
Project BRAHMA
Startup Sequence

Initializes already-constructed Runtime components in deterministic order.
===============================================================================
"""
from __future__ import annotations

import logging

from .runtime_context import RuntimeContext
from ENGINEERING.CORE.EVENTBUS.publisher import EventPublisher
from ENGINEERING.CORE.EVENTBUS.event_type import EventType

logger = logging.getLogger(__name__)


class StartupSequence(EventPublisher):
    """Executes the BRAHMA Runtime startup pipeline."""

    def __init__(self, context: RuntimeContext):
        super().__init__(source='runtime.startup')
        self.context = context
        if context.event_bus is not None:
            self.attach_bus(context.event_bus)

    def execute(self) -> None:
        logger.info("=" * 70)
        logger.info("BRAHMA Runtime Startup Sequence")
        logger.info("=" * 70)
        self._publish_if_available(EventType.RUNTIME_BOOT, {'session_id': self.context.metadata.session_id})
        self._validate_environment()
        self._load_configuration()
        self._initialize_registries()
        self._initialize_storage()
        self._initialize_security()
        self._initialize_observability()
        self._initialize_event_bus()
        self._initialize_memory()
        self._initialize_lifecycle()
        self._initialize_runtime_kernel()
        self._publish_if_available(EventType.RUNTIME_READY, {'session_id': self.context.metadata.session_id})
        logger.info('Startup sequence completed successfully.')

    def _publish_if_available(self, event_type: EventType, payload: dict) -> None:
        if self._event_bus is not None:
            self.publish(event_type, payload)

    def _validate_environment(self) -> None:
        logger.info("Step 1 : Validating environment...")
        if self.context.require_trust_root_chain or self.context.trust_root_chain is not None:
            from .runtime_builder import RuntimeBuilder
            RuntimeBuilder._verify_trust_root_dependencies(
                trust_root_chain=self.context.trust_root_chain,
                audit_key_registry=self.context.audit_key_registry,
                tsa_key_registry=self.context.tsa_key_registry,
                required=self.context.require_trust_root_chain,
            )

    def _load_configuration(self) -> None:
        logger.info("Step 2 : Loading configuration...")

    def _initialize_registries(self) -> None:
        logger.info("Step 3 : Initializing registries...")

    def _initialize_storage(self) -> None:
        logger.info("Step 4 : Initializing storage...")

    def _initialize_security(self) -> None:
        logger.info("Step 5 : Initializing Security & Authority Enforcement Layer...")
        manager = self.context.security_manager
        if manager is None:
            raise RuntimeError("Security Manager is missing; Runtime startup is blocked.")
        manager.initialize()
        if manager.health() not in {"healthy", "emergency_stopped"}:
            raise RuntimeError("Security Manager failed health validation.")

    def _initialize_observability(self) -> None:
        logger.info("Step 6 : Initializing observability...")

    def _initialize_event_bus(self) -> None:
        logger.info("Step 7 : Initializing event bus...")
        if self.context.event_bus is None or self.context.event_bus.is_stopped:
            raise RuntimeError("Event Bus is unavailable; Runtime startup is blocked.")

    def _initialize_memory(self) -> None:
        logger.info("Step 8 : Initializing memory...")

    def _initialize_lifecycle(self) -> None:
        logger.info("Step 9 : Initializing lifecycle...")
        if self.context.lifecycle_manager is not None:
            self.context.lifecycle_manager.initialize()

    def _initialize_runtime_kernel(self) -> None:
        logger.info("Step 10 : Initializing runtime kernel...")
        if self.context.runtime_kernel is not None:
            self.context.runtime_kernel.initialize()
