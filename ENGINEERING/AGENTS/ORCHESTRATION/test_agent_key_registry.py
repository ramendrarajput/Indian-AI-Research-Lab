"""Tests for the durable Ed25519 Agent key registry."""
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.AGENTS.ORCHESTRATION.agent_key_registry import SQLiteAgentKeyRegistry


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
