"""Tests for signed Emergency Stop audit checkpoints."""
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.AGENTS.ORCHESTRATION.durable_emergency_stop import SQLiteEmergencyStopStore
from ENGINEERING.AGENTS.ORCHESTRATION.emergency_stop_checkpoint import (
    create_emergency_stop_checkpoint, verify_emergency_stop_checkpoint,
    accept_emergency_stop_checkpoint, SQLiteRuntimeAuditCheckpointStore,
)
from ENGINEERING.CORE.IMPLEMENTATION.runtime_audit_key_registry import (
    AuditSigningKeyRecord, AuditSigningKeyRegistry,
)


def raw_public(key):
    return key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


class EmergencyStopCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = 1_800_000_000
        self.root = Ed25519PrivateKey.generate()
        self.signer = Ed25519PrivateKey.generate()
        self.registry = AuditSigningKeyRegistry(
            database=Path(self.temp.name) / "keys.sqlite3",
            root_public_key=raw_public(self.root), clock=lambda: self.now,
        )
        record = AuditSigningKeyRecord(
            key_id="emergency-stop-key", version=1,
            public_key=raw_public(self.signer),
            valid_from=self.now - 10, valid_until=self.now + 3600,
            action="REGISTER", recorded_at=self.now,
        )
        self.registry.register_key(
            record=record, root_signature=self.root.sign(record.canonical_bytes()),
        )
        self.store = SQLiteEmergencyStopStore(
            database=Path(self.temp.name) / "stop.sqlite3",
        )

    def test_checkpoint_signs_and_verifies_current_journal_prefix(self):
        self.store.set_state(scope="*", stopped=True, reason="incident")
        checkpoint = create_emergency_stop_checkpoint(
            store=self.store, signing_key=self.signer,
            signing_key_id="emergency-stop-key", signing_key_version=1,
            created_at=self.now,
        )
        verify_emergency_stop_checkpoint(
            checkpoint=checkpoint, key_registry=self.registry,
        )
        self.assertEqual(checkpoint.event_count, 1)

    def test_checkpoint_payload_tampering_is_rejected(self):
        self.store.set_state(scope="*", stopped=True, reason="incident")
        checkpoint = create_emergency_stop_checkpoint(
            store=self.store, signing_key=self.signer,
            signing_key_id="emergency-stop-key", signing_key_version=1,
            created_at=self.now,
        )
        altered = type(checkpoint)(
            chain_id=checkpoint.chain_id, chain_hash="f" * 64,
            event_count=checkpoint.event_count, created_at=checkpoint.created_at,
            signature=checkpoint.signature, sequence_number=checkpoint.sequence_number,
            previous_checkpoint_hash=checkpoint.previous_checkpoint_hash,
            signing_key_id=checkpoint.signing_key_id,
            signing_key_version=checkpoint.signing_key_version,
        )
        with self.assertRaisesRegex(ValueError, "signature"):
            verify_emergency_stop_checkpoint(
                checkpoint=altered, key_registry=self.registry,
            )

    def test_accept_checkpoint_verifies_signature_and_journal_prefix(self):
        checkpoint_store = SQLiteRuntimeAuditCheckpointStore(
            database=Path(self.temp.name) / "checkpoint.sqlite3",
        )
        self.store.set_state(scope="*", stopped=True, reason="incident")
        checkpoint = create_emergency_stop_checkpoint(
            store=self.store, signing_key=self.signer,
            signing_key_id="emergency-stop-key", signing_key_version=1,
            created_at=self.now,
        )
        accept_emergency_stop_checkpoint(
            checkpoint=checkpoint, journal_store=self.store,
            key_registry=self.registry, checkpoint_store=checkpoint_store,
        )
        self.assertEqual(checkpoint_store.load_latest(), checkpoint)

    def test_accept_checkpoint_rejects_journal_prefix_mismatch(self):
        checkpoint_store = SQLiteRuntimeAuditCheckpointStore(
            database=Path(self.temp.name) / "checkpoint.sqlite3",
        )
        self.store.set_state(scope="*", stopped=True, reason="incident")
        checkpoint = create_emergency_stop_checkpoint(
            store=self.store, signing_key=self.signer,
            signing_key_id="emergency-stop-key", signing_key_version=1,
            created_at=self.now,
        )
        self.store.set_state(scope="agent:child", stopped=True, reason="later event")
        with self.assertRaisesRegex(ValueError, "journal prefix"):
            accept_emergency_stop_checkpoint(
                checkpoint=checkpoint, journal_store=self.store,
                key_registry=self.registry, checkpoint_store=checkpoint_store,
            )

    def test_checkpoint_store_enforces_monotonic_sequence_and_chain(self):
        store = SQLiteRuntimeAuditCheckpointStore(
            database=Path(self.temp.name) / "checkpoint.sqlite3",
        )
        self.store.set_state(scope="*", stopped=True, reason="incident")
        first = create_emergency_stop_checkpoint(
            store=self.store, signing_key=self.signer,
            signing_key_id="emergency-stop-key", signing_key_version=1,
            created_at=self.now, sequence_number=1,
        )
        store.store_latest(first)
        self.assertEqual(store.load_latest(), first)
        second = create_emergency_stop_checkpoint(
            store=self.store, signing_key=self.signer,
            signing_key_id="emergency-stop-key", signing_key_version=1,
            created_at=self.now + 1, sequence_number=2,
            previous_checkpoint_hash=first.checkpoint_hash(),
        )
        store.store_latest(second)
        store.verify_integrity()
        self.assertEqual(store.load_latest(), second)
        with self.assertRaisesRegex(ValueError, "next monotonic"):
            store.store_latest(first)

    def test_checkpoint_store_rejects_wrong_previous_checkpoint(self):
        store = SQLiteRuntimeAuditCheckpointStore(
            database=Path(self.temp.name) / "checkpoint.sqlite3",
        )
        self.store.set_state(scope="*", stopped=True, reason="incident")
        first = create_emergency_stop_checkpoint(
            store=self.store, signing_key=self.signer,
            signing_key_id="emergency-stop-key", signing_key_version=1,
            created_at=self.now,
        )
        altered = type(first)(
            chain_id=first.chain_id, chain_hash=first.chain_hash,
            event_count=first.event_count, created_at=first.created_at,
            signature=first.signature, sequence_number=1,
            previous_checkpoint_hash="f" * 64,
            signing_key_id=first.signing_key_id,
            signing_key_version=first.signing_key_version,
        )
        with self.assertRaisesRegex(ValueError, "does not extend"):
            store.store_latest(altered)

    def test_checkpoint_rejects_unknown_key_version(self):
        self.store.set_state(scope="*", stopped=True, reason="incident")
        checkpoint = create_emergency_stop_checkpoint(
            store=self.store, signing_key=self.signer,
            signing_key_id="unknown-key", signing_key_version=1,
            created_at=self.now,
        )
        with self.assertRaisesRegex(ValueError, "unknown"):
            verify_emergency_stop_checkpoint(
                checkpoint=checkpoint, key_registry=self.registry,
            )


if __name__ == "__main__":
    unittest.main()
