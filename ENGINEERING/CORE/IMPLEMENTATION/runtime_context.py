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


@dataclass(slots=True)
class RuntimeMetadata:
    runtime_name: str = "BRAHMA Runtime"
    runtime_version: str = "1.0.0"
    started_at: datetime = field(default_factory=datetime.utcnow)
    session_id: str = ""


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
    scheduler: Any = None
    cache: Any = None

    memory_manager: Any = None
    logger: Any = None
    metrics: Any = None
    tracer: Any = None

    # Single Kernel security enforcement point.
    security_manager: Any = None
    identity_auth: Any = None
    execution_guard: Any = None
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

    def clear(self) -> None:
        self.state.clear()
        self.shared_objects.clear()
