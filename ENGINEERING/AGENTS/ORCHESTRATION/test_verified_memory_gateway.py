"""Security tests for the verified execution memory gateway."""
import unittest
from unittest.mock import patch

from ENGINEERING.AGENTS.ORCHESTRATION.verified_memory_gateway import (
    MemoryClassification,
    MemoryWriteAuditRecord,
    SQLiteMemoryWriteAuditStore,
    VerifiedExecutionRecord,
    VerifiedMemoryGateway,
    TrustedMemoryWriteReconciler,
    HMACProvenanceKeyring,
)


class FakeMemory:
    def __init__(self):
        self.writes = []

    def store(self, content, *, metadata):
        self.writes.append((content, dict(metadata)))
        return "memory-ref-1"


def _multiprocess_claim_intent(database, barrier, results):
    """Child-process target: independently open the audit DB and claim one task."""
    from datetime import datetime, timezone
    store = SQLiteMemoryWriteAuditStore(database)
    record = MemoryWriteAuditRecord(
        principal_id="agent:process-test", task_id="task-process-race",
        agent_name="research-agent", classification="INTERNAL",
        provenance_reference="source://process-race",
        authorization_reference="sael-process-race",
        outcome="pending", reason="authorized_write_intent",
        timestamp=datetime.now(timezone.utc), idempotency_key="process-race-key",
    )
    barrier.wait(timeout=10)
    results.put(store.begin_intent(record))


def _multiprocess_crash_after_intent(database, ready):
    """Persist an intent, signal parent, then terminate without a terminal event."""
    import os
    from datetime import datetime, timezone
    store = SQLiteMemoryWriteAuditStore(database)
    record = MemoryWriteAuditRecord(
        principal_id="agent:crash-test", task_id="task-process-crash",
        agent_name="research-agent", classification="INTERNAL",
        provenance_reference="source://crash",
        authorization_reference="sael-crash",
        outcome="pending", reason="authorized_write_intent",
        timestamp=datetime.now(timezone.utc), idempotency_key="process-crash-key",
    )
    if not store.begin_intent(record):
        os._exit(3)
    ready.set()
    os._exit(0)


def _multiprocess_revoked_key_sign_attempt(database, ready, proceed, results):
    """Open an independent Runtime keyring and attempt signing after parent revocation."""
    from pathlib import Path
    from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import AuthenticatedRevocationController
    from ENGINEERING.AGENTS.ORCHESTRATION.verified_memory_gateway import HMACProvenanceKeyring

    controller = AuthenticatedRevocationController(
        issuer="brahma-security-control-plane",
        verification_key=b"C" * 32,
        checkpoint_database=Path(database),
        clock=lambda: 1_800_000_000,
    )
    keyring = HMACProvenanceKeyring(
        keys={"test-v1": b"T" * 32},
        active_key_id="test-v1",
        authenticated_revocation_controller=controller,
    )
    ready.set()
    if not proceed.wait(timeout=10):
        results.put("child_timeout")
        return
    try:
        keyring.sign(b"cross-runtime-revocation-check")
    except RuntimeError as exc:
        results.put("denied" if "revoked" in str(exc).lower() else "unexpected_runtime_error")
    else:
        results.put("signed")



def _provenance_digest(task_id, agent_name, classification, source_provenance, authorization_reference, principal_id="agent:test"):
    import hashlib
    import json
    payload = {
        "principal_id": principal_id,
        "task_id": task_id,
        "agent_name": agent_name,
        "classification": classification,
        "source_provenance": source_provenance.strip(),
        "authorization_reference": authorization_reference.strip(),
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class VerifiedMemoryGatewayTests(unittest.TestCase):
    def setUp(self):
        self.memory = FakeMemory()
        self.calls = []
        self.audit = []
        self.keyring = HMACProvenanceKeyring(keys={"test-v1": b"T" * 32}, active_key_id="test-v1")
        self.gateway = VerifiedMemoryGateway(
            memory=self.memory,
            write_authorizer=lambda **kwargs: self.calls.append(kwargs) or True,
            write_audit_sink=self.audit.append,
            principal_id="agent:test",
            provenance_keyring=self.keyring,
        )

    def _signed_audit_fields(self, *, task_id, agent_name, classification, source_provenance, authorization_reference, principal_id="agent:test"):
        from ENGINEERING.AGENTS.ORCHESTRATION.verified_memory_gateway import _canonical_provenance_payload
        payload = _canonical_provenance_payload(
            principal_id=principal_id, task_id=task_id, agent_name=agent_name,
            classification=classification, source_provenance=source_provenance,
            authorization_reference=authorization_reference,
        )
        key_id, signature = self.keyring.sign(payload)
        import hashlib
        return {
            "provenance_digest": hashlib.sha256(payload).hexdigest(),
            "provenance_key_id": key_id,
            "provenance_signature": signature,
        }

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
        self.assertEqual(metadata["provenance_integrity_sha256"], self.gateway._provenance_digest(self.make_record()))
        self.assertEqual(self.calls[0]["action"], "memory.write")

    def test_sqlite_pending_intent_persists_provenance_digest(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteMemoryWriteAuditStore(Path(directory) / "write-audit.db")
            gateway = VerifiedMemoryGateway(
                memory=self.memory,
                write_authorizer=lambda **_: True,
                write_audit_sink=store,
                principal_id="agent:test",
                provenance_keyring=self.keyring,
            )
            record = self.make_record()
            result = gateway.store_verified(record)
            self.assertTrue(result.stored)
            pending = [
                item for item in store.list_records(task_id=record.task_id, limit=10)
                if item.outcome == "pending"
            ]
            self.assertEqual(len(pending), 1)
            self.assertEqual(
                pending[0].provenance_digest,
                gateway._provenance_digest(record),
            )
            self.assertEqual(
                pending[0].idempotency_key,
                gateway._idempotency_key(record),
            )

    def test_sqlite_schema_migrates_legacy_audit_table_with_unsigned_fields(self):
        import sqlite3
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "legacy.db"
            with sqlite3.connect(database) as connection:
                connection.execute("""CREATE TABLE memory_write_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, principal_id TEXT NOT NULL,
                    task_id TEXT NOT NULL, agent_name TEXT NOT NULL, classification TEXT NOT NULL,
                    provenance_reference TEXT NOT NULL, authorization_reference TEXT NOT NULL,
                    outcome TEXT NOT NULL, reason TEXT NOT NULL, timestamp TEXT NOT NULL
                )""")
                connection.execute("""INSERT INTO memory_write_audit (
                    principal_id, task_id, agent_name, classification, provenance_reference,
                    authorization_reference, outcome, reason, timestamp
                ) VALUES ('agent:legacy','legacy-task','legacy-agent','INTERNAL','src','auth','pending','legacy','2026-01-01T00:00:00+00:00')""")
            store = SQLiteMemoryWriteAuditStore(database)
            legacy = store.list_records(task_id="legacy-task")[0]
            self.assertEqual(legacy.provenance_key_id, "")
            self.assertEqual(legacy.provenance_signature, "")
            class NativeMemory:
                def remember_verified(self, *args, **kwargs):
                    raise AssertionError("legacy unsigned intent must never write")
                def get_long_term_by_dedupe_key(self, key):
                    raise AssertionError("legacy unsigned intent must fail before Memory lookup")
            reconciler = TrustedMemoryWriteReconciler(
                memory=NativeMemory(), audit_store=store, provenance_keyring=self.keyring,
            )
            self.assertEqual(reconciler.reconcile_task("legacy-task"), "manual_review_required")
            self.assertTrue(store.has_unresolved_pending("legacy-task"))

    def test_environment_secret_provider_loads_hex_keys_without_persisting_them(self):
        import os
        from unittest.mock import patch
        from ENGINEERING.AGENTS.ORCHESTRATION.verified_memory_gateway import EnvironmentProvenanceSecretProvider
        provider = EnvironmentProvenanceSecretProvider(
            keys_env="BRAHMA_TEST_KEYS", active_key_id_env="BRAHMA_TEST_ACTIVE",
        )
        with patch.dict(os.environ, {
            "BRAHMA_TEST_KEYS": '{"env-v1":"' + ("AB" * 32) + '"}',
            "BRAHMA_TEST_ACTIVE": "env-v1",
        }, clear=False):
            keyring = HMACProvenanceKeyring.from_secret_provider(provider)
            key_id, signature = keyring.sign(b"provider-test")
            self.assertEqual(key_id, "env-v1")
            self.assertTrue(keyring.verify(key_id, b"provider-test", signature))

    def test_environment_secret_provider_fails_closed_when_missing_or_malformed(self):
        import os
        from unittest.mock import patch
        from ENGINEERING.AGENTS.ORCHESTRATION.verified_memory_gateway import EnvironmentProvenanceSecretProvider
        provider = EnvironmentProvenanceSecretProvider(
            keys_env="BRAHMA_TEST_MISSING_KEYS", active_key_id_env="BRAHMA_TEST_MISSING_ACTIVE",
        )
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError):
                HMACProvenanceKeyring.from_secret_provider(provider)
        with patch.dict(os.environ, {
            "BRAHMA_TEST_MISSING_KEYS": '{"bad":"not-hex"}',
            "BRAHMA_TEST_MISSING_ACTIVE": "bad",
        }, clear=True):
            with self.assertRaises(RuntimeError):
                HMACProvenanceKeyring.from_secret_provider(provider)

    def test_provider_revocation_refresh_blocks_existing_runtime_keyring(self):
        import os
        from unittest.mock import patch
        from ENGINEERING.AGENTS.ORCHESTRATION.verified_memory_gateway import EnvironmentProvenanceSecretProvider
        provider = EnvironmentProvenanceSecretProvider(
            keys_env="BRAHMA_REFRESH_TEST_KEYS", active_key_id_env="BRAHMA_REFRESH_TEST_ACTIVE",
            revoked_key_ids_env="BRAHMA_REFRESH_TEST_REVOKED",
        )
        base = {
            "BRAHMA_REFRESH_TEST_KEYS": '{"key-v1":"' + ("EF" * 32) + '"}',
            "BRAHMA_REFRESH_TEST_ACTIVE": "key-v1",
            "BRAHMA_REFRESH_TEST_REVOKED": "[]",
        }
        with patch.dict(os.environ, base, clear=False):
            keyring = HMACProvenanceKeyring.from_secret_provider(provider)
            key_id, signature = keyring.sign(b"signed before revocation")
            os.environ["BRAHMA_REFRESH_TEST_REVOKED"] = '["key-v1"]'
            self.assertFalse(keyring.verify(key_id, b"signed before revocation", signature))
            self.assertIn("key-v1", keyring.revoked_key_ids())
            with self.assertRaises(RuntimeError):
                keyring.sign(b"after revocation")

    def test_provider_refresh_failure_fails_closed(self):
        import os
        from unittest.mock import patch
        from ENGINEERING.AGENTS.ORCHESTRATION.verified_memory_gateway import EnvironmentProvenanceSecretProvider
        provider = EnvironmentProvenanceSecretProvider(
            keys_env="BRAHMA_REFRESH_FAIL_KEYS", active_key_id_env="BRAHMA_REFRESH_FAIL_ACTIVE",
        )
        with patch.dict(os.environ, {
            "BRAHMA_REFRESH_FAIL_KEYS": '{"key-v1":"' + ("EF" * 32) + '"}',
            "BRAHMA_REFRESH_FAIL_ACTIVE": "key-v1",
        }, clear=False):
            keyring = HMACProvenanceKeyring.from_secret_provider(provider)
            os.environ.pop("BRAHMA_REFRESH_FAIL_KEYS")
            with self.assertRaises(RuntimeError):
                keyring.sign(b"must fail closed")

    def test_hmac_signature_verifies_and_detects_tampering(self):
        payload = b"canonical provenance"
        key_id, signature = self.keyring.sign(payload)
        self.assertTrue(self.keyring.verify(key_id, payload, signature))
        self.assertFalse(self.keyring.verify(key_id, b"tampered provenance", signature))
        self.assertFalse(self.keyring.verify("unknown-key", payload, signature))
        self.assertFalse(self.keyring.verify(key_id, payload, signature[:-1] + "0"))

    def test_key_rotation_keeps_old_signatures_verifiable(self):
        payload = b"rotation payload"
        old_id, old_signature = self.keyring.sign(payload)
        self.keyring.rotate_key(new_key_id="test-v2", new_secret=b"N" * 32)
        new_id, new_signature = self.keyring.sign(payload)
        self.assertEqual(new_id, "test-v2")
        self.assertTrue(self.keyring.verify(old_id, payload, old_signature))
        self.assertTrue(self.keyring.verify(new_id, payload, new_signature))

    def test_revoked_key_cannot_sign_or_verify(self):
        payload = b"compromised provenance"
        key_id, signature = self.keyring.sign(payload)
        self.keyring.revoke_key(key_id)
        self.assertIn(key_id, self.keyring.revoked_key_ids())
        self.assertFalse(self.keyring.verify(key_id, payload, signature))
        with self.assertRaises(RuntimeError):
            self.keyring.sign(payload)

    def test_rotation_after_revocation_uses_new_key_but_revoked_key_stays_blocked(self):
        old_id, old_signature = self.keyring.sign(b"old signed data")
        self.keyring.revoke_key(old_id)
        self.keyring.rotate_key(new_key_id="test-v2", new_secret=b"N" * 32)
        new_id, new_signature = self.keyring.sign(b"new data")
        self.assertEqual(new_id, "test-v2")
        self.assertTrue(self.keyring.verify(new_id, b"new data", new_signature))
        self.assertFalse(self.keyring.verify(old_id, b"old signed data", old_signature))

    def test_retirement_requires_inactive_key_and_removes_verification_material(self):
        old_id, old_signature = self.keyring.sign(b"retirement payload")
        with self.assertRaises(ValueError):
            self.keyring.retire_key(old_id)
        self.keyring.rotate_key(new_key_id="test-v2", new_secret=b"N" * 32)
        self.keyring.retire_key(old_id)
        self.assertIn(old_id, self.keyring.revoked_key_ids())
        self.assertFalse(self.keyring.verify(old_id, b"retirement payload", old_signature))
        with self.assertRaises(KeyError):
            self.keyring.retire_key("unknown-key")

    def test_environment_provider_loads_revoked_key_ids(self):
        import os
        from unittest.mock import patch
        from ENGINEERING.AGENTS.ORCHESTRATION.verified_memory_gateway import EnvironmentProvenanceSecretProvider
        provider = EnvironmentProvenanceSecretProvider(
            keys_env="BRAHMA_REVOKE_TEST_KEYS", active_key_id_env="BRAHMA_REVOKE_TEST_ACTIVE",
            revoked_key_ids_env="BRAHMA_REVOKE_TEST_REVOKED",
        )
        with patch.dict(os.environ, {
            "BRAHMA_REVOKE_TEST_KEYS": '{"active":"' + ("AB" * 32) + '","bad":"' + ("CD" * 32) + '"}',
            "BRAHMA_REVOKE_TEST_ACTIVE": "active",
            "BRAHMA_REVOKE_TEST_REVOKED": '["bad"]',
        }, clear=False):
            keyring = HMACProvenanceKeyring.from_secret_provider(provider)
            self.assertIn("bad", keyring.revoked_key_ids())
            self.assertFalse(keyring.verify("bad", b"payload", "0" * 64))

    def test_key_rotation_rejects_reusing_an_existing_key_id(self):
        with self.assertRaises(ValueError):
            self.keyring.rotate_key(new_key_id="test-v1", new_secret=b"X" * 32)
        self.assertEqual(self.keyring.active_key_id(), "test-v1")

    def test_rotation_during_memory_write_keeps_one_signature_binding(self):
        class RotatingMemory:
            def __init__(self, keyring):
                self.keyring = keyring
                self.metadata = None
            def store(self, content, *, metadata):
                self.metadata = dict(metadata)
                self.keyring.rotate_key(new_key_id="test-v2", new_secret=b"N" * 32)
                return "rotating-memory-ref"

        memory = RotatingMemory(self.keyring)
        audit = []
        gateway = VerifiedMemoryGateway(
            memory=memory, write_authorizer=lambda **_: True,
            write_audit_sink=audit.append, principal_id="agent:test",
            provenance_keyring=self.keyring,
        )
        result = gateway.store_verified(self.make_record())
        self.assertTrue(result.stored)
        self.assertEqual([item.provenance_key_id for item in audit], ["test-v1", "test-v1"])
        self.assertEqual(memory.metadata["provenance_hmac_key_id"], "test-v1")
        from ENGINEERING.AGENTS.ORCHESTRATION.verified_memory_gateway import _canonical_provenance_payload
        payload = _canonical_provenance_payload(
            principal_id="agent:test", task_id="task-1", agent_name="research-agent",
            classification="INTERNAL", source_provenance="source://report-1",
            authorization_reference="sael-decision-17",
        )
        self.assertTrue(self.keyring.verify(
            memory.metadata["provenance_hmac_key_id"], payload,
            memory.metadata["provenance_hmac_signature"],
        ))
        self.assertEqual(self.keyring.active_key_id(), "test-v2")

    def test_missing_hmac_keyring_fails_closed(self):
        gateway = VerifiedMemoryGateway(
            memory=self.memory, write_authorizer=lambda **_: True,
            write_audit_sink=self.audit.append, principal_id="agent:test",
        )
        result = gateway.store_verified(self.make_record())
        self.assertFalse(result.stored)
        self.assertIn("HMAC keyring", result.reason)
        self.assertEqual(self.memory.writes, [])

    def test_unverified_record_never_reaches_authorizer_or_memory(self):
        result = self.gateway.store_verified(self.make_record(verified=False))
        self.assertFalse(result.stored)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.memory.writes, [])

    def test_denied_or_exceptional_authorization_fails_closed(self):
        denied = VerifiedMemoryGateway(
            memory=self.memory, write_authorizer=lambda **_: False,
            write_audit_sink=self.audit.append, principal_id="agent:test",
            provenance_keyring=self.keyring,
        )
        self.assertFalse(denied.store_verified(self.make_record()).stored)
        exceptional = VerifiedMemoryGateway(
            memory=self.memory,
            write_authorizer=lambda **_: (_ for _ in ()).throw(RuntimeError("policy offline")),
            write_audit_sink=self.audit.append, principal_id="agent:test",
            provenance_keyring=self.keyring,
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
            memory=engine, write_authorizer=lambda **_: True,
            write_audit_sink=self.audit.append, principal_id="agent:test",
            provenance_keyring=self.keyring,
        ).store_verified(self.make_record())
        self.assertTrue(result.stored)
        self.assertEqual(len(engine.long_term.records), 1)
        saved = engine.long_term.records[0]
        self.assertEqual(saved.category, MemoryType.EXPERIENCE)
        self.assertEqual(saved.metadata["task_id"], "task-1")
        self.assertEqual(saved.metadata["trust_level"], "VERIFIED")
        self.assertIn('"answer": 42', saved.content)


    def test_missing_audit_sink_blocks_memory_write(self):
        gateway = VerifiedMemoryGateway(
            memory=self.memory, write_authorizer=lambda **_: True,
            principal_id="agent:test",
            provenance_keyring=self.keyring,
        )
        result = gateway.store_verified(self.make_record())
        self.assertFalse(result.stored)
        self.assertEqual(self.memory.writes, [])

    def test_audit_intent_failure_blocks_memory_write(self):
        def broken(_):
            raise OSError("audit unavailable")
        gateway = VerifiedMemoryGateway(
            memory=self.memory, write_authorizer=lambda **_: True,
            write_audit_sink=broken, principal_id="agent:test",
            provenance_keyring=self.keyring,
        )
        result = gateway.store_verified(self.make_record())
        self.assertFalse(result.stored)
        self.assertEqual(self.memory.writes, [])

    def test_successful_write_has_pending_and_stored_audit(self):
        result = self.gateway.store_verified(self.make_record())
        self.assertTrue(result.stored)
        self.assertEqual([r.outcome for r in self.audit], ["pending", "stored"])

    def test_terminal_audit_failure_returns_ambiguous_result_without_retry(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            durable_store = SQLiteMemoryWriteAuditStore(Path(directory) / "audit.db")

            class FailingTerminalAudit:
                def __call__(self, record):
                    if record.outcome == "stored":
                        raise OSError("audit database unavailable")
                    durable_store(record)

                def has_unresolved_pending(self, task_id):
                    return durable_store.has_unresolved_pending(task_id)

            gateway = VerifiedMemoryGateway(
                memory=self.memory, write_authorizer=lambda **_: True,
                write_audit_sink=FailingTerminalAudit(), principal_id="agent:test",
                provenance_keyring=self.keyring,
            )
            result = gateway.store_verified(self.make_record())
            self.assertFalse(result.stored)
            self.assertIsNotNone(result.memory_reference)
            self.assertIn("reconciliation required", result.reason)
            self.assertEqual(len(self.memory.writes), 1)
            self.assertTrue(durable_store.has_unresolved_pending("task-1"))

            retry = gateway.store_verified(self.make_record())
            self.assertFalse(retry.stored)
            self.assertIn("reconciliation required", retry.reason)
            self.assertEqual(len(self.memory.writes), 1)

    def test_sqlite_write_audit_persists_across_reopen(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "write-audit.db"
            store = SQLiteMemoryWriteAuditStore(path)
            result = VerifiedMemoryGateway(
                memory=self.memory, write_authorizer=lambda **_: True,
                write_audit_sink=store, principal_id="agent:test",
                provenance_keyring=self.keyring,
            ).store_verified(self.make_record())
            self.assertTrue(result.stored)
            records = SQLiteMemoryWriteAuditStore(path).list_records(task_id="task-1")
            self.assertEqual([item.outcome for item in records], ["stored", "pending"])

    def test_sqlite_begin_intent_is_atomic_across_threads(self):
        import tempfile
        import threading
        from pathlib import Path
        from datetime import datetime, timezone

        with tempfile.TemporaryDirectory() as directory:
            store_a = SQLiteMemoryWriteAuditStore(Path(directory) / "audit.db")
            store_b = SQLiteMemoryWriteAuditStore(Path(directory) / "audit.db")
            record = MemoryWriteAuditRecord(
                principal_id="agent:test", task_id="task-race",
                agent_name="research-agent", classification="INTERNAL",
                provenance_reference="source://race",
                authorization_reference="sael-race",
                outcome="pending", reason="authorized_write_intent",
                timestamp=datetime.now(timezone.utc), idempotency_key="race-key",
            )
            barrier = threading.Barrier(2)
            outcomes = []
            errors = []

            def claim(store):
                try:
                    barrier.wait()
                    outcomes.append(store.begin_intent(record))
                except Exception as exc:
                    errors.append(exc)

            threads = [
                threading.Thread(target=claim, args=(store_a,)),
                threading.Thread(target=claim, args=(store_b,)),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=5)

            self.assertEqual(errors, [])
            self.assertEqual(sorted(outcomes), [False, True])
            self.assertEqual(
                len(SQLiteMemoryWriteAuditStore(Path(directory) / "audit.db").list_records(task_id="task-race")),
                1,
            )

    def test_sqlite_begin_intent_is_atomic_across_processes(self):
        import multiprocessing
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "audit.db")
            SQLiteMemoryWriteAuditStore(database)
            context = multiprocessing.get_context("spawn")
            barrier = context.Barrier(2)
            results = context.Queue()
            processes = [
                context.Process(target=_multiprocess_claim_intent, args=(database, barrier, results))
                for _ in range(2)
            ]
            for process in processes:
                process.start()
            for process in processes:
                process.join(timeout=15)
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=5)
            self.assertEqual([process.exitcode for process in processes], [0, 0])
            outcomes = sorted([results.get(timeout=3), results.get(timeout=3)])
            self.assertEqual(outcomes, [False, True])
            records = SQLiteMemoryWriteAuditStore(database).list_records(task_id="task-process-race")
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0].outcome, "pending")

    def test_crashed_process_leaves_pending_intent_and_retry_blocked(self):
        import multiprocessing
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "audit.db")
            store = SQLiteMemoryWriteAuditStore(database)
            context = multiprocessing.get_context("spawn")
            ready = context.Event()
            process = context.Process(target=_multiprocess_crash_after_intent, args=(database, ready))
            process.start()
            self.assertTrue(ready.wait(timeout=10))
            process.join(timeout=10)
            self.assertEqual(process.exitcode, 0)
            self.assertTrue(store.has_unresolved_pending("task-process-crash"))

            from datetime import datetime, timezone
            retry = MemoryWriteAuditRecord(
                principal_id="agent:retry", task_id="task-process-crash",
                agent_name="research-agent", classification="INTERNAL",
                provenance_reference="source://crash",
                authorization_reference="sael-crash",
                outcome="pending", reason="retry_attempt",
                timestamp=datetime.now(timezone.utc), idempotency_key="process-crash-key",
            )
            self.assertFalse(store.begin_intent(retry))
            self.assertEqual(
                len(store.list_records(task_id="task-process-crash")), 1
            )

    def test_reconciliation_serializes_with_concurrent_retry_claim(self):
        import tempfile
        import threading
        from pathlib import Path
        from datetime import datetime, timezone
        from types import SimpleNamespace

        signed_fields = self._signed_audit_fields(
            task_id="task-race-reconcile", agent_name="research-agent",
            classification="INTERNAL", source_provenance="source://race",
            authorization_reference="sael-race",
        )
        class BlockingMemory:
            def __init__(self, entered, release):
                self.entered = entered
                self.release = release
            def remember_verified(self, *args, **kwargs):
                raise AssertionError("reconciliation must not write Memory")
            def get_long_term_by_dedupe_key(self, key):
                self.entered.set()
                if not self.release.wait(timeout=5):
                    raise TimeoutError("test did not release authoritative lookup")
                return SimpleNamespace(metadata={
                    "task_id": "task-race-reconcile",
                    "agent_name": "research-agent",
                    "classification": "INTERNAL",
                    "authorization_reference": "sael-race",
                    "source_provenance": "source://race",
                    "provenance_integrity_sha256": signed_fields["provenance_digest"],
                    "provenance_hmac_key_id": signed_fields["provenance_key_id"],
                    "provenance_hmac_signature": signed_fields["provenance_signature"],
                })

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "audit.db"
            store = SQLiteMemoryWriteAuditStore(database)
            store(MemoryWriteAuditRecord(
                principal_id="agent:test", task_id="task-race-reconcile",
                agent_name="research-agent", classification="INTERNAL",
                provenance_reference="source://race",
                authorization_reference="sael-race", outcome="pending",
                reason="authorized_write_intent", timestamp=datetime.now(timezone.utc),
                idempotency_key="race-reconcile-key",
                **self._signed_audit_fields(task_id="task-race-reconcile", agent_name="research-agent", classification="INTERNAL", source_provenance="source://race", authorization_reference="sael-race"),
            ))
            entered, release = threading.Event(), threading.Event()
            reconciler = TrustedMemoryWriteReconciler(
                memory=BlockingMemory(entered, release), audit_store=store,
                provenance_keyring=self.keyring,
            )
            result = []
            worker = threading.Thread(target=lambda: result.append(reconciler.reconcile_task("task-race-reconcile")))
            worker.start()
            self.assertTrue(entered.wait(timeout=3))
            retry_result = []
            retry = MemoryWriteAuditRecord(
                principal_id="agent:retry", task_id="task-race-reconcile",
                agent_name="research-agent", classification="INTERNAL",
                provenance_reference="source://race", authorization_reference="sael-race",
                outcome="pending", reason="retry_attempt",
                timestamp=datetime.now(timezone.utc), idempotency_key="race-reconcile-key",
            )
            retry_thread = threading.Thread(target=lambda: retry_result.append(store.begin_intent(retry)))
            retry_thread.start()
            release.set()
            worker.join(timeout=5)
            retry_thread.join(timeout=5)
            self.assertFalse(worker.is_alive())
            self.assertFalse(retry_thread.is_alive())
            self.assertEqual(result, ["stored_reconciled"])
            self.assertEqual(retry_result, [True])
            outcomes = [item.outcome for item in store.list_records(task_id="task-race-reconcile", limit=10)]
            self.assertIn("stored", outcomes)
            self.assertIn("pending", outcomes)
            self.assertEqual(outcomes.count("pending"), 2)

    def test_reconciler_marks_authoritative_memory_match_as_stored(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace

        class NativeMemory:
            def __init__(self):
                self.record = None
            def remember_verified(self, content, **kwargs):
                self.record = SimpleNamespace(metadata=kwargs["metadata"], dedupe_key=kwargs["dedupe_key"])
                return self.record
            def get_long_term_by_dedupe_key(self, key):
                return self.record if self.record and self.record.dedupe_key == key else None

        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteMemoryWriteAuditStore(Path(directory) / "audit.db")
            memory = NativeMemory()
            record = self.make_record()
            gateway = VerifiedMemoryGateway(memory=memory, write_authorizer=lambda **_: True,
                write_audit_sink=store, principal_id="agent:test", provenance_keyring=self.keyring)
            # Simulate the crash window: Memory persisted, terminal audit did not.
            key = gateway._idempotency_key(record)
            store(MemoryWriteAuditRecord(
                principal_id="agent:test", task_id=record.task_id,
                agent_name=record.agent_name, classification=record.classification.value,
                provenance_reference=record.source_provenance,
                authorization_reference=record.authorization_reference,
                outcome="pending", reason="authorized_write_intent",
                timestamp=__import__("datetime").datetime.now(__import__("datetime").timezone.utc),
                idempotency_key=key,
                provenance_digest=gateway._provenance_binding(record)[0],
                provenance_key_id=gateway._provenance_binding(record)[1],
                provenance_signature=gateway._provenance_binding(record)[2],
            ))
            memory.remember_verified('{"answer": 42}', metadata={
                "task_id": record.task_id, "agent_name": record.agent_name,
                "classification": record.classification.value,
                "authorization_reference": record.authorization_reference,
                "source_provenance": record.source_provenance,
                "provenance_integrity_sha256": gateway._provenance_digest(record),
                "provenance_hmac_key_id": gateway._provenance_binding(record)[1],
                "provenance_hmac_signature": gateway._provenance_binding(record)[2],
            }, dedupe_key=key)
            reconciler = TrustedMemoryWriteReconciler(memory=memory, audit_store=store, provenance_keyring=self.keyring)
            self.assertEqual(reconciler.reconcile_task("task-1"), "stored_reconciled")
            self.assertFalse(store.has_unresolved_pending("task-1"))
            self.assertEqual(store.list_records(task_id="task-1")[0].outcome, "stored")

    def test_reconciler_resolves_authoritative_absence_without_claiming_stored(self):
        import tempfile
        from pathlib import Path
        from datetime import datetime, timezone

        class NativeMemory:
            def remember_verified(self, *args, **kwargs):
                raise AssertionError("reconciliation must not write Memory")
            def get_long_term_by_dedupe_key(self, key):
                return None

        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteMemoryWriteAuditStore(Path(directory) / "audit.db")
            store(MemoryWriteAuditRecord(
                principal_id="agent:test", task_id="task-absent",
                agent_name="research-agent", classification="INTERNAL",
                provenance_reference="source://report-1",
                authorization_reference="sael-decision-17",
                outcome="pending", reason="authorized_write_intent",
                timestamp=datetime.now(timezone.utc), idempotency_key="stable-key",
                **self._signed_audit_fields(task_id="task-absent", agent_name="research-agent", classification="INTERNAL", source_provenance="source://report-1", authorization_reference="sael-decision-17"),
            ))
            reconciler = TrustedMemoryWriteReconciler(memory=NativeMemory(), audit_store=store, provenance_keyring=self.keyring)
            self.assertEqual(reconciler.reconcile_task("task-absent"), "absent_retry_may_be_authorized")
            self.assertFalse(store.has_unresolved_pending("task-absent"))
            self.assertEqual(store.list_records(task_id="task-absent")[0].outcome, "reconciled_absent")

    def test_reconciler_keeps_mismatched_memory_for_manual_review(self):
        import tempfile
        from pathlib import Path
        from datetime import datetime, timezone
        from types import SimpleNamespace

        class NativeMemory:
            def remember_verified(self, *args, **kwargs):
                raise AssertionError("reconciliation must not write Memory")
            def get_long_term_by_dedupe_key(self, key):
                return SimpleNamespace(metadata={"task_id": "spoofed"})

        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteMemoryWriteAuditStore(Path(directory) / "audit.db")
            store(MemoryWriteAuditRecord(
                principal_id="agent:test", task_id="task-review",
                agent_name="research-agent", classification="INTERNAL",
                provenance_reference="source://report-1",
                authorization_reference="sael-decision-17",
                outcome="pending", reason="authorized_write_intent",
                timestamp=datetime.now(timezone.utc), idempotency_key="stable-key",
                **self._signed_audit_fields(task_id="task-review", agent_name="research-agent", classification="INTERNAL", source_provenance="source://report-1", authorization_reference="sael-decision-17"),
            ))
            reconciler = TrustedMemoryWriteReconciler(memory=NativeMemory(), audit_store=store, provenance_keyring=self.keyring)
            self.assertEqual(reconciler.reconcile_task("task-review"), "manual_review_required")
            self.assertTrue(store.has_unresolved_pending("task-review"))

    def test_authenticated_revocation_snapshot_updates_keyring_and_blocks_signing(self):
        import tempfile
        from pathlib import Path
        from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import (
            AuthenticatedRevocationController, RevocationSnapshot,
        )
        now = 1_800_000_000
        with tempfile.TemporaryDirectory() as directory:
            controller = AuthenticatedRevocationController(
                issuer="brahma-security-control-plane",
                verification_key=b"C" * 32,
                checkpoint_database=Path(directory) / "revocations.db",
                clock=lambda: now,
            )
            keyring = HMACProvenanceKeyring(
                keys={"test-v1": b"T" * 32}, active_key_id="test-v1",
                authenticated_revocation_controller=controller,
            )
            snapshot = RevocationSnapshot(
                issuer="brahma-security-control-plane", version=1,
                revoked_key_ids=("test-v1",), issued_at=now - 1, expires_at=now + 60,
            )
            signature = controller.sign_for_testing_or_control_plane(snapshot)
            self.assertEqual(keyring.apply_authenticated_revocation_snapshot(snapshot, signature),
                             frozenset({"test-v1"}))
            with self.assertRaisesRegex(RuntimeError, "revoked"):
                keyring.sign(b"must-not-sign")

    def test_snapshot_acceptance_serializes_with_concurrent_signing(self):
        import tempfile
        import threading
        import time
        from pathlib import Path
        from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import (
            AuthenticatedRevocationController, RevocationSnapshot,
        )

        now = 1_800_000_000
        with tempfile.TemporaryDirectory() as directory:
            controller = AuthenticatedRevocationController(
                issuer="brahma-security-control-plane",
                verification_key=b"C" * 32,
                checkpoint_database=Path(directory) / "revocations.db",
                clock=lambda: now,
            )
            keyring = HMACProvenanceKeyring(
                keys={"test-v1": b"T" * 32}, active_key_id="test-v1",
                authenticated_revocation_controller=controller,
            )
            refresh_entered = threading.Event()
            allow_refresh = threading.Event()
            original_read = controller.revoked_key_ids
            first_call = {"value": True}

            def blocked_read():
                if first_call["value"]:
                    first_call["value"] = False
                    refresh_entered.set()
                    if not allow_refresh.wait(timeout=5):
                        raise TimeoutError("test did not release blocked refresh")
                return original_read()

            controller.revoked_key_ids = blocked_read
            signing_result = []
            revocation_result = []
            # Protected key use now requires an authenticated checkpoint even
            # before the first revocation. Seed version 1, then revoke at v2.
            baseline = RevocationSnapshot(
                issuer="brahma-security-control-plane", version=1,
                revoked_key_ids=(), issued_at=now - 1, expires_at=now + 600,
            )
            controller.accept(
                baseline, controller.sign_for_testing_or_control_plane(baseline)
            )
            snapshot = RevocationSnapshot(
                issuer="brahma-security-control-plane", version=2,
                revoked_key_ids=("test-v1",), issued_at=now - 1, expires_at=now + 60,
            )
            signature = controller.sign_for_testing_or_control_plane(snapshot)

            signer = threading.Thread(target=lambda: signing_result.append(keyring.sign(b"race")))
            signer.start()
            self.assertTrue(refresh_entered.wait(timeout=3))

            revoker = threading.Thread(
                target=lambda: revocation_result.append(
                    keyring.apply_authenticated_revocation_snapshot(snapshot, signature)
                )
            )
            revoker.start()
            time.sleep(0.05)
            self.assertTrue(revoker.is_alive(), "revocation must wait for the in-flight atomic signing operation")
            allow_refresh.set()
            signer.join(timeout=3)
            revoker.join(timeout=3)
            self.assertFalse(signer.is_alive())
            self.assertFalse(revoker.is_alive())
            self.assertEqual(len(signing_result), 1)
            self.assertEqual(revocation_result, [frozenset({"test-v1"})])
            with self.assertRaisesRegex(RuntimeError, "revoked"):
                keyring.sign(b"after-revocation")

    def test_authenticated_revocation_rejects_unsigned_provider_updates(self):
        from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import (
            AuthenticatedRevocationController,
        )
        import tempfile
        from pathlib import Path

        class UnsignedProvider:
            def load_provenance_keys(self):
                return {"test-v1": b"T" * 32}, "test-v1", frozenset({"test-v1"})

        with tempfile.TemporaryDirectory() as directory:
            controller = AuthenticatedRevocationController(
                issuer="brahma-security-control-plane",
                verification_key=b"C" * 32,
                checkpoint_database=Path(directory) / "revocations.db",
            )
            keyring = HMACProvenanceKeyring(
                keys={"test-v1": b"T" * 32}, active_key_id="test-v1",
                authenticated_revocation_controller=controller,
            )
            keyring._revocation_provider = UnsignedProvider()
            with self.assertRaisesRegex(RuntimeError, "refresh"):
                keyring.refresh_revocations()
            self.assertEqual(keyring.revoked_key_ids(), frozenset())


    def test_second_runtime_process_cannot_sign_after_shared_revocation(self):
        import multiprocessing
        import tempfile
        from pathlib import Path
        from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import (
            AuthenticatedRevocationController, RevocationSnapshot,
        )

        context = multiprocessing.get_context("spawn")
        now = 1_800_000_000
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "shared-revocations.db"
            controller_a = AuthenticatedRevocationController(
                issuer="brahma-security-control-plane",
                verification_key=b"C" * 32,
                checkpoint_database=database,
                clock=lambda: now,
            )
            ready = context.Event()
            proceed = context.Event()
            results = context.Queue()
            runtime_b = context.Process(
                target=_multiprocess_revoked_key_sign_attempt,
                args=(str(database), ready, proceed, results),
            )
            runtime_b.start()
            try:
                self.assertTrue(ready.wait(timeout=10), "Runtime B did not initialize")
                snapshot = RevocationSnapshot(
                    issuer="brahma-security-control-plane",
                    version=1,
                    revoked_key_ids=("test-v1",),
                    issued_at=now - 1,
                    expires_at=now + 60,
                )
                signature = controller_a.sign_for_testing_or_control_plane(snapshot)
                self.assertEqual(
                    controller_a.accept(snapshot, signature),
                    frozenset({"test-v1"}),
                )
                proceed.set()
                self.assertEqual(results.get(timeout=10), "denied")
            finally:
                proceed.set()
                runtime_b.join(timeout=10)
                if runtime_b.is_alive():
                    runtime_b.terminate()
                    runtime_b.join(timeout=5)
            self.assertEqual(runtime_b.exitcode, 0)


    def test_revoked_key_blocks_verified_memory_write(self):
        import tempfile
        from pathlib import Path
        from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import (
            AuthenticatedRevocationController, RevocationSnapshot,
        )

        now = 1_800_000_000
        with tempfile.TemporaryDirectory() as directory:
            controller = AuthenticatedRevocationController(
                issuer="brahma-security-control-plane",
                verification_key=b"C" * 32,
                checkpoint_database=Path(directory) / "revocations.db",
                clock=lambda: now,
            )
            keyring = HMACProvenanceKeyring(
                keys={"test-v1": b"T" * 32}, active_key_id="test-v1",
                authenticated_revocation_controller=controller,
            )
            snapshot = RevocationSnapshot(
                issuer="brahma-security-control-plane", version=1,
                revoked_key_ids=("test-v1",), issued_at=now - 1, expires_at=now + 60,
            )
            signature = controller.sign_for_testing_or_control_plane(snapshot)
            keyring.apply_authenticated_revocation_snapshot(snapshot, signature)
            memory = FakeMemory()
            gateway = VerifiedMemoryGateway(
                memory=memory, write_authorizer=lambda **_: True,
                write_audit_sink=self.audit.append, principal_id="agent:test",
                provenance_keyring=keyring,
            )
            result = gateway.store_verified(self.make_record())
            self.assertFalse(result.stored)
            self.assertIn("signature", result.reason.lower())
            self.assertEqual(memory.writes, [])

    def test_revoked_key_cannot_verify_previously_signed_memory_provenance(self):
        import tempfile
        from pathlib import Path
        from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import (
            AuthenticatedRevocationController, RevocationSnapshot,
        )

        now = 1_800_000_000
        with tempfile.TemporaryDirectory() as directory:
            controller = AuthenticatedRevocationController(
                issuer="brahma-security-control-plane",
                verification_key=b"C" * 32,
                checkpoint_database=Path(directory) / "revocations.db",
                clock=lambda: now,
            )
            keyring = HMACProvenanceKeyring(
                keys={"test-v1": b"T" * 32}, active_key_id="test-v1",
                authenticated_revocation_controller=controller,
            )
            # Seed an authenticated empty checkpoint before exercising key use.
            baseline = RevocationSnapshot(
                issuer="brahma-security-control-plane", version=1,
                revoked_key_ids=(), issued_at=now - 1, expires_at=now + 600,
            )
            controller.accept(
                baseline, controller.sign_for_testing_or_control_plane(baseline)
            )
            payload = b"previously-signed-memory-provenance"
            key_id, signature = keyring.sign(payload)
            self.assertTrue(keyring.verify(key_id, payload, signature))
            snapshot = RevocationSnapshot(
                issuer="brahma-security-control-plane", version=2,
                revoked_key_ids=("test-v1",), issued_at=now - 1, expires_at=now + 60,
            )
            control_signature = controller.sign_for_testing_or_control_plane(snapshot)
            keyring.apply_authenticated_revocation_snapshot(snapshot, control_signature)
            self.assertFalse(keyring.verify(key_id, payload, signature))

    def test_memory_adapter_failure_is_reported_without_false_success(self):
        class BrokenMemory:
            def store(self, content, *, metadata):
                raise OSError("disk unavailable")
        gateway = VerifiedMemoryGateway(
            memory=BrokenMemory(), write_authorizer=lambda **_: True,
            write_audit_sink=self.audit.append, principal_id="agent:test",
            provenance_keyring=self.keyring,
        )
        result = gateway.store_verified(self.make_record())
        self.assertFalse(result.stored)
        self.assertIn("failed", result.reason)


if __name__ == "__main__":
    unittest.main()
