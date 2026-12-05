"""Security tests for the verified execution memory gateway."""
import unittest
from unittest.mock import patch

from ENGINEERING.AGENTS.ORCHESTRATION.verified_memory_gateway import (
    MemoryClassification,
    VerifiedExecutionRecord,
    VerifiedMemoryGateway,
)


class FakeMemory:
    def __init__(self):
        self.writes = []

    def store(self, content, *, metadata):
        self.writes.append((content, dict(metadata)))
        return "memory-ref-1"


class VerifiedMemoryGatewayTests(unittest.TestCase):
    def setUp(self):
        self.memory = FakeMemory()
        self.calls = []
        self.gateway = VerifiedMemoryGateway(
            memory=self.memory,
            write_authorizer=lambda **kwargs: self.calls.append(kwargs) or True,
        )

    def make_record(self, **overrides):
        values = dict(
            task_id="task-1",
            agent_name="research-agent",
            output={"answer": 42},
            verified=True,
            authorization_reference="sael-decision-17",
            source_provenance="source://report-1",
            classification=MemoryClassification.INTERNAL,
            metadata={"trust_level": "UNTRUSTED", "task_id": "spoofed"},
        )
        values.update(overrides)
        return VerifiedExecutionRecord(**values)

    def test_verified_authorized_record_is_stored_with_protected_metadata(self):
        result = self.gateway.store_verified(self.make_record())
        self.assertTrue(result.stored)
        self.assertEqual(result.memory_reference, "memory-ref-1")
        self.assertEqual(len(self.memory.writes), 1)
        metadata = self.memory.writes[0][1]
        self.assertEqual(metadata["trust_level"], "VERIFIED")
        self.assertEqual(metadata["task_id"], "task-1")
        self.assertEqual(metadata["authorization_reference"], "sael-decision-17")
        self.assertEqual(self.calls[0]["action"], "memory.write")

    def test_unverified_record_never_reaches_authorizer_or_memory(self):
        result = self.gateway.store_verified(self.make_record(verified=False))
        self.assertFalse(result.stored)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.memory.writes, [])

    def test_denied_or_exceptional_authorization_fails_closed(self):
        denied = VerifiedMemoryGateway(
            memory=self.memory, write_authorizer=lambda **_: False
        )
        self.assertFalse(denied.store_verified(self.make_record()).stored)
        exceptional = VerifiedMemoryGateway(
            memory=self.memory,
            write_authorizer=lambda **_: (_ for _ in ()).throw(RuntimeError("policy offline")),
        )
        self.assertFalse(exceptional.store_verified(self.make_record()).stored)
        self.assertEqual(self.memory.writes, [])

    def test_invalid_provenance_and_classification_are_rejected(self):
        self.assertFalse(self.gateway.store_verified(self.make_record(source_provenance=" ")).stored)
        self.assertFalse(self.gateway.store_verified(self.make_record(classification="PUBLIC")).stored)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.memory.writes, [])

    def test_native_brahma_memory_engine_persists_memory_record(self):
        from ENGINEERING.MEMORY.memory_engine import MemoryEngine
        from ENGINEERING.MEMORY.memory_type import MemoryType

        class FakeLongTerm:
            def __init__(self):
                self.records = []
                self.storage = self
            def load_all(self):
                return []
            def load(self, records):
                self.records.extend(records)
                return self.records
            def add(self, record):
                self.records.append(record)
                return record

        with patch("ENGINEERING.MEMORY.memory_engine.LongTermMemory", FakeLongTerm):
            engine = MemoryEngine()
        result = VerifiedMemoryGateway(
            memory=engine, write_authorizer=lambda **_: True
        ).store_verified(self.make_record())
        self.assertTrue(result.stored)
        self.assertEqual(len(engine.long_term.records), 1)
        saved = engine.long_term.records[0]
        self.assertEqual(saved.category, MemoryType.EXPERIENCE)
        self.assertEqual(saved.metadata["task_id"], "task-1")
        self.assertEqual(saved.metadata["trust_level"], "VERIFIED")
        self.assertIn('"answer": 42', saved.content)

    def test_memory_adapter_failure_is_reported_without_false_success(self):
        class BrokenMemory:
            def store(self, content, *, metadata):
                raise OSError("disk unavailable")
        gateway = VerifiedMemoryGateway(memory=BrokenMemory(), write_authorizer=lambda **_: True)
        result = gateway.store_verified(self.make_record())
        self.assertFalse(result.stored)
        self.assertIn("failed", result.reason)


if __name__ == "__main__":
    unittest.main()
