"""Policy-gated bridge from verified agent outcomes to the IMemory contract.

The injected adapter exposes store(content, metadata=...). Runtime bootstrap
must adapt its concrete IMemory implementation; no database is imported here.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Protocol


class MemoryClassification(str, Enum):
    INTERNAL = "INTERNAL"
    CONFIDENTIAL = "CONFIDENTIAL"
    RESTRICTED = "RESTRICTED"


@dataclass(frozen=True, slots=True)
class VerifiedExecutionRecord:
    task_id: str
    agent_name: str
    output: Any
    verified: bool
    authorization_reference: str
    source_provenance: str
    classification: MemoryClassification = MemoryClassification.INTERNAL
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class MemoryWriteResult:
    stored: bool
    memory_reference: Any = None
    reason: str | None = None


class IMemoryWriter(Protocol):
    def store(self, content: Any, *, metadata: dict[str, Any]) -> Any:
        ...


class VerifiedMemoryGateway:
    """Only explicitly verified and authorized execution records may be stored."""

    def __init__(
        self, *, memory: IMemoryWriter, write_authorizer: Callable[..., Any]
    ) -> None:
        if memory is None or not callable(getattr(memory, "store", None)):
            raise TypeError("An IMemory-compatible store adapter is required.")
        if not callable(write_authorizer):
            raise TypeError("A trusted memory write authorizer is required.")
        self._memory = memory
        self._write_authorizer = write_authorizer

    def store_verified(self, record: VerifiedExecutionRecord) -> MemoryWriteResult:
        if not record.task_id or not record.agent_name:
            return MemoryWriteResult(False, reason="Task and agent identity are required.")
        if record.verified is not True:
            return MemoryWriteResult(False, reason="Unverified execution output cannot enter trusted memory.")
        if not record.authorization_reference.strip():
            return MemoryWriteResult(False, reason="Authorization reference is required.")
        if not record.source_provenance.strip():
            return MemoryWriteResult(False, reason="Source provenance is required.")

        decision = self._write_authorizer(
            action="memory.write",
            resource=f"memory/{record.classification.value.lower()}/{record.task_id}",
            task_id=record.task_id,
            agent_name=record.agent_name,
            classification=record.classification.value,
        )
        if getattr(decision, "allowed", decision) is not True:
            return MemoryWriteResult(False, reason="SAEL denied memory write.")

        metadata = dict(record.metadata)
        metadata.update({
            "task_id": record.task_id,
            "agent_name": record.agent_name,
            "trust_level": "VERIFIED",
            "classification": record.classification.value,
            "authorization_reference": record.authorization_reference,
            "source_provenance": record.source_provenance,
        })
        reference = self._memory.store(record.output, metadata=metadata)
        return MemoryWriteResult(True, memory_reference=reference)
