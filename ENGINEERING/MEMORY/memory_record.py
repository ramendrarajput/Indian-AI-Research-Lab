"""
PROJECT BRAHMA
Universal Memory Record

Author
------
Ramendra Singh Rajput

Description
-----------
Atomic Memory Object of Project BRAHMA.

Everything remembered by BRAHMA
is stored as a MemoryRecord.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field

from datetime import datetime

from uuid import uuid4

from ENGINEERING.MEMORY.memory_type import MemoryType
from ENGINEERING.MEMORY.memory_classification import MemoryClassification

@dataclass(slots=True)
class MemoryRecord:

    uid: str = field(default_factory=lambda: str(uuid4()))

    timestamp: datetime = field(default_factory=datetime.now)

    category: MemoryType = MemoryType.GENERAL

    source: str = "runtime"

    content: str = ""

    importance: float = 0.0

    tags: list[str] = field(default_factory=list)

    payload: dict = field(default_factory=dict)

    metadata: dict = field(default_factory=dict)

    classification: MemoryClassification = MemoryClassification.INTERNAL

    dedupe_key: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.classification, MemoryClassification):
            try:
                self.classification = MemoryClassification(self.classification)
            except (TypeError, ValueError) as exc:
                raise ValueError("Invalid memory classification.") from exc
        if not isinstance(self.metadata, dict):
            raise TypeError("metadata must be a dictionary")
        if self.dedupe_key is not None and (
            not isinstance(self.dedupe_key, str) or not self.dedupe_key.strip()
        ):
            raise ValueError("dedupe_key must be a non-empty string or None")

    def __repr__(self):

        return (

            f"MemoryRecord("

            f"{self.uid}, "

            f"{self.timestamp:%H:%M:%S}, "

            f"{self.category}, "

            f"{self.source}, "

            #f"{self.memory_type}, "

            f"{self.importance}, "

            f"{self.tags}, "

            f"{self.payload}, "

            f"{self.metadata})"

        )

