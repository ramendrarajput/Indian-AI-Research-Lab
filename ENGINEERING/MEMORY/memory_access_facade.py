"""Runtime-facing policy boundary for public BRAHMA Memory operations.

Untrusted agents should receive this facade, never MemoryEngine,
LongTermMemory, or SQLiteMemoryStorage instances.
"""
from __future__ import annotations

from typing import Any, Callable

from ENGINEERING.AGENTS.ORCHESTRATION.authorized_memory_gateway import (
    AuthorizedMemoryGateway,
    MemoryReadAuditRecord,
)
from ENGINEERING.AGENTS.ORCHESTRATION.verified_memory_gateway import (
    VerifiedExecutionRecord,
    VerifiedMemoryGateway,
)
from ENGINEERING.MEMORY.memory_engine import MemoryEngine


class MemoryAccessFacade:
    """Narrow capability facade exposing only policy-gated Memory operations."""

    __slots__ = ("__memory", "__reader", "__writer", "__principal_id")

    def __init__(
        self,
        *,
        memory: MemoryEngine,
        principal_id: str,
        read_authorizer: Callable[..., Any],
        write_authorizer: Callable[..., Any],
        audit_sink: Callable[[MemoryReadAuditRecord], None],
    ) -> None:
        if memory is None:
            raise TypeError("A Runtime-owned MemoryEngine is required.")
        if not isinstance(principal_id, str) or not principal_id.strip():
            raise ValueError("A trusted Runtime principal ID is required.")
        if not callable(audit_sink):
            raise TypeError("A durable Memory read audit sink is required.")
        self.__memory = memory
        self.__principal_id = principal_id
        self.__reader = AuthorizedMemoryGateway(
            memory=memory,
            read_authorizer=read_authorizer,
            audit_sink=audit_sink,
        )
        self.__writer = VerifiedMemoryGateway(
            memory=memory,
            write_authorizer=write_authorizer,
        )

    def retrieve(self, query: str):
        """Return only per-record SAEL-authorized and audited Memory results."""
        return self.__reader.retrieve(query, principal_id=self.__principal_id)

    def store_verified(self, record: VerifiedExecutionRecord):
        """Persist only verified, provenance-bearing, SAEL-authorized outcomes."""
        return self.__writer.store_verified(record)

    def summary(self) -> dict[str, int | str]:
        """Expose aggregate counts only; never return raw Memory records."""
        return self.__memory.summary()
