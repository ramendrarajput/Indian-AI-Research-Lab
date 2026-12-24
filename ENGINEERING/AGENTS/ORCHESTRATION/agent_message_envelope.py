"""Validated provenance envelope for coordinator-mediated Agent messages.

The envelope records coordinator-observed routing metadata. It is not a
cryptographic signature and must never be treated as authorization.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from .orchestration_coordinator import _snapshot_dependency_value


@dataclass(frozen=True, slots=True)
class AgentMessageEnvelope:
    schema_version: int
    message_id: str
    orchestration_id: str
    task_id: str
    sender_agent: str
    recipient_agent: str
    message_type: str
    created_at: str
    provenance_task_ids: tuple[str, ...]
    payload: Any

    @classmethod
    def create(
        cls,
        *,
        orchestration_id: str,
        task_id: str,
        sender_agent: str,
        recipient_agent: str,
        payload: Any,
        provenance_task_ids: tuple[str, ...] = (),
        message_type: str = "dependency.result",
    ) -> "AgentMessageEnvelope":
        values = {
            "orchestration_id": orchestration_id,
            "task_id": task_id,
            "sender_agent": sender_agent,
            "recipient_agent": recipient_agent,
            "message_type": message_type,
        }
        for name, value in values.items():
            if type(value) is not str or not value or value != value.strip():
                raise ValueError(f"{name} must be a non-empty canonical string")
            if len(value) > 256:
                raise ValueError(f"{name} exceeds 256 characters")
        if type(provenance_task_ids) is not tuple:
            raise TypeError("provenance_task_ids must be a tuple")
        if any(type(item) is not str or not item or item != item.strip()
               or len(item) > 256 for item in provenance_task_ids):
            raise ValueError("provenance task IDs must be canonical strings")
        if len(set(provenance_task_ids)) != len(provenance_task_ids):
            raise ValueError("provenance task IDs must be unique")
        safe_payload = _snapshot_dependency_value(payload)
        return cls(
            schema_version=1,
            message_id=str(uuid4()),
            orchestration_id=orchestration_id,
            task_id=task_id,
            sender_agent=sender_agent,
            recipient_agent=recipient_agent,
            message_type=message_type,
            created_at=datetime.now(timezone.utc).isoformat(),
            provenance_task_ids=provenance_task_ids,
            payload=safe_payload,
        )

    def to_dict(self) -> dict[str, Any]:
        """Return a fresh bounded payload copy for one recipient."""
        return {
            "schema_version": self.schema_version,
            "message_id": self.message_id,
            "orchestration_id": self.orchestration_id,
            "task_id": self.task_id,
            "sender_agent": self.sender_agent,
            "recipient_agent": self.recipient_agent,
            "message_type": self.message_type,
            "created_at": self.created_at,
            "provenance_task_ids": list(self.provenance_task_ids),
            "payload": _snapshot_dependency_value(self.payload),
        }
