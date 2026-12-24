"""Validated provenance envelope for coordinator-mediated Agent messages.

The envelope records coordinator-observed routing metadata. It is not a
cryptographic signature and must never be treated as authorization.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from .dependency_payload import snapshot_dependency_value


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
        safe_payload = snapshot_dependency_value(payload)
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

    @classmethod
    def from_dict(cls, message: dict[str, Any]) -> "AgentMessageEnvelope":
        """Parse an untrusted serialized envelope using a strict versioned schema."""
        if type(message) is not dict:
            raise TypeError("agent message must be a dictionary")
        expected = {
            "schema_version", "message_id", "orchestration_id", "task_id",
            "sender_agent", "recipient_agent", "message_type", "created_at",
            "provenance_task_ids", "payload",
        }
        if set(message) != expected:
            raise ValueError("agent message fields do not match schema version 1")
        version = message["schema_version"]
        if type(version) is not int or version != 1:
            raise ValueError("unsupported agent message schema version")
        try:
            parsed_id = uuid4() if False else None
            from uuid import UUID
            UUID(message["message_id"])
        except (TypeError, ValueError, AttributeError):
            raise ValueError("message_id must be a valid UUID") from None
        timestamp = message["created_at"]
        if type(timestamp) is not str:
            raise ValueError("created_at must be an ISO-8601 timestamp")
        try:
            parsed_timestamp = datetime.fromisoformat(timestamp)
        except ValueError:
            raise ValueError("created_at must be an ISO-8601 timestamp") from None
        if parsed_timestamp.tzinfo is None or parsed_timestamp.utcoffset() is None:
            raise ValueError("created_at must include a timezone offset")
        string_fields = (
            "orchestration_id", "task_id", "sender_agent",
            "recipient_agent", "message_type",
        )
        for name in string_fields:
            value = message[name]
            if type(value) is not str or not value or value != value.strip() or len(value) > 256:
                raise ValueError(f"{name} must be a non-empty canonical string")
        provenance = message["provenance_task_ids"]
        if type(provenance) is not list:
            raise TypeError("provenance_task_ids must be a list")
        if any(type(item) is not str or not item or item != item.strip() or len(item) > 256
               for item in provenance):
            raise ValueError("provenance task IDs must be canonical strings")
        if len(set(provenance)) != len(provenance):
            raise ValueError("provenance task IDs must be unique")
        safe_payload = snapshot_dependency_value(message["payload"])
        return cls(
            schema_version=1,
            message_id=message["message_id"],
            orchestration_id=message["orchestration_id"],
            task_id=message["task_id"],
            sender_agent=message["sender_agent"],
            recipient_agent=message["recipient_agent"],
            message_type=message["message_type"],
            created_at=timestamp,
            provenance_task_ids=tuple(provenance),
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
            "payload": snapshot_dependency_value(self.payload),
        }
