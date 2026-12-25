"""Tests for the durable Ed25519 Agent key registry."""
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import Ed25519SnapshotVerifier
from ENGINEERING.AGENTS.ORCHESTRATION.agent_key_registry import SQLiteAgentKeyRegistry
from ENGINEERING.CORE.IMPLEMENTATION.runtime_session_registry import RuntimeSessionRegistry


class SQLiteAgentKeyRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "agent-keys.sqlite"
        self.registry = SQLiteAgentKeyRegistry(database=self.path)
        self.key1 = Ed25519PrivateKey.generate().public_key()
        self.key2 = Ed25519PrivateKey.generate().public_key()

    def tearDown(self):
        self.temp.cleanup()

    def test_enroll_and_resolve_trusted_key(self):
        self.assertEqual(self.registry.enroll(
            agent_id="researcher", key_id="researcher-v1", public_key=self.key1
        ), 1)
        self.assertEqual(
            self.registry.resolve(agent_id="researcher", key_id="researcher-v1"),
            self.key1,
        )
        self.assertEqual(self.registry.active_key_id(agent_id="researcher"), "researcher-v1")

    def test_enrollment_is_idempotent_only_for_identical_active_key(self):
        self.registry.enroll(agent_id="researcher", key_id="researcher-v1", public_key=self.key1)
        self.assertEqual(
            self.registry.enroll(agent_id="researcher", key_id="researcher-v1", public_key=self.key1),
            1,
        )
        with self.assertRaises(ValueError):
            self.registry.enroll(agent_id="researcher", key_id="researcher-v1", public_key=self.key2)

    def test_rotation_atomically_revokes_old_and_activates_new_key(self):
        self.registry.enroll(agent_id="researcher", key_id="researcher-v1", public_key=self.key1)
        self.assertEqual(self.registry.rotate(
            agent_id="researcher", old_key_id="researcher-v1",
            new_key_id="researcher-v2", new_public_key=self.key2,
        ), 2)
        with self.assertRaisesRegex(PermissionError, "revoked"):
            self.registry.resolve(agent_id="researcher", key_id="researcher-v1")
        self.assertEqual(self.registry.resolve(
            agent_id="researcher", key_id="researcher-v2"
        ), self.key2)

    def test_wrong_agent_and_revoked_keys_cannot_be_resolved(self):
        self.registry.enroll(agent_id="researcher", key_id="researcher-v1", public_key=self.key1)
        with self.assertRaises(PermissionError):
            self.registry.resolve(agent_id="analyst", key_id="researcher-v1")
        self.assertTrue(self.registry.revoke(agent_id="researcher", key_id="researcher-v1"))
        self.assertFalse(self.registry.revoke(agent_id="researcher", key_id="researcher-v1"))
        with self.assertRaises(PermissionError):
            self.registry.resolve(agent_id="researcher", key_id="researcher-v1")

    def test_lifecycle_changes_write_append_only_audit_events(self):
        self.registry.enroll(
            agent_id="researcher", key_id="researcher-v1", public_key=self.key1
        )
        self.registry.rotate(
            agent_id="researcher", old_key_id="researcher-v1",
            new_key_id="researcher-v2", new_public_key=self.key2,
        )
        self.registry.revoke(agent_id="researcher", key_id="researcher-v2")

        events = self.registry.audit_events(agent_id="researcher")
        self.assertEqual([event["event_type"] for event in events],
                         ["ENROLLED", "ROTATED", "REVOKED"])
        self.assertEqual(events[1]["key_id"], "researcher-v2")
        self.assertEqual(events[1]["related_key_id"], "researcher-v1")
        self.assertEqual(events[2]["key_version"], 2)
        self.assertEqual(
            self.registry.audit_events(agent_id="researcher", after_event_id=1),
            events[1:],
        )

        import sqlite3
        with self.registry._connect() as db:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                db.execute(
                    "UPDATE agent_key_audit_events SET event_type='ENROLLED' WHERE event_id=?",
                    (events[0]["event_id"],),
                )
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                db.execute(
                    "DELETE FROM agent_key_audit_events WHERE event_id=?",
                    (events[0]["event_id"],),
                )

    def test_failed_lifecycle_operation_does_not_append_audit_event(self):
        self.registry.enroll(
            agent_id="researcher", key_id="researcher-v1", public_key=self.key1
        )
        before = self.registry.audit_events(agent_id="researcher")
        with self.assertRaises(PermissionError):
            self.registry.rotate(
                agent_id="researcher", old_key_id="researcher-unknown",
                new_key_id="researcher-v2", new_public_key=self.key2,
            )
        self.assertEqual(self.registry.audit_events(agent_id="researcher"), before)

    def test_audit_journal_detects_event_tampering(self):
        self.registry.enroll(
            agent_id="researcher", key_id="researcher-v1", public_key=self.key1
        )
        self.registry.rotate(
            agent_id="researcher", old_key_id="researcher-v1",
            new_key_id="researcher-v2", new_public_key=self.key2,
        )
        with self.registry._connect() as db:
            db.execute("DROP TRIGGER agent_key_audit_no_update")
            db.execute(
                "UPDATE agent_key_audit_events SET fingerprint=? WHERE event_id=1",
                ("0" * 64,),
            )
        with self.assertRaisesRegex(PermissionError, "journal integrity"):
            self.registry.audit_events(agent_id="researcher")

    def test_audit_journal_detects_deleted_middle_event(self):
        self.registry.enroll(
            agent_id="researcher", key_id="researcher-v1", public_key=self.key1
        )
        self.registry.rotate(
            agent_id="researcher", old_key_id="researcher-v1",
            new_key_id="researcher-v2", new_public_key=self.key2,
        )
        with self.registry._connect() as db:
            db.execute("DROP TRIGGER agent_key_audit_no_delete")
            db.execute("DELETE FROM agent_key_audit_events WHERE event_id=1")
        with self.assertRaisesRegex(PermissionError, "journal integrity"):
            self.registry.audit_events(agent_id="researcher")

    def test_reopening_registry_never_rewrites_tampered_audit_chain(self):
        self.registry.enroll(
            agent_id="researcher", key_id="researcher-v1", public_key=self.key1
        )
        with self.registry._connect() as db:
            db.execute("DROP TRIGGER agent_key_audit_no_update")
            db.execute(
                "UPDATE agent_key_audit_events SET fingerprint=? WHERE event_id=1",
                ("f" * 64,),
            )

        # Startup may restore missing triggers, but must never silently rebuild
        # or bless an established chain after an integrity violation.
        self.registry = SQLiteAgentKeyRegistry(database=self.path)
        with self.assertRaisesRegex(PermissionError, "journal integrity"):
            self.registry.audit_events(agent_id="researcher")

    def test_shared_runtime_database_anchors_agent_key_events_with_signed_checkpoint(self):
        checkpoint_private_key = Ed25519PrivateKey.generate()
        checkpoint_public_key = checkpoint_private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        runtime_registry = RuntimeSessionRegistry(
            issuer="brahma-runtime-control-plane",
            database=self.path,
            signature_verifier=Ed25519SnapshotVerifier(checkpoint_public_key),
        )
        self.registry.enroll(
            agent_id="researcher", key_id="researcher-v1", public_key=self.key1
        )

        with self.registry._connect() as db:
            mirrored = db.execute(
                "SELECT domain,source_event_id,payload FROM runtime_audit_chain "
                "WHERE domain='agent_key_registry'"
            ).fetchall()
        self.assertEqual(len(mirrored), 1)
        self.assertEqual(mirrored[0]["source_event_id"], 1)
        self.assertIn('"event_type":"ENROLLED"', mirrored[0]["payload"])

        signer = type(
            "Signer", (), {"sign": lambda self, payload: checkpoint_private_key.sign(payload)}
        )()

        class MemoryCheckpointStore:
            def __init__(self):
                self.checkpoint = None

            def load_latest(self):
                return self.checkpoint

            def store_latest(self, checkpoint):
                if self.checkpoint is None:
                    if checkpoint.sequence_number != 1:
                        raise ValueError("first checkpoint sequence must be one")
                else:
                    if checkpoint.sequence_number != self.checkpoint.sequence_number + 1:
                        raise ValueError("checkpoint sequence rollback or gap rejected")
                    if checkpoint.previous_checkpoint_hash != self.checkpoint.checkpoint_hash():
                        raise ValueError("checkpoint predecessor mismatch")
                    if checkpoint.chain_id < self.checkpoint.chain_id:
                        raise ValueError("checkpoint rollback rejected")
                self.checkpoint = checkpoint

        store = MemoryCheckpointStore()
        checkpoint = runtime_registry.create_and_store_signed_audit_checkpoint(
            signer=signer, checkpoint_store=store,
        )
        verified = runtime_registry.verify_external_audit_checkpoint(
            checkpoint_store=store,
            signature_verifier=Ed25519SnapshotVerifier(checkpoint_public_key),
        )
        self.assertEqual(verified.chain_id, checkpoint.chain_id)
        self.assertEqual(verified.event_count, 1)

        self.registry.rotate(
            agent_id="researcher", old_key_id="researcher-v1",
            new_key_id="researcher-v2", new_public_key=self.key2,
        )
        self.assertEqual(
            runtime_registry.verify_external_audit_checkpoint(
                checkpoint_store=store,
                signature_verifier=Ed25519SnapshotVerifier(checkpoint_public_key),
            ).chain_id,
            checkpoint.chain_id,
        )
        second = runtime_registry.create_and_store_signed_audit_checkpoint(
            signer=signer, checkpoint_store=store,
            previous_checkpoint_verifier=Ed25519SnapshotVerifier(checkpoint_public_key),
        )
        self.assertEqual(second.sequence_number, 2)
        self.assertEqual(second.event_count, 2)
        self.assertEqual(second.previous_checkpoint_hash, checkpoint.checkpoint_hash())

    def test_restart_preserves_registry_and_revocation_state(self):
        self.registry.enroll(agent_id="researcher", key_id="researcher-v1", public_key=self.key1)
        self.registry = SQLiteAgentKeyRegistry(database=self.path)
        self.assertEqual(self.registry.resolve(
            agent_id="researcher", key_id="researcher-v1"
        ), self.key1)

    def test_second_active_key_requires_explicit_rotation(self):
        self.registry.enroll(agent_id="researcher", key_id="researcher-v1", public_key=self.key1)
        with self.assertRaisesRegex(ValueError, "use rotate"):
            self.registry.enroll(agent_id="researcher", key_id="researcher-v2", public_key=self.key2)


if __name__ == "__main__":
    unittest.main()
