"""Tests for signed Runtime session leases and durable revocation."""
import sqlite3
from dataclasses import replace
import tempfile
import time
import unittest

from cryptography.exceptions import InvalidSignature
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import Ed25519SnapshotVerifier
from ENGINEERING.CORE.IMPLEMENTATION.runtime_session_registry import (
    RuntimeSessionLease, RuntimeSessionRegistry, RuntimeSessionLeaseIssuer,
)
from ENGINEERING.CORE.IMPLEMENTATION.runtime_builder import RuntimeBuilder
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import Principal




def _register_lease_in_worker(database, public_key, lease, signature, now):
    verifier = Ed25519SnapshotVerifier(public_key)
    registry = RuntimeSessionRegistry(
        issuer="brahma-runtime-control-plane", database=database,
        signature_verifier=verifier, clock=lambda: now,
        maximum_lifetime_seconds=600,
    )
    try:
        registry.register(lease, signature)
        return "registered"
    except ValueError as error:
        if "already been registered" in str(error):
            return "duplicate"
        raise


def _terminal_transition_in_worker(database, public_key, now, action):
    verifier = Ed25519SnapshotVerifier(public_key)
    registry = RuntimeSessionRegistry(
        issuer="brahma-runtime-control-plane", database=database,
        signature_verifier=verifier, clock=lambda: now,
        maximum_lifetime_seconds=600,
    )
    if action == "expire":
        return registry.is_active(session_id="terminal-race-session", principal_id="operator-1")
    if action == "revoke":
        return registry.revoke(session_id="terminal-race-session", reason="multiprocess race")
    raise ValueError("unsupported terminal transition")


class RuntimeSessionRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "runtime-sessions.sqlite3"
        self.now = 1_800_000_000
        self.private_key = Ed25519PrivateKey.generate()
        public_key = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        self.verifier = Ed25519SnapshotVerifier(public_key)
        self.registry = self.make_registry()

    def make_registry(self, busy_timeout_seconds=10.0):
        return RuntimeSessionRegistry(
            issuer="brahma-runtime-control-plane",
            database=self.database,
            signature_verifier=self.verifier,
            clock=lambda: self.now,
            maximum_lifetime_seconds=600,
            busy_timeout_seconds=busy_timeout_seconds,
        )

    def lease(self, session_id="session-1", principal_id="operator-1",
              issued_at=None, expires_at=None):
        return RuntimeSessionLease(
            issuer="brahma-runtime-control-plane",
            session_id=session_id,
            principal_id=principal_id,
            issued_at=self.now - 5 if issued_at is None else issued_at,
            expires_at=self.now + 300 if expires_at is None else expires_at,
        )

    def register(self, lease):
        self.registry.register(lease, self.private_key.sign(lease.canonical_bytes()))

    def test_database_integrity_check_detects_missing_audit_schema(self):
        self.registry.verify_integrity()
        with sqlite3.connect(self.database) as connection:
            connection.execute("DROP TABLE runtime_session_events")
        with self.assertRaisesRegex(RuntimeError, "schema is incomplete"):
            self.registry.verify_integrity()

    def test_integrity_check_rejects_missing_required_column(self):
        with sqlite3.connect(self.database) as connection:
            connection.execute("ALTER TABLE runtime_session_events RENAME TO runtime_session_events_saved")
            connection.execute("""
                CREATE TABLE runtime_session_events (
                    event_id INTEGER PRIMARY KEY,
                    session_id TEXT NOT NULL
                )
            """)
        with self.assertRaisesRegex(RuntimeError, "schema is incomplete"):
            self.registry.verify_integrity()

    def test_integrity_check_rejects_missing_immutable_audit_trigger(self):
        with sqlite3.connect(self.database) as connection:
            connection.execute("DROP TRIGGER runtime_session_events_no_delete")
        with self.assertRaisesRegex(RuntimeError, "immutable audit protections are incomplete"):
            self.registry.verify_integrity()

    def test_audit_hash_chain_verifies_registered_and_revoked_session_events(self):
        lease = self.lease(session_id="hash-chain-session")
        signature = self.private_key.sign(lease.canonical_bytes())
        self.registry.register(lease, signature)
        self.assertTrue(self.registry.revoke(
            session_id=lease.session_id, reason="test revocation"
        ))
        self.registry.verify_audit_chain()
        with sqlite3.connect(self.database) as connection:
            chain_rows = connection.execute(
                "SELECT domain, source_event_id, previous_hash, event_hash "
                "FROM runtime_audit_chain ORDER BY chain_id"
            ).fetchall()
        self.assertEqual(len(chain_rows), 2)
        self.assertEqual(chain_rows[0][2], "0" * 64)
        self.assertEqual(chain_rows[1][2], chain_rows[0][3])

    def test_audit_hash_chain_detects_payload_tampering_after_trigger_bypass(self):
        lease = self.lease(session_id="tamper-detection-session")
        signature = self.private_key.sign(lease.canonical_bytes())
        self.registry.register(lease, signature)
        with sqlite3.connect(self.database) as connection:
            connection.execute("DROP TRIGGER runtime_audit_chain_no_update")
            connection.execute(
                "UPDATE runtime_audit_chain SET payload=? WHERE chain_id=1",
                ('{"domain":"session","source_event_id":1,"payload":{"event_type":"ALTERED"}}',),
            )
        with self.assertRaisesRegex(RuntimeError, "hash chain verification failed"):
            self.registry.verify_audit_chain()

    def test_signed_external_checkpoint_verifies_chain_prefix(self):
        lease = self.lease(session_id="checkpoint-session")
        self.registry.register(lease, self.private_key.sign(lease.canonical_bytes()))
        checkpoint_key = Ed25519PrivateKey.generate()
        signer = type("Signer", (), {"sign": lambda self, payload: checkpoint_key.sign(payload)})()
        verifier = Ed25519SnapshotVerifier(checkpoint_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        ))
        checkpoint = self.registry.create_signed_audit_checkpoint(signer)
        self.registry.verify_signed_audit_checkpoint(checkpoint, verifier)
        self.assertEqual(checkpoint.event_count, 1)
        self.assertEqual(checkpoint.chain_id, 1)

    def test_signed_external_checkpoint_rejects_truncated_local_chain(self):
        lease = self.lease(session_id="checkpoint-truncation")
        self.registry.register(lease, self.private_key.sign(lease.canonical_bytes()))
        checkpoint_key = Ed25519PrivateKey.generate()
        signer = type("Signer", (), {"sign": lambda self, payload: checkpoint_key.sign(payload)})()
        verifier = Ed25519SnapshotVerifier(checkpoint_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        ))
        checkpoint = self.registry.create_signed_audit_checkpoint(signer)
        with sqlite3.connect(self.database) as connection:
            connection.execute("DROP TRIGGER runtime_audit_chain_no_delete")
            connection.execute("DELETE FROM runtime_audit_chain")
        with self.assertRaisesRegex(RuntimeError, "checkpoint does not match"):
            self.registry.verify_signed_audit_checkpoint(checkpoint, verifier)

    def test_external_checkpoint_store_round_trip_and_startup_verification(self):
        lease = self.lease(session_id="external-checkpoint-runtime")
        self.registry.register(lease, self.private_key.sign(lease.canonical_bytes()))
        checkpoint_key = Ed25519PrivateKey.generate()
        signer = type("Signer", (), {"sign": lambda self, payload: checkpoint_key.sign(payload)})()
        verifier = Ed25519SnapshotVerifier(checkpoint_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        ))
        class MemoryCheckpointStore:
            def __init__(self):
                self.checkpoint = None
            def load_latest(self):
                return self.checkpoint
            def store_latest(self, checkpoint):
                if self.checkpoint is not None:
                    if checkpoint.sequence_number != self.checkpoint.sequence_number + 1:
                        raise ValueError("checkpoint sequence rollback or gap rejected")
                    if checkpoint.previous_checkpoint_hash != self.checkpoint.checkpoint_hash():
                        raise ValueError("checkpoint predecessor mismatch")
                    if checkpoint.chain_id < self.checkpoint.chain_id:
                        raise ValueError("checkpoint rollback rejected")
                elif checkpoint.sequence_number != 1:
                    raise ValueError("first checkpoint sequence must be one")
                self.checkpoint = checkpoint
        store = MemoryCheckpointStore()
        checkpoint = self.registry.create_and_store_signed_audit_checkpoint(
            signer=signer, checkpoint_store=store
        )
        self.assertIs(store.checkpoint, checkpoint)
        self.assertIs(
            self.registry.verify_external_audit_checkpoint(
                checkpoint_store=store, signature_verifier=verifier
            ),
            checkpoint,
        )

    def test_checkpoint_sequence_links_to_previous_checkpoint(self):
        checkpoint_key = Ed25519PrivateKey.generate()
        checkpoint_public_key = checkpoint_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        checkpoint_verifier = Ed25519SnapshotVerifier(checkpoint_public_key)
        signer = type("Signer", (), {"sign": lambda self, payload: checkpoint_key.sign(payload)})()
        class MemoryCheckpointStore:
            def __init__(self):
                self.checkpoint = None
            def load_latest(self):
                return self.checkpoint
            def store_latest(self, checkpoint):
                if self.checkpoint is None:
                    if checkpoint.sequence_number != 1:
                        raise ValueError("first sequence must be one")
                else:
                    if checkpoint.sequence_number != self.checkpoint.sequence_number + 1:
                        raise ValueError("sequence rollback or gap")
                    if checkpoint.previous_checkpoint_hash != self.checkpoint.checkpoint_hash():
                        raise ValueError("predecessor mismatch")
                self.checkpoint = checkpoint
        store = MemoryCheckpointStore()
        first = self.registry.create_and_store_signed_audit_checkpoint(
            signer=signer, checkpoint_store=store
        )
        lease = self.lease(session_id="checkpoint-sequence-two")
        self.register(lease)
        second = self.registry.create_and_store_signed_audit_checkpoint(
            signer=signer, checkpoint_store=store,
            previous_checkpoint_verifier=checkpoint_verifier,
        )
        self.assertEqual(first.sequence_number, 1)
        self.assertEqual(second.sequence_number, 2)
        self.assertEqual(second.previous_checkpoint_hash, first.checkpoint_hash())
        with self.assertRaisesRegex(ValueError, "sequence rollback or gap"):
            store.store_latest(first)

    def test_checkpoint_extension_rejects_forged_previous_signature(self):
        checkpoint_key = Ed25519PrivateKey.generate()
        signer = type("Signer", (), {"sign": lambda self, payload: checkpoint_key.sign(payload)})()
        verifier = Ed25519SnapshotVerifier(checkpoint_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        ))

        class MemoryCheckpointStore:
            def __init__(self):
                self.checkpoint = None
            def load_latest(self):
                return self.checkpoint
            def store_latest(self, checkpoint):
                self.checkpoint = checkpoint

        store = MemoryCheckpointStore()
        first = self.registry.create_and_store_signed_audit_checkpoint(
            signer=signer, checkpoint_store=store,
        )
        store.checkpoint = replace(first, signature=b"forged-signature")
        with self.assertRaisesRegex(PermissionError, "authentication failed"):
            self.registry.create_and_store_signed_audit_checkpoint(
                signer=signer, checkpoint_store=store,
                previous_checkpoint_verifier=verifier,
            )
        self.assertEqual(store.checkpoint.signature, b"forged-signature")

    def test_checkpoint_extension_requires_verifier_for_existing_checkpoint(self):
        checkpoint_key = Ed25519PrivateKey.generate()
        signer = type("Signer", (), {"sign": lambda self, payload: checkpoint_key.sign(payload)})()

        class MemoryCheckpointStore:
            def __init__(self):
                self.checkpoint = None
            def load_latest(self):
                return self.checkpoint
            def store_latest(self, checkpoint):
                self.checkpoint = checkpoint

        store = MemoryCheckpointStore()
        first = self.registry.create_and_store_signed_audit_checkpoint(
            signer=signer, checkpoint_store=store,
        )
        with self.assertRaisesRegex(RuntimeError, "trusted verifier is required"):
            self.registry.create_and_store_signed_audit_checkpoint(
                signer=signer, checkpoint_store=store,
            )
        self.assertIs(store.checkpoint, first)

    def test_external_checkpoint_missing_fails_closed(self):
        class EmptyCheckpointStore:
            def load_latest(self):
                return None
        checkpoint_key = Ed25519PrivateKey.generate()
        verifier = Ed25519SnapshotVerifier(checkpoint_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        ))
        with self.assertRaisesRegex(RuntimeError, "No trusted external"):
            self.registry.verify_external_audit_checkpoint(
                checkpoint_store=EmptyCheckpointStore(), signature_verifier=verifier
            )

    def test_database_integrity_check_rejects_corrupt_database(self):
        with sqlite3.connect(self.database) as connection:
            connection.execute("PRAGMA writable_schema=ON")
            connection.execute(
                "UPDATE sqlite_master SET sql='CREATE TABLE malformed(' "
                "WHERE name='runtime_sessions'"
            )
            connection.execute("PRAGMA writable_schema=OFF")
        with self.assertRaises(sqlite3.DatabaseError):
            self.registry.verify_integrity()

    def test_database_lock_timeout_fails_closed_without_partial_registration(self):
        lease = self.lease(session_id="locked-registration")
        signature = self.private_key.sign(lease.canonical_bytes())
        short_wait_registry = self.make_registry(busy_timeout_seconds=0.02)
        with sqlite3.connect(self.database, timeout=1.0, isolation_level=None) as blocker:
            blocker.execute("BEGIN IMMEDIATE")
            try:
                started = time.monotonic()
                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    short_wait_registry.register(lease, signature)
                elapsed = time.monotonic() - started
                self.assertLess(elapsed, 1.0, "registry ignored its configured 20ms lock timeout")
            finally:
                blocker.rollback()
        self.assertFalse(self.registry.is_active(session_id=lease.session_id, principal_id=lease.principal_id))
        self.assertEqual(self.registry.list_events(session_id=lease.session_id), [])

    def test_signed_lease_is_bound_to_principal_and_survives_registry_restart(self):
        lease = self.lease()
        self.register(lease)
        self.assertTrue(self.registry.is_active(session_id="session-1", principal_id="operator-1"))
        self.assertFalse(self.registry.is_active(session_id="session-1", principal_id="operator-2"))
        restarted = self.make_registry()
        self.assertTrue(restarted.is_active(session_id="session-1", principal_id="operator-1"))

    def test_forged_signature_wrong_issuer_and_expired_lease_are_rejected(self):
        lease = self.lease()
        with self.assertRaises(PermissionError):
            self.registry.register(lease, b"forged")
        wrong = RuntimeSessionLease(
            "untrusted", lease.session_id, lease.principal_id, lease.issued_at, lease.expires_at
        )
        with self.assertRaises(PermissionError):
            self.register(wrong)
        expired = self.lease(session_id="expired", expires_at=self.now - 1)
        with self.assertRaisesRegex(ValueError, "not currently valid"):
            self.register(expired)

    def test_lease_lifetime_is_bounded(self):
        lease = self.lease(expires_at=self.now + 601)
        with self.assertRaisesRegex(ValueError, "maximum lifetime"):
            self.register(lease)

    def test_failed_expiry_audit_insert_rolls_back_state_change(self):
        lease = self.lease(expires_at=self.now + 10)
        self.register(lease)
        self.now += 11
        with sqlite3.connect(self.database) as connection:
            connection.execute("""
                CREATE TRIGGER reject_expiry_audit
                BEFORE INSERT ON runtime_session_events
                WHEN NEW.event_type = 'SESSION_EXPIRED'
                BEGIN
                    SELECT RAISE(ABORT, 'simulated expiry audit failure');
                END
            """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "simulated expiry audit failure"):
            self.registry.is_active(session_id="session-1", principal_id="operator-1")
        with sqlite3.connect(self.database) as connection:
            state = connection.execute(
                "SELECT state FROM runtime_sessions WHERE session_id=?",
                ("session-1",),
            ).fetchone()
        self.assertEqual(state, ("ACTIVE",))
        self.assertEqual(
            [event["event_type"] for event in self.registry.list_events(session_id="session-1")],
            ["SESSION_REGISTERED"],
        )

    def test_expiry_is_persisted_and_session_cannot_be_resumed(self):
        lease = self.lease(expires_at=self.now + 10)
        self.register(lease)
        self.now += 11
        self.assertFalse(self.registry.is_active(session_id="session-1", principal_id="operator-1"))
        self.now -= 20
        self.assertFalse(self.registry.is_active(session_id="session-1", principal_id="operator-1"))

    def test_failed_revocation_audit_insert_rolls_back_state_change(self):
        self.register(self.lease())
        with sqlite3.connect(self.database) as connection:
            connection.execute("""
                CREATE TRIGGER reject_revocation_audit
                BEFORE INSERT ON runtime_session_events
                WHEN NEW.event_type = 'SESSION_REVOKED'
                BEGIN
                    SELECT RAISE(ABORT, 'simulated audit sink failure');
                END
            """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "simulated audit sink failure"):
            self.registry.revoke(session_id="session-1", reason="operator request")
        with sqlite3.connect(self.database) as connection:
            state = connection.execute(
                "SELECT state, revocation_reason FROM runtime_sessions WHERE session_id=?",
                ("session-1",),
            ).fetchone()
        self.assertEqual(state, ("ACTIVE", None))
        self.assertEqual(
            [event["event_type"] for event in self.registry.list_events(session_id="session-1")],
            ["SESSION_REGISTERED"],
        )

    def test_revocation_is_durable_and_idempotent(self):
        self.register(self.lease())
        self.assertTrue(self.registry.revoke(session_id="session-1", reason="operator revoked"))
        self.assertFalse(self.registry.revoke(session_id="session-1", reason="repeat"))
        self.assertFalse(self.registry.is_active(session_id="session-1", principal_id="operator-1"))
        self.assertFalse(self.make_registry().is_active(
            session_id="session-1", principal_id="operator-1"
        ))

    def test_lifecycle_events_are_append_only_and_include_register_expiry(self):
        lease = self.lease(expires_at=self.now + 10)
        self.register(lease)
        self.assertEqual(
            [event["event_type"] for event in self.registry.list_events(session_id="session-1")],
            ["SESSION_REGISTERED"],
        )
        self.now += 11
        self.assertFalse(self.registry.is_active(session_id="session-1", principal_id="operator-1"))
        self.assertEqual(
            [event["event_type"] for event in self.registry.list_events(session_id="session-1")],
            ["SESSION_REGISTERED", "SESSION_EXPIRED"],
        )
        self.assertEqual(
            len(self.make_registry().list_events(session_id="session-1")), 2
        )

    def test_revocation_event_contains_reason_and_does_not_duplicate(self):
        self.register(self.lease())
        self.assertTrue(self.registry.revoke(session_id="session-1", reason="operator request"))
        self.assertFalse(self.registry.revoke(session_id="session-1", reason="repeat"))
        events = self.registry.list_events(session_id="session-1")
        self.assertEqual([event["event_type"] for event in events],
                         ["SESSION_REGISTERED", "SESSION_REVOKED"])
        self.assertEqual(events[-1]["detail"], "operator request")
        self.assertEqual(events[0]["lease_digest"], events[-1]["lease_digest"])

    def test_audit_events_reject_direct_update_and_delete(self):
        self.register(self.lease())
        with sqlite3.connect(self.database) as connection:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "audit events are immutable"):
                connection.execute(
                    "UPDATE runtime_session_events SET detail='tampered' WHERE session_id=?",
                    ("session-1",),
                )
            with self.assertRaisesRegex(sqlite3.IntegrityError, "audit events are immutable"):
                connection.execute(
                    "DELETE FROM runtime_session_events WHERE session_id=?",
                    ("session-1",),
                )
        self.assertEqual(
            [event["event_type"] for event in self.registry.list_events(session_id="session-1")],
            ["SESSION_REGISTERED"],
        )

    def test_concurrent_expiry_checks_record_exactly_one_event(self):
        lease = self.lease(expires_at=self.now + 10)
        self.register(lease)
        self.now += 11
        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(
                lambda _: self.registry.is_active(
                    session_id="session-1", principal_id="operator-1"
                ),
                range(8),
            ))
        self.assertEqual(results, [False] * 8)
        events = self.registry.list_events(session_id="session-1")
        self.assertEqual(
            [event["event_type"] for event in events],
            ["SESSION_REGISTERED", "SESSION_EXPIRED"],
        )

    def test_concurrent_revocations_record_exactly_one_event(self):
        self.register(self.lease())
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(
                lambda reason: self.registry.revoke(session_id="session-1", reason=reason),
                ("operator-1", "operator-2"),
            ))
        self.assertEqual(sorted(results), [False, True])
        events = self.registry.list_events(session_id="session-1")
        self.assertEqual(
            [event["event_type"] for event in events],
            ["SESSION_REGISTERED", "SESSION_REVOKED"],
        )

    def test_concurrent_expiry_and_revocation_record_one_terminal_transition(self):
        lease = self.lease(expires_at=self.now + 10)
        self.register(lease)
        self.now += 11
        with ThreadPoolExecutor(max_workers=2) as executor:
            expiry = executor.submit(
                self.registry.is_active,
                session_id="session-1",
                principal_id="operator-1",
            )
            revocation = executor.submit(
                self.registry.revoke,
                session_id="session-1",
                reason="concurrent operator revocation",
            )
            self.assertFalse(expiry.result())
            revocation.result()
        events = self.registry.list_events(session_id="session-1")
        event_types = [event["event_type"] for event in events]
        self.assertEqual(event_types[0], "SESSION_REGISTERED")
        self.assertEqual(len(event_types), 2)
        self.assertIn(event_types[1], {"SESSION_EXPIRED", "SESSION_REVOKED"})
        with sqlite3.connect(self.database) as connection:
            state = connection.execute(
                "SELECT state FROM runtime_sessions WHERE session_id=?",
                ("session-1",),
            ).fetchone()
        self.assertIn(state, [("EXPIRED",), ("REVOKED",)])

    def test_multiprocess_expiry_and_revocation_commit_one_terminal_event(self):
        lease = self.lease(
            session_id="terminal-race-session",
            expires_at=self.now + 10,
        )
        self.register(lease)
        now = self.now + 11
        public_key = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        with ProcessPoolExecutor(max_workers=2) as executor:
            expiry = executor.submit(
                _terminal_transition_in_worker,
                str(self.database), public_key, now, "expire",
            )
            revocation = executor.submit(
                _terminal_transition_in_worker,
                str(self.database), public_key, now, "revoke",
            )
            self.assertFalse(expiry.result())
            revocation.result()
        events = self.registry.list_events(session_id=lease.session_id)
        event_types = [event["event_type"] for event in events]
        self.assertEqual(event_types[0], "SESSION_REGISTERED")
        self.assertEqual(len(event_types), 2)
        self.assertIn(event_types[1], {"SESSION_EXPIRED", "SESSION_REVOKED"})
        with sqlite3.connect(self.database) as connection:
            state = connection.execute(
                "SELECT state FROM runtime_sessions WHERE session_id=?",
                (lease.session_id,),
            ).fetchone()
        self.assertIn(state, [("EXPIRED",), ("REVOKED",)])

    def test_existing_registry_database_gets_audit_schema_on_upgrade(self):
        with sqlite3.connect(self.database) as connection:
            connection.execute("DROP TRIGGER IF EXISTS runtime_session_events_no_update")
            connection.execute("DROP TRIGGER IF EXISTS runtime_session_events_no_delete")
            connection.execute("DROP TABLE runtime_session_events")
        upgraded = self.make_registry()
        with sqlite3.connect(self.database) as connection:
            event_table = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='runtime_session_events'"
            ).fetchone()
            trigger_names = {
                row[0] for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='trigger' "
                    "AND name LIKE 'runtime_session_events_no_%'"
                )
            }
        self.assertIsNotNone(event_table)
        self.assertEqual(
            trigger_names,
            {"runtime_session_events_no_update", "runtime_session_events_no_delete"},
        )
        self.assertIsInstance(upgraded, RuntimeSessionRegistry)

    def test_failed_registration_audit_insert_rolls_back_session_record(self):
        lease = self.lease()
        with sqlite3.connect(self.database) as connection:
            connection.execute("""
                CREATE TRIGGER reject_registration_audit
                BEFORE INSERT ON runtime_session_events
                WHEN NEW.event_type = 'SESSION_REGISTERED'
                BEGIN
                    SELECT RAISE(ABORT, 'simulated registration audit failure');
                END
            """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "simulated registration audit failure"):
            self.register(lease)
        with sqlite3.connect(self.database) as connection:
            session = connection.execute(
                "SELECT session_id FROM runtime_sessions WHERE session_id=?",
                ("session-1",),
            ).fetchone()
            events = connection.execute(
                "SELECT event_type FROM runtime_session_events WHERE session_id=?",
                ("session-1",),
            ).fetchall()
        self.assertIsNone(session)
        self.assertEqual(events, [])

    def test_clock_rejects_boolean_and_non_integer_timestamps(self):
        lease = self.lease()
        self.registry._clock = lambda: True
        with self.assertRaisesRegex(TypeError, "integer Unix timestamp"):
            self.register(lease)
        self.registry._clock = lambda: True
        with self.assertRaisesRegex(TypeError, "integer Unix timestamp"):
            self.registry.is_active(session_id="session-1", principal_id="operator-1")
        self.registry._clock = lambda: 1_800_000_000.5
        with self.assertRaisesRegex(TypeError, "integer Unix timestamp"):
            self.registry.is_active(session_id="session-1", principal_id="operator-1")
        with self.assertRaisesRegex(TypeError, "integer Unix timestamp"):
            self.registry.revoke(session_id="session-1", reason="operator request")

    def test_revocation_validates_clock_even_when_session_is_unknown(self):
        self.registry._clock = lambda: False
        with self.assertRaisesRegex(TypeError, "integer Unix timestamp"):
            self.registry.revoke(session_id="unknown-session", reason="operator request")
        self.assertEqual(self.registry.list_events(session_id="unknown-session"), [])

    def test_duplicate_session_registration_is_rejected(self):
        lease = self.lease()
        self.register(lease)
        with self.assertRaisesRegex(ValueError, "already been registered"):
            self.register(lease)

    def test_multiprocess_registration_has_exactly_one_winner(self):
        lease = self.lease(session_id="multiprocess-session")
        signature = self.private_key.sign(lease.canonical_bytes())
        public_key = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        with ProcessPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(
                _register_lease_in_worker,
                [str(self.database)] * 4, [public_key] * 4,
                [lease] * 4, [signature] * 4, [self.now] * 4,
            ))
        self.assertEqual(results.count("registered"), 1)
        self.assertEqual(results.count("duplicate"), 3)
        self.assertTrue(self.registry.is_active(
            session_id=lease.session_id, principal_id=lease.principal_id
        ))
        self.assertEqual(
            [event["event_type"] for event in self.registry.list_events(
                session_id=lease.session_id
            )], ["SESSION_REGISTERED"],
        )

    def test_concurrent_registration_across_registry_instances_has_one_winner(self):
        lease = self.lease(session_id="concurrent-session")
        signature = self.private_key.sign(lease.canonical_bytes())
        registries = (self.registry, self.make_registry())

        def attempt(registry):
            try:
                registry.register(lease, signature)
                return "registered"
            except ValueError as error:
                if "already been registered" not in str(error):
                    raise
                return "duplicate"

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(attempt, registries))
        self.assertEqual(sorted(results), ["duplicate", "registered"])
        self.assertTrue(self.registry.is_active(
            session_id=lease.session_id, principal_id=lease.principal_id
        ))
        self.assertEqual(
            [event["event_type"] for event in self.registry.list_events(session_id=lease.session_id)],
            ["SESSION_REGISTERED"],
        )

    def test_concurrent_principal_epoch_revocation_invalidates_old_lease(self):
        lease = self.lease(session_id="epoch-race-session", principal_id="epoch-race-user")
        signature = self.private_key.sign(lease.canonical_bytes())
        second_registry = self.make_registry()

        def register_old_lease():
            try:
                self.registry.register(lease, signature)
                return "registered"
            except PermissionError:
                return "stale"

        def revoke_authority():
            return second_registry.revoke_principal(
                principal_id=lease.principal_id, reason="concurrent authority rotation"
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            register_future = executor.submit(register_old_lease)
            revoke_future = executor.submit(revoke_authority)
            registration_result = register_future.result()
            new_epoch = revoke_future.result()

        self.assertIn(registration_result, {"registered", "stale"})
        self.assertEqual(new_epoch, 1)
        self.assertEqual(self.registry.authority_epoch(principal_id=lease.principal_id), 1)
        self.assertFalse(self.registry.is_active(
            session_id=lease.session_id, principal_id=lease.principal_id
        ))

    def test_assert_active_fails_closed_for_unknown_or_wrong_principal(self):
        with self.assertRaises(PermissionError):
            self.registry.assert_active(session_id="missing", principal_id="operator-1")



    def test_principal_epoch_revocation_is_monotonic_and_invalidates_old_signed_leases(self):
        lease = self.lease(session_id="epoch-session-1", principal_id="epoch-operator")
        self.register(lease)
        self.assertEqual(self.registry.authority_epoch(principal_id="epoch-operator"), 0)
        self.assertEqual(self.registry.revoke_principal(
            principal_id="epoch-operator", reason="security incident"
        ), 1)
        self.assertFalse(self.registry.is_active(session_id="epoch-session-1", principal_id="epoch-operator"))
        stale = self.lease(session_id="epoch-session-2", principal_id="epoch-operator")
        with self.assertRaisesRegex(PermissionError, "stale Principal authority epoch"):
            self.register(stale)
        fresh = RuntimeSessionLease(
            "brahma-runtime-control-plane", "epoch-session-3", "epoch-operator",
            self.now - 5, self.now + 300, authority_epoch=1,
        )
        self.registry.register(fresh, self.private_key.sign(fresh.canonical_bytes()))
        self.assertTrue(self.registry.is_active(session_id="epoch-session-3", principal_id="epoch-operator"))
        self.assertEqual(self.registry.revoke_principal(
            principal_id="epoch-operator", reason="second rotation"
        ), 2)
        self.assertEqual(
            [event["new_epoch"] for event in self.registry.list_principal_authority_events(
                principal_id="epoch-operator"
            )], [1, 2]
        )

    def test_authority_epoch_is_part_of_signed_lease_payload(self):
        lease = self.lease()
        changed = RuntimeSessionLease(
            lease.issuer, lease.session_id, lease.principal_id,
            lease.issued_at, lease.expires_at, authority_epoch=1,
        )
        self.assertNotEqual(lease.canonical_bytes(), changed.canonical_bytes())
        with self.assertRaisesRegex(ValueError, "non-negative integer"):
            RuntimeSessionLease(lease.issuer, "bad", lease.principal_id,
                                lease.issued_at, lease.expires_at, authority_epoch=-1).canonical_bytes()

    def test_failed_principal_revocation_audit_rolls_back_epoch_increment(self):
        self.assertEqual(self.registry.initialize_principal(principal_id="epoch-operator"), 0)
        with sqlite3.connect(self.database) as connection:
            connection.execute("""
                CREATE TRIGGER reject_principal_authority_audit
                BEFORE INSERT ON principal_authority_events BEGIN
                    SELECT RAISE(ABORT, 'simulated principal audit failure');
                END
            """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "simulated principal audit failure"):
            self.registry.revoke_principal(principal_id="epoch-operator", reason="must rollback")
        self.assertEqual(self.registry.authority_epoch(principal_id="epoch-operator"), 0)


    def test_runtime_builder_fails_closed_when_registry_integrity_fails_before_build(self):
        lease = self.lease(session_id="integrity-gate-failure")
        signature = self.private_key.sign(lease.canonical_bytes())
        principal = Principal(lease.principal_id, frozenset({"runtime.execute"}), True)
        with sqlite3.connect(self.database) as connection:
            connection.execute("DROP TABLE runtime_session_events")
        with self.assertRaisesRegex(RuntimeError, "schema is incomplete"):
            RuntimeBuilder().build(
                session_registry=self.registry,
                session_lease=lease,
                session_signature=signature,
                authenticated_principal=principal,
                session_id=lease.session_id,
            )
        self.assertFalse(self.registry.is_active(
            session_id=lease.session_id, principal_id=lease.principal_id
        ))

    def test_runtime_builder_rechecks_integrity_immediately_before_activation(self):
        lease = self.lease(session_id="integrity-gate-pre-activation")
        signature = self.private_key.sign(lease.canonical_bytes())
        principal = Principal(lease.principal_id, frozenset({"runtime.execute"}), True)
        original_check = self.registry.verify_integrity
        calls = {"count": 0}

        def fail_second_check():
            calls["count"] += 1
            if calls["count"] == 2:
                raise RuntimeError("simulated integrity change before activation")
            original_check()

        with patch.object(self.registry, "verify_integrity", side_effect=fail_second_check):
            with self.assertRaisesRegex(RuntimeError, "integrity change before activation"):
                RuntimeBuilder().build(
                    session_registry=self.registry,
                    session_lease=lease,
                    session_signature=signature,
                    authenticated_principal=principal,
                    session_id=lease.session_id,
                )
        self.assertEqual(calls["count"], 2)
        self.assertFalse(self.registry.is_active(
            session_id=lease.session_id, principal_id=lease.principal_id
        ))

    def test_runtime_builder_binds_task_store_and_registers_signed_lease(self):
        lease = self.lease(session_id="runtime-instance-42")
        signature = self.private_key.sign(lease.canonical_bytes())
        principal = Principal(lease.principal_id, frozenset({"runtime.execute"}), True)
        # A mismatched Runtime session ID must be rejected after identity binding.
        with self.assertRaisesRegex(PermissionError, "must match"):
            RuntimeBuilder().build(
                session_registry=self.registry, session_lease=lease,
                session_signature=signature, authenticated_principal=principal,
                session_id="different-runtime-session",
            )
        # The control plane supplies matching Principal and session ID.
        context = RuntimeBuilder().build(
            session_registry=self.registry, session_lease=lease,
            session_signature=signature, authenticated_principal=principal,
            session_id=lease.session_id,
        )
        self.assertTrue(self.registry.is_active(session_id=lease.session_id, principal_id=lease.principal_id))
        self.assertIs(context.session_registry, self.registry)
        self.assertEqual(Path(context.task_state_store.database).resolve(), self.database.resolve())
        self.assertTrue(context.task_state_store.get("not-created") is None)


    def test_runtime_builder_failure_before_completion_does_not_register_lease(self):
        lease = self.lease(session_id="late-build-failure")
        signature = self.private_key.sign(lease.canonical_bytes())
        principal = Principal(lease.principal_id, frozenset({"runtime.execute"}), True)
        with patch.object(
            RuntimeBuilder, "_build_runtime_kernel",
            side_effect=RuntimeError("simulated late Runtime construction failure"),
        ):
            with self.assertRaisesRegex(RuntimeError, "simulated late Runtime"):
                RuntimeBuilder().build(
                    session_registry=self.registry,
                    session_lease=lease,
                    session_signature=signature,
                    authenticated_principal=principal,
                    session_id=lease.session_id,
                )
        self.assertFalse(self.registry.is_active(
            session_id=lease.session_id, principal_id=lease.principal_id
        ))

    def test_lease_issuer_uses_current_principal_epoch_and_bounded_lifetime(self):
        issuer = RuntimeSessionLeaseIssuer(
            issuer="brahma-runtime-control-plane", registry=self.registry,
            signer=self.private_key, clock=lambda: self.now,
            maximum_lifetime_seconds=600,
        )
        lease, signature = issuer.issue(
            session_id="issued-session", principal_id="issued-principal", lifetime_seconds=120,
        )
        self.assertEqual(lease.contract_version, 2)
        self.assertEqual(lease.authority_epoch, 0)
        self.registry.register(lease, signature)
        self.assertTrue(self.registry.is_active(session_id="issued-session", principal_id="issued-principal"))
        self.registry.revoke_principal(principal_id="issued-principal", reason="rotate authority")
        stale_lease, stale_signature = issuer.issue(
            session_id="stale-session", principal_id="issued-principal", lifetime_seconds=120,
        )
        self.assertEqual(stale_lease.authority_epoch, 1)
        self.registry.register(stale_lease, stale_signature)
        with self.assertRaisesRegex(ValueError, "outside the issuer policy"):
            issuer.issue(session_id="too-long", principal_id="issued-principal", lifetime_seconds=601)

    def test_lease_v1_is_rejected_instead_of_silently_migrated(self):
        lease = self.lease()
        legacy = RuntimeSessionLease(
            lease.issuer, lease.session_id, lease.principal_id,
            lease.issued_at, lease.expires_at, authority_epoch=0, contract_version=1,
        )
        with self.assertRaisesRegex(ValueError, "Only Runtime session lease contract version 2"):
            legacy.canonical_bytes()

    def test_runtime_builder_rejects_missing_signed_lease(self):
        with self.assertRaisesRegex(PermissionError, "requires a signed RuntimeSessionLease"):
            RuntimeBuilder().build(session_registry=self.registry)

    def test_runtime_builder_rejects_different_authority_database(self):
        other_database = Path(self.temp.name) / "other-authority.sqlite3"
        with self.assertRaisesRegex(ValueError, "same SQLite database"):
            RuntimeBuilder().build(
                session_registry=self.registry,
                authority_database=other_database,
            )

    def test_runtime_builder_rejects_database_without_trusted_registry(self):
        with self.assertRaisesRegex(ValueError, "require an injected trusted session_registry"):
            RuntimeBuilder().build(authority_database=self.database)

if __name__ == "__main__":
    unittest.main()
