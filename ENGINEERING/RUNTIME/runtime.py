"""
===============================================================================
Project BRAHMA
Runtime

File:
    runtime.py

Purpose:
    Public Runtime interface for Project BRAHMA.

Description:
    Runtime represents the complete execution environment of
    Project BRAHMA.

    It coordinates

        • Runtime Kernel
        • Runtime Context
        • Orchestrator
        • Agents

    Runtime is the primary entry point for every application.

Author:
    Project BRAHMA
===============================================================================
"""

from __future__ import annotations

from typing import Any
from venv import logger

from ENGINEERING.CORE.RUNTIME.logger import runtime
from ENGINEERING.MEMORY.memory_engine import runtime_memory
from ENGINEERING.CORE.RUNTIME.context import runtime_context
from ENGINEERING.MEMORY.memory_type import MemoryType
from .runtime_kernel import RuntimeKernel
from ..AGENTS.ORCHESTRATION.orchestrator import Orchestrator
from ENGINEERING.CORE.RUNTIME.runtime_metadata import runtime_metadata
from ENGINEERING.CORE.IMPLEMENTATION.boot_manager import BootManager


# =============================================================================
# Runtime
# =============================================================================

class Runtime:
    """
    Public execution environment.

    This class owns the complete lifecycle of Project BRAHMA.
    """

    # -------------------------------------------------------------------------

    def __init__(self, *, protected_boot_manager: BootManager | None = None) -> None:
        self._protected_boot_manager = protected_boot_manager
        self._protected_booted = False
        self._registered_agents: dict[str, Any] = {}

        self.kernel = RuntimeKernel()

        self.context = runtime_context

        self.context.memory = runtime_memory

    @classmethod
    def from_protected_bootstrap(cls, **bootstrap_inputs) -> "Runtime":
        """Create the public facade over a deployment-configured protected BootManager."""
        return cls(protected_boot_manager=BootManager(**bootstrap_inputs))

    # =========================================================================
    # Boot
    # =========================================================================

    def boot(self):
        """
        Boot Project BRAHMA.
        """

        if self._protected_boot_manager is not None:
            self._protected_boot_manager.boot()
            context = self._protected_boot_manager.runtime
            if context is None:
                raise RuntimeError("Protected BootManager completed without a RuntimeContext.")
            self.context = context
            self._protected_booted = True
            return context

        context = self.kernel.boot()

        self.context = context

        self.kernel.context = context

        return context

    # =========================================================================
    # Start Runtime
    # =========================================================================

    def start(self):
        """
        Start runtime execution.
        """

        if self._protected_boot_manager is not None:
            if not self._protected_booted:
                raise RuntimeError("Protected Runtime must be booted before start().")
            # BootManager starts its Kernel only after security bindings succeed.
            # Preserve the public start() call as an idempotent compatibility step.
            if not self.context.runtime_kernel.is_running:
                self.context.runtime_kernel.start()
            return

        self.kernel.start()

    # =========================================================================
    # Stop Runtime
    # =========================================================================

    def shutdown(self):
        """
        Shutdown Runtime.
        """
        if self._protected_boot_manager is not None:
            self._protected_boot_manager.shutdown()
            self._protected_booted = False
            runtime_metadata.record_shutdown()
            runtime("Project BRAHMA Protected Runtime Shutdown Complete.")
            return

        self.kernel.stop()

        runtime_metadata.record_shutdown()

        self.context.memory.remember(

        content="Project BRAHMA Runtime Shutdown.",

        category=MemoryType.SYSTEM,

        source="runtime",

        importance=1.0,

    )
        runtime("Project BRAHMA Runtime Shutdown Complete.")

    # =========================================================================
    # Agent Registration
    # =========================================================================

    def register_agent(self, agent):
        """
        Register an Agent with the Runtime.
        """

        if self._protected_boot_manager is not None:
            identity = getattr(agent, "identity", None)
            agent_uid = getattr(identity, "uid", None)
            if not isinstance(agent_uid, str) or not agent_uid.strip():
                raise ValueError("Protected Runtime requires AgentIdentity.uid.")
            if agent_uid in self._registered_agents:
                raise ValueError("Agent UID is already registered.")
            self._registered_agents[agent_uid] = agent
            return

        self.kernel.register_agent(agent)

    # -------------------------------------------------------------------------

    def unregister_agent(self, agent_uid: str):

        if self._protected_boot_manager is not None:
            self._registered_agents.pop(agent_uid, None)
            return

        self.kernel.unregister_agent(agent_uid)

    # =========================================================================
    # Execution
    # =========================================================================

    def execute(
        self,
        *,
        agent,
        observation: Any,
        objective: Any,
    ):
        """
        Execute one complete cognitive cycle.
        """

        if self._protected_boot_manager is not None:
            if not self._protected_booted:
                raise RuntimeError("Protected Runtime must be booted before execution.")
            identity = getattr(agent, "identity", None)
            agent_uid = getattr(identity, "uid", None)
            if self._registered_agents.get(agent_uid) is not agent:
                raise PermissionError("Protected Runtime can execute only the exact registered Agent instance.")
            return self._protected_boot_manager.execute_agent(
                agent=agent, observation=observation, objective=objective,
            )

        if not self.kernel.is_running:

            raise RuntimeError(
                "Runtime must be started before execution."
            )

        self.orchestrator.initialize(

            observation=observation,

            objective=objective,
        )

        self.orchestrator.context.memory = self.context.memory

        return self.orchestrator.execute_pipeline(agent)

    # =========================================================================
    # Information
    # =========================================================================

    @property
    def statistics(self):
        if self._protected_boot_manager is not None and self.context is not None:
            return {
                "state": getattr(getattr(self.context, "runtime_kernel", None), "state", None).name
                if getattr(getattr(self.context, "runtime_kernel", None), "state", None) is not None
                else "unknown",
                "runtime": self.context.statistics(),
            }
        return self.kernel.statistics()

    # -------------------------------------------------------------------------

    @property
    def is_ready(self):
        if self._protected_boot_manager is not None:
            kernel = getattr(self.context, "runtime_kernel", None)
            state = getattr(kernel, "state", None)
            return getattr(state, "name", None) in {"INITIALIZED", "RUNNING"}
        return self.kernel.is_ready

    # -------------------------------------------------------------------------

    @property
    def is_running(self):
        if self._protected_boot_manager is not None:
            kernel = getattr(self.context, "runtime_kernel", None)
            return bool(getattr(kernel, "is_running", False))
        return self.kernel.is_running

    # =========================================================================

    def __repr__(self):

        return (
            "Runtime("
            f"ready={self.is_ready}, "
            f"running={self.is_running})"
        )


# Global Runtime

runtime_instance = Runtime()

