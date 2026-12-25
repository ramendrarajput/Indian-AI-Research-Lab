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
from ENGINEERING.AGENTS.ORCHESTRATION.verified_memory_gateway import VerifiedExecutionRecord, HMACProvenanceKeyring
from ENGINEERING.MEMORY.memory_record import MemoryRecord


class FakeLongTerm:
    def __init__(self, records):
        self.records = records

    def recall(self, query):
        return list(self.records)


class FakeMemoryEngine:
    def __init__(self):
        self.long_term = FakeLongTerm([
            MemoryRecord(
                uid="mem-runtime-1",
                classification=MemoryClassification.INTERNAL,
                metadata={},
                content="runtime protected memory",
            )
        ])
        self.saved = []

    def get_long_term_by_uid(self, uid):
        return next((item for item in self.long_term.records if item.uid == uid), None)

    def get_long_term_by_dedupe_key(self, dedupe_key):
        return next(
            (item for item in self.long_term.records if item.dedupe_key == dedupe_key),
            None,
        )

    def update_memory(self, record):
        for index, item in enumerate(self.long_term.records):
            if item.uid == record.uid:
                self.long_term.records[index] = record
                return record
        return None

    def delete_memory(self, uid):
        before = len(self.long_term.records)
        self.long_term.records = [item for item in self.long_term.records if item.uid != uid]
        return len(self.long_term.records) < before

    def remember_verified(self, content, **kwargs):
        self.saved.append((content, kwargs))
        return "mem-written"

    def summary(self):
        return {"working": 0, "session": 0, "long_term": 1}


class RuntimeMemoryAccessTests(unittest.TestCase):
    def build_context(self, *, rules=()):
        context = RuntimeContext()
        self.provenance_test_keyring = HMACProvenanceKeyring(keys={"runtime-test-v1": b"R" * 32}, active_key_id="runtime-test-v1")
        context.security_manager = SecurityManager(rules=rules)
        context.security_manager.initialize()
        return context

    def test_runtime_binds_facade_to_authenticated_principal_and_sael(self):
        principal = Principal(
            "agent:runtime-test",
            frozenset({"memory.read", "memory.write", "memory.update", "memory.delete"}),
            authenticated=True,
        )
        rules = [
            PolicyRule("agent:runtime-test", "memory.read", "memory/internal/mem-runtime-1"),
            PolicyRule("agent:runtime-test", "memory.write", "memory/confidential/task-9"),
            PolicyRule("agent:runtime-test", "memory.update", "memory/internal/mem-runtime-1"),
            PolicyRule("agent:runtime-test", "memory.delete", "memory/internal/mem-runtime-1"),
        ]
        context = self.build_context(rules=rules)
        with tempfile.TemporaryDirectory() as directory:
            memory = FakeMemoryEngine()
            facade = context.authenticated_principal = principal
            context.bind_memory_access(
                memory=memory,
                principal=principal,
                provenance_keyring=self.provenance_test_keyring,
                audit_database=Path(directory) / "audit.db",
                mutation_audit_database=Path(directory) / "mutation-audit.db",
                write_audit_database=Path(directory) / "write-audit.db",
            )
            result = facade.retrieve("runtime")
            self.assertEqual([record.uid for record in result.records], ["mem-runtime-1"])
            self.assertIs(context.memory_manager, facade)
            self.assertIs(context.resolve("memory_access_facade"), facade)
            self.assertIsNotNone(context.resolve("memory_read_audit_store"))
            self.assertIsNotNone(context.resolve("memory_write_audit_store"))
            self.assertIsNotNone(context.resolve("memory_write_reconciler"))

    def test_runtime_sael_authorizes_update_and_delete_with_durable_audit(self):
        principal = Principal(
            "agent:runtime-mutations",
            frozenset({"memory.update", "memory.delete"}),
            authenticated=True,
        )
        rules = [
            PolicyRule("agent:runtime-mutations", "memory.update", "memory/internal/mem-runtime-1"),
            PolicyRule("agent:runtime-mutations", "memory.delete", "memory/internal/mem-runtime-1"),
        ]
        context = self.build_context(rules=rules)
        with tempfile.TemporaryDirectory() as directory:
            memory = FakeMemoryEngine()
            facade = context.authenticated_principal = principal
            context.bind_memory_access(
                memory=memory,
                principal=principal,
                provenance_keyring=self.provenance_test_keyring,
                audit_database=Path(directory) / "read.db",
                mutation_audit_database=Path(directory) / "mutations.db",
                write_audit_database=Path(directory) / "writes.db",
            )
            existing = memory.get_long_term_by_uid("mem-runtime-1")
            record = MemoryRecord(
                uid=existing.uid,
                classification=existing.classification,
                metadata=dict(existing.metadata),
                content="updated by runtime",
            )
            self.assertEqual(facade.update(record).content, "updated by runtime")
            self.assertTrue(facade.delete("mem-runtime-1"))
            audit_store = context.resolve("memory_mutation_audit_store")
            events = audit_store.list_records(
                principal_id=principal.principal_id, outcome="success"
            )
            self.assertEqual([event.action for event in events], ["memory.delete", "memory.update"])
            self.assertEqual([event.outcome for event in events], ["success", "success"])


    def test_runtime_verified_write_has_durable_pending_and_stored_audit(self):
        principal = Principal(
            "agent:runtime-write-audit",
            frozenset({"memory.write"}),
            authenticated=True,
        )
        rules = [
            PolicyRule("agent:runtime-write-audit", "memory.write", "memory/internal/task-audit"),
        ]
        context = self.build_context(rules=rules)
        with tempfile.TemporaryDirectory() as directory:
            memory = FakeMemoryEngine()
            facade = context.authenticated_principal = principal
            context.bind_memory_access(
                memory=memory,
                principal=principal,
                provenance_keyring=self.provenance_test_keyring,
                audit_database=Path(directory) / "read.db",
                mutation_audit_database=Path(directory) / "mutations.db",
                write_audit_database=Path(directory) / "writes.db",
            )
            record = VerifiedExecutionRecord(
                task_id="task-audit",
                agent_name="research-agent",
                output="verified result",
                verified=True,
                authorization_reference="sael-write-9",
                source_provenance="source:test",
                classification=MemoryClassification.INTERNAL,
            )
            result = facade.store_verified(record)
            self.assertTrue(result.stored)
            audit = context.resolve("memory_write_audit_store")
            events = audit.list_records(task_id="task-audit")
            self.assertEqual([event.outcome for event in events], ["stored", "pending"])
            self.assertEqual(events[0].principal_id, principal.principal_id)

    def test_unconfigured_sael_denies_memory_read(self):
        principal = Principal(
            "agent:no-policy",
            frozenset({"memory.read"}),
            authenticated=True,
        )
        context = self.build_context()
        with tempfile.TemporaryDirectory() as directory:
            facade = context.authenticated_principal = principal
            context.bind_memory_access(
                memory=FakeMemoryEngine(),
                principal=principal,
                provenance_keyring=self.provenance_test_keyring,
                audit_database=Path(directory) / "audit.db",
                write_audit_database=Path(directory) / "writes.db",
            )
            result = facade.retrieve("runtime")
            self.assertEqual(result.records, ())
            self.assertEqual(result.denied_count, 1)

    def test_runtime_bootstrap_accepts_secret_provider_and_registers_keyring(self):
        import os
        from unittest.mock import patch
        from ENGINEERING.AGENTS.ORCHESTRATION.verified_memory_gateway import EnvironmentProvenanceSecretProvider
        context = self.build_context()
        principal = Principal("agent:secret-provider", frozenset({"memory.read", "memory.write"}), authenticated=True)
        provider = EnvironmentProvenanceSecretProvider(
            keys_env="BRAHMA_RUNTIME_TEST_KEYS", active_key_id_env="BRAHMA_RUNTIME_TEST_ACTIVE",
        )
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "BRAHMA_RUNTIME_TEST_KEYS": '{"runtime-v1":"' + ("CD" * 32) + '"}',
            "BRAHMA_RUNTIME_TEST_ACTIVE": "runtime-v1",
        }, clear=False):
            facade = context.authenticated_principal = principal
            context.bind_memory_access(
                memory=FakeMemoryEngine(), principal=principal,
                provenance_secret_provider=provider,
                audit_database=Path(directory) / "read.db",
                mutation_audit_database=Path(directory) / "mutation.db",
                write_audit_database=Path(directory) / "write.db",
            )
        self.assertIs(facade, context.resolve("memory_access_facade"))
        self.assertIsNotNone(context.resolve("memory_write_reconciler"))

    def test_runtime_bootstraps_ed25519_revocation_controller(self):
        import os
        from unittest.mock import patch
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import (
            AuthenticatedRevocationController, Ed25519SnapshotVerifier,
        )
        from ENGINEERING.AGENTS.ORCHESTRATION.verified_memory_gateway import (
            EnvironmentProvenanceSecretProvider,
        )

        private_key = Ed25519PrivateKey.generate()
        public_bytes = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        now = 1_800_000_000
        with tempfile.TemporaryDirectory() as directory:
            controller = AuthenticatedRevocationController(
                issuer="brahma-security-control-plane",
                signature_verifier=Ed25519SnapshotVerifier(public_bytes),
                checkpoint_database=Path(directory) / "revocations.db",
                clock=lambda: now,
            )
            provider = EnvironmentProvenanceSecretProvider(
                keys_env="BRAHMA_RUNTIME_ED_KEYS",
                active_key_id_env="BRAHMA_RUNTIME_ED_ACTIVE",
            )
            principal = Principal(
                "agent:runtime-ed25519", frozenset({"memory.read"}), authenticated=True,
            )
            context = self.build_context()
            with patch.dict(os.environ, {
                "BRAHMA_RUNTIME_ED_KEYS": '{"runtime-ed-v1":"' + ("EF" * 32) + '"}',
                "BRAHMA_RUNTIME_ED_ACTIVE": "runtime-ed-v1",
            }, clear=False):
                context.authenticated_principal = principal
            context.bind_memory_access(
                    memory=FakeMemoryEngine(), principal=principal,
                    provenance_secret_provider=provider,
                    authenticated_revocation_controller=controller,
                    audit_database=Path(directory) / "read.db",
                    mutation_audit_database=Path(directory) / "mutation.db",
                    write_audit_database=Path(directory) / "write.db",
                )
                keyring = context.resolve("provenance_keyring")
                self.assertIsNotNone(keyring)
                self.assertIs(context.resolve("authenticated_revocation_controller"), controller)

                from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import RevocationSnapshot
                snapshot = RevocationSnapshot(
                    issuer="brahma-security-control-plane", version=1,
                    revoked_key_ids=("runtime-ed-v1",), issued_at=now - 1, expires_at=now + 60,
                )
                keyring.apply_authenticated_revocation_snapshot(
                    snapshot, private_key.sign(snapshot.canonical_bytes()),
                )
                with self.assertRaisesRegex(RuntimeError, "revoked"):
                    keyring.sign(b"runtime-signing-attempt")

    def test_runtime_rejects_both_keyring_and_secret_provider(self):
        from ENGINEERING.AGENTS.ORCHESTRATION.verified_memory_gateway import EnvironmentProvenanceSecretProvider
        context = self.build_context()
        principal = Principal("agent:ambiguous-key-source", frozenset({"memory.read"}), authenticated=True)
        provider = EnvironmentProvenanceSecretProvider(
            keys_env="BRAHMA_RUNTIME_UNUSED_KEYS", active_key_id_env="BRAHMA_RUNTIME_UNUSED_ACTIVE",
        )
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                context.authenticated_principal = principal
            context.bind_memory_access(
                    memory=FakeMemoryEngine(), principal=principal,
                    provenance_keyring=self.provenance_test_keyring,
                    provenance_secret_provider=provider,
                    audit_database=Path(directory) / "read.db",
                )

    def test_runtime_requires_explicit_trusted_provenance_keyring(self):
        context = self.build_context()
        principal = Principal("agent:keyring-required", frozenset({"memory.read"}), authenticated=True)
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(TypeError):
                context.authenticated_principal = principal
            context.bind_memory_access(
                    memory=FakeMemoryEngine(), principal=principal,
                    audit_database=Path(directory) / "read.db",
                )

    def test_unauthenticated_principal_cannot_bind_memory_facade(self):
        context = self.build_context()
        principal = Principal("agent:anonymous", frozenset(), authenticated=False)
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(PermissionError):
                context.authenticated_principal = principal
            context.bind_memory_access(
                    memory=FakeMemoryEngine(),
                    principal=principal,
                    provenance_keyring=self.provenance_test_keyring,
                    audit_database=Path(directory) / "audit.db",
                )

    def test_principal_must_be_security_manager_contract(self):
        context = self.build_context()
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(TypeError):
                context.authenticated_principal = principal
            context.bind_memory_access(
                    memory=FakeMemoryEngine(),
                    principal=SimpleNamespace(principal_id="spoofed", authenticated=True),
                    audit_database=Path(directory) / "audit.db",
                )


if __name__ == "__main__":
    unittest.main()
