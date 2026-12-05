"""RuntimeContext to SAEL-backed Memory facade integration tests."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from ENGINEERING.CORE.IMPLEMENTATION.runtime_context import RuntimeContext
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import (
    PolicyRule,
    Principal,
    SecurityManager,
)
from ENGINEERING.MEMORY.memory_classification import MemoryClassification


class FakeLongTerm:
    def __init__(self, records):
        self.records = records

    def recall(self, query):
        return list(self.records)


class FakeMemoryEngine:
    def __init__(self):
        self.long_term = FakeLongTerm([
            SimpleNamespace(
                uid="mem-runtime-1",
                classification=MemoryClassification.INTERNAL,
                metadata={},
                content="runtime protected memory",
            )
        ])
        self.saved = []

    def remember_verified(self, content, **kwargs):
        self.saved.append((content, kwargs))
        return "mem-written"

    def summary(self):
        return {"working": 0, "session": 0, "long_term": 1}


class RuntimeMemoryAccessTests(unittest.TestCase):
    def build_context(self, *, rules=()):
        context = RuntimeContext()
        context.security_manager = SecurityManager(rules=rules)
        context.security_manager.initialize()
        return context

    def test_runtime_binds_facade_to_authenticated_principal_and_sael(self):
        principal = Principal(
            "agent:runtime-test",
            frozenset({"memory.read", "memory.write"}),
            authenticated=True,
        )
        rules = [
            PolicyRule("agent:runtime-test", "memory.read", "memory/internal/mem-runtime-1"),
            PolicyRule("agent:runtime-test", "memory.write", "memory/confidential/task-9"),
        ]
        context = self.build_context(rules=rules)
        with tempfile.TemporaryDirectory() as directory:
            facade = context.bind_memory_access(
                memory=FakeMemoryEngine(),
                principal=principal,
                audit_database=Path(directory) / "audit.db",
            )
            result = facade.retrieve("runtime")
            self.assertEqual([record.uid for record in result.records], ["mem-runtime-1"])
            self.assertIs(context.memory_manager, facade)
            self.assertIs(context.resolve("memory_access_facade"), facade)
            self.assertIsNotNone(context.resolve("memory_read_audit_store"))

    def test_unconfigured_sael_denies_memory_read(self):
        principal = Principal(
            "agent:no-policy",
            frozenset({"memory.read"}),
            authenticated=True,
        )
        context = self.build_context()
        with tempfile.TemporaryDirectory() as directory:
            facade = context.bind_memory_access(
                memory=FakeMemoryEngine(),
                principal=principal,
                audit_database=Path(directory) / "audit.db",
            )
            result = facade.retrieve("runtime")
            self.assertEqual(result.records, ())
            self.assertEqual(result.denied_count, 1)

    def test_unauthenticated_principal_cannot_bind_memory_facade(self):
        context = self.build_context()
        principal = Principal("agent:anonymous", frozenset(), authenticated=False)
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(PermissionError):
                context.bind_memory_access(
                    memory=FakeMemoryEngine(),
                    principal=principal,
                    audit_database=Path(directory) / "audit.db",
                )

    def test_principal_must_be_security_manager_contract(self):
        context = self.build_context()
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(TypeError):
                context.bind_memory_access(
                    memory=FakeMemoryEngine(),
                    principal=SimpleNamespace(principal_id="spoofed", authenticated=True),
                    audit_database=Path(directory) / "audit.db",
                )


if __name__ == "__main__":
    unittest.main()
