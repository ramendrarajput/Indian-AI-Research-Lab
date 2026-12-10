"""Tests for TSA key lifecycle facade and remote PostgreSQL nonce store."""
import os
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from pathlib import Path
from unittest.mock import Mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.CORE.IMPLEMENTATION.runtime_checkpoint_freshness import (
    CheckpointTimestampAttestation, RuntimeCheckpointFreshnessVerifier,
    TimestampNonceReplayStore,
)
from ENGINEERING.CORE.IMPLEMENTATION.runtime_trust_root_chain import TrustRootTransition, TrustRootTransitionChain
from ENGINEERING.CORE.IMPLEMENTATION.runtime_tsa_security import (
    PostgreSQLTimestampNonceReplayStore, TimestampAuthorityKey,
    TimestampAuthorityKeyCompromise, TimestampAuthorityKeyRegistry,
)


def raw_public(key):
    return key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


class TsaSecurityTests(unittest.TestCase):
    def test_tsa_key_registration_rotation_and_revocation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Ed25519PrivateKey.generate()
            tsa1 = Ed25519PrivateKey.generate()
            registry = TimestampAuthorityKeyRegistry(
                database=Path(directory) / "tsa-keys.sqlite3",
                root_public_key=raw_public(root), clock=lambda: 100,
            )
            record = TimestampAuthorityKey(
                "tsa-primary", 1, raw_public(tsa1), 10, 200, "REGISTER", 100,
            )
            registry.register(record=record, root_signature=root.sign(record.to_audit_record().canonical_bytes()))
            self.assertEqual(registry.resolve_public_key(authority_id="tsa-primary", now=100), raw_public(tsa1))
            revoke = TimestampAuthorityKey(
                "tsa-primary", 1, raw_public(tsa1), 10, 200, "REVOKE", 110,
            )
            registry.revoke(record=revoke, root_signature=root.sign(revoke.to_audit_record().canonical_bytes()))
            with self.assertRaisesRegex(ValueError, "revoked"):
                registry.resolve_public_key(authority_id="tsa-primary", now=120)
            tsa2 = Ed25519PrivateKey.generate()
            next_record = TimestampAuthorityKey(
                "tsa-primary", 2, raw_public(tsa2), 120, 300, "REGISTER", 120,
            )
            registry.register(
                record=next_record,
                root_signature=root.sign(next_record.to_audit_record().canonical_bytes()),
            )
            self.assertEqual(registry.resolve_public_key(authority_id="tsa-primary", now=150), raw_public(tsa2))
            registry.verify_integrity()

    def test_real_registry_verifies_historical_attestation_after_key_revocation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Ed25519PrivateKey.generate()
            tsa = Ed25519PrivateKey.generate()
            registry = TimestampAuthorityKeyRegistry(
                database=Path(directory) / "tsa-registry.sqlite3",
                root_public_key=raw_public(root), clock=lambda: 100,
            )
            record = TimestampAuthorityKey(
                "tsa-primary", 1, raw_public(tsa), 100, 500, "REGISTER", 100,
            )
            registry.register(
                record=record,
                root_signature=root.sign(record.to_audit_record().canonical_bytes()),
            )
            nonce_store = TimestampNonceReplayStore(Path(directory) / "nonces.sqlite3")
            verifier = RuntimeCheckpointFreshnessVerifier(
                authority_id="tsa-primary", authority_public_key=None,
                maximum_age_seconds=300, nonce_replay_store=nonce_store,
                authority_key_registry=registry,
            )
            checkpoint_payload = b"checkpoint-payload"
            checkpoint_signature = b"checkpoint-signature"
            digest = verifier.checkpoint_digest(checkpoint_payload, checkpoint_signature)
            historical = CheckpointTimestampAttestation(
                authority_id="tsa-primary", checkpoint_hash=digest,
                timestamp=150, nonce="historical-before-revocation", key_version=1,
            )
            historical_signature = tsa.sign(historical.canonical_bytes())
            revoke = TimestampAuthorityKey(
                "tsa-primary", 1, raw_public(tsa), 100, 500, "REVOKE", 200,
            )
            registry.revoke(
                record=revoke,
                root_signature=root.sign(revoke.to_audit_record().canonical_bytes()),
            )
            verifier.verify(
                checkpoint_payload=checkpoint_payload,
                checkpoint_signature=checkpoint_signature,
                attestation=historical,
                attestation_signature=historical_signature,
                now=250,
            )

    def test_real_registry_rejects_attestation_signed_after_key_revocation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Ed25519PrivateKey.generate()
            tsa = Ed25519PrivateKey.generate()
            registry = TimestampAuthorityKeyRegistry(
                database=Path(directory) / "tsa-registry.sqlite3",
                root_public_key=raw_public(root), clock=lambda: 100,
            )
            record = TimestampAuthorityKey(
                "tsa-primary", 1, raw_public(tsa), 100, 500, "REGISTER", 100,
            )
            registry.register(
                record=record,
                root_signature=root.sign(record.to_audit_record().canonical_bytes()),
            )
            revoke = TimestampAuthorityKey(
                "tsa-primary", 1, raw_public(tsa), 100, 500, "REVOKE", 200,
            )
            registry.revoke(
                record=revoke,
                root_signature=root.sign(revoke.to_audit_record().canonical_bytes()),
            )
            verifier = RuntimeCheckpointFreshnessVerifier(
                authority_id="tsa-primary", authority_public_key=None,
                maximum_age_seconds=300, authority_key_registry=registry,
            )
            payload, checkpoint_signature = b"payload", b"checkpoint-signature"
            record_after_revoke = CheckpointTimestampAttestation(
                authority_id="tsa-primary",
                checkpoint_hash=verifier.checkpoint_digest(payload, checkpoint_signature),
                timestamp=220, nonce="after-revocation", key_version=1,
            )
            with self.assertRaisesRegex(ValueError, "after its key was revoked"):
                verifier.verify(
                    checkpoint_payload=payload,
                    checkpoint_signature=checkpoint_signature,
                    attestation=record_after_revoke,
                    attestation_signature=tsa.sign(record_after_revoke.canonical_bytes()),
                    now=230,
                )




    def test_legacy_schema_v1_compromise_record_survives_schema_migration(self):
        with tempfile.TemporaryDirectory() as directory:
            root, tsa = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
            database = Path(directory) / "tsa-legacy.sqlite3"
            registry = TimestampAuthorityKeyRegistry(
                database=database, root_public_key=raw_public(root),
            )
            key = TimestampAuthorityKey(
                "tsa-primary", 1, raw_public(tsa), 10, 500, "REGISTER", 100,
            )
            registry.register(record=key, root_signature=root.sign(key.to_audit_record().canonical_bytes()))
            legacy_payload = json.dumps({
                "schema_version": 1, "authority_id": "tsa-primary",
                "key_version": 1, "compromised_at": 140,
                "reason_code": "LEGACY_COMPROMISE",
            }, sort_keys=True, separators=(",", ":")).encode("utf-8")
            legacy_signature = root.sign(legacy_payload)
            with sqlite3.connect(database) as connection:
                connection.execute(
                    "INSERT INTO tsa_key_compromise_events "
                    "(authority_id,key_version,compromised_at,reason_code,payload,root_signature) "
                    "VALUES (?,?,?,?,?,?)",
                    ("tsa-primary", 1, 140, "LEGACY_COMPROMISE",
                     legacy_payload, legacy_signature),
                )
            migrated = TimestampAuthorityKeyRegistry(
                database=database, root_public_key=raw_public(root),
            )
            migrated.verify_integrity()
            with self.assertRaisesRegex(ValueError, "quarantined due to compromise"):
                migrated.verify_attestation(
                    authority_id="tsa-primary", version=1, signed_at=120,
                    payload=b"historical", signature=tsa.sign(b"historical"),
                )

    def test_compromise_default_rejects_all_historical_attestations(self):
        with tempfile.TemporaryDirectory() as directory:
            root, tsa = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
            registry = TimestampAuthorityKeyRegistry(
                database=Path(directory) / "tsa.sqlite3",
                root_public_key=raw_public(root), clock=lambda: 100,
            )
            key = TimestampAuthorityKey(
                "tsa-primary", 1, raw_public(tsa), 10, 500, "REGISTER", 100,
            )
            registry.register(record=key, root_signature=root.sign(key.to_audit_record().canonical_bytes()))
            payload = b"attestation"
            signature = tsa.sign(payload)
            record = TimestampAuthorityKeyCompromise(
                "tsa-primary", 1, 140, "PRIVATE_KEY_EXPOSURE",
            )
            registry.compromise(record=record, root_signature=root.sign(record.canonical_bytes()))
            with self.assertRaisesRegex(ValueError, "quarantined due to compromise"):
                registry.verify_attestation(
                    authority_id="tsa-primary", version=1, signed_at=120,
                    payload=payload, signature=signature,
                )
            registry.verify_integrity()

    def test_explicit_historical_preservation_uses_effective_compromise_time(self):
        with tempfile.TemporaryDirectory() as directory:
            root, tsa = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
            registry = TimestampAuthorityKeyRegistry(
                database=Path(directory) / "tsa.sqlite3",
                root_public_key=raw_public(root), clock=lambda: 100,
            )
            key = TimestampAuthorityKey(
                "tsa-primary", 1, raw_public(tsa), 10, 500, "REGISTER", 100,
            )
            registry.register(record=key, root_signature=root.sign(key.to_audit_record().canonical_bytes()))
            payload = b"attestation"
            signature = tsa.sign(payload)
            record = TimestampAuthorityKeyCompromise(
                "tsa-primary", 1, 160, "LATE_DISCOVERY",
                "PRESERVE_PRE_COMPROMISE", 130,
            )
            registry.compromise(record=record, root_signature=root.sign(record.canonical_bytes()))
            registry.verify_attestation(
                authority_id="tsa-primary", version=1, signed_at=120,
                payload=payload, signature=signature,
            )
            with self.assertRaisesRegex(ValueError, "quarantined due to compromise"):
                registry.verify_attestation(
                    authority_id="tsa-primary", version=1, signed_at=140,
                    payload=payload, signature=signature,
                )
            registry.verify_integrity()

    def test_compromise_policy_rejects_effective_time_after_discovery(self):
        invalid = TimestampAuthorityKeyCompromise(
            "tsa-primary", 1, 100, "INVALID_WINDOW",
            "PRESERVE_PRE_COMPROMISE", 101,
        )
        with self.assertRaisesRegex(ValueError, "effective_at"):
            invalid.canonical_bytes()

    def test_root_authorized_compromise_quarantines_key_version(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Ed25519PrivateKey.generate()
            tsa = Ed25519PrivateKey.generate()
            registry = TimestampAuthorityKeyRegistry(
                database=Path(directory) / "tsa-compromise.sqlite3",
                root_public_key=raw_public(root), clock=lambda: 100,
            )
            registered = TimestampAuthorityKey(
                "tsa-primary", 1, raw_public(tsa), 10, 500, "REGISTER", 100,
            )
            registry.register(
                record=registered,
                root_signature=root.sign(registered.to_audit_record().canonical_bytes()),
            )
            payload = b"checkpoint-timestamp-payload"
            signature = tsa.sign(payload)
            registry.verify_attestation(
                authority_id="tsa-primary", version=1, signed_at=120,
                payload=payload, signature=signature,
            )
            compromise = TimestampAuthorityKeyCompromise(
                "tsa-primary", 1, 130, "PRIVATE_KEY_EXPOSURE",
            )
            registry.compromise(
                record=compromise, root_signature=root.sign(compromise.canonical_bytes()),
            )
            with self.assertRaisesRegex(ValueError, "quarantined due to compromise"):
                registry.verify_attestation(
                    authority_id="tsa-primary", version=1, signed_at=120,
                    payload=payload, signature=signature,
                )
            registry.verify_integrity()

    def test_compromise_requires_root_signature_and_known_key(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Ed25519PrivateKey.generate()
            registry = TimestampAuthorityKeyRegistry(
                database=Path(directory) / "tsa-compromise.sqlite3",
                root_public_key=raw_public(root),
            )
            unknown = TimestampAuthorityKeyCompromise(
                "missing-tsa", 1, 150, "SUSPECTED_COMPROMISE",
            )
            with self.assertRaisesRegex(ValueError, "root authorization"):
                registry.compromise(record=unknown, root_signature=b"invalid")
            with self.assertRaisesRegex(ValueError, "unknown TSA key"):
                registry.compromise(
                    record=unknown, root_signature=root.sign(unknown.canonical_bytes()),
                )

    def test_compromise_record_is_immutable_and_integrity_checked(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Ed25519PrivateKey.generate()
            tsa = Ed25519PrivateKey.generate()
            database = Path(directory) / "tsa-compromise.sqlite3"
            registry = TimestampAuthorityKeyRegistry(
                database=database, root_public_key=raw_public(root),
            )
            registered = TimestampAuthorityKey(
                "tsa-primary", 1, raw_public(tsa), 10, 500, "REGISTER", 100,
            )
            registry.register(
                record=registered,
                root_signature=root.sign(registered.to_audit_record().canonical_bytes()),
            )
            compromise = TimestampAuthorityKeyCompromise(
                "tsa-primary", 1, 130, "SUSPECTED_COMPROMISE",
            )
            registry.compromise(
                record=compromise, root_signature=root.sign(compromise.canonical_bytes()),
            )
            with self.assertRaises(Exception):
                with sqlite3.connect(database) as connection:
                    connection.execute(
                        "UPDATE tsa_key_compromise_events SET reason_code='CLEARED' "
                        "WHERE authority_id='tsa-primary'"
                    )
            registry.verify_integrity()

    def test_wrong_action_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Ed25519PrivateKey.generate()
            registry = TimestampAuthorityKeyRegistry(
                database=Path(directory) / "tsa.sqlite3", root_public_key=raw_public(root),
            )
            record = TimestampAuthorityKey("tsa", 1, raw_public(root), 1, 2, "REVOKE", 1)
            with self.assertRaisesRegex(ValueError, "REGISTER"):
                registry.register(record=record, root_signature=b"x")

    def test_remote_store_inserts_nonce_and_commits(self):
        connection = Mock()
        cursor = connection.cursor.return_value
        store = PostgreSQLTimestampNonceReplayStore(
            connection_factory=Mock(return_value=connection),
        )
        connection.reset_mock()
        store.consume(authority_id="tsa", nonce="n-1", consumed_at=123)
        cursor.execute.assert_called_once()
        connection.commit.assert_called_once()
        connection.close.assert_called_once()

    def test_remote_store_uses_atomic_conflict_target_and_rejects_replay(self):
        connection = Mock()
        cursor = connection.cursor.return_value
        cursor.fetchone.return_value = None
        store = PostgreSQLTimestampNonceReplayStore(
            connection_factory=Mock(return_value=connection),
        )
        connection.reset_mock()
        with self.assertRaisesRegex(ValueError, "replay"):
            store.consume(authority_id="tsa", nonce="n-1", consumed_at=123)
        sql = cursor.execute.call_args.args[0]
        self.assertIn("ON CONFLICT (authority_id, nonce) DO NOTHING RETURNING nonce", sql)
        connection.rollback.assert_called_once()
        connection.commit.assert_not_called()
        connection.close.assert_called_once()

    def test_remote_store_propagates_storage_outage(self):
        connection = Mock()
        failure = ConnectionError("database offline")
        connection.cursor.return_value.execute.side_effect = failure
        store = PostgreSQLTimestampNonceReplayStore(
            connection_factory=Mock(return_value=connection),
        )
        with self.assertRaises(ConnectionError):
            store.consume(authority_id="tsa", nonce="n-1", consumed_at=123)
        connection.rollback.assert_called_once()

    @unittest.skipUnless(os.getenv("BRAHMA_TEST_POSTGRES_DSN"), "requires disposable PostgreSQL test database")
    def test_postgresql_concurrent_duplicate_nonce_is_consumed_exactly_once(self):
        try:
            import psycopg
        except ImportError:
            self.skipTest("psycopg is not installed in this test environment")
        dsn = os.environ["BRAHMA_TEST_POSTGRES_DSN"]
        table = "brahma_nonce_test_" + uuid4().hex
        def connect():
            return psycopg.connect(dsn)
        setup = connect()
        try:
            with setup.cursor() as cursor:
                cursor.execute(
                    f"CREATE TABLE {table} (authority_id TEXT NOT NULL, "
                    "nonce TEXT NOT NULL, consumed_at BIGINT NOT NULL, "
                    "PRIMARY KEY(authority_id, nonce))"
                )
            setup.commit()
        finally:
            setup.close()
        try:
            store = PostgreSQLTimestampNonceReplayStore(
                connection_factory=connect, table_name=table,
            )
            def consume(_):
                try:
                    store.consume(authority_id="tsa-primary", nonce="same-nonce", consumed_at=123)
                    return "accepted"
                except ValueError as error:
                    if "replay" in str(error):
                        return "replay"
                    raise
            with ThreadPoolExecutor(max_workers=12) as pool:
                outcomes = list(pool.map(consume, range(24)))
            self.assertEqual(outcomes.count("accepted"), 1)
            self.assertEqual(outcomes.count("replay"), 23)
        finally:
            cleanup = connect()
            try:
                with cleanup.cursor() as cursor:
                    cursor.execute(f"DROP TABLE IF EXISTS {table}")
                cleanup.commit()
            finally:
                cleanup.close()

    def test_remote_store_propagates_missing_conflict_constraint(self):
        connection = Mock()
        failure = RuntimeError("there is no unique constraint matching ON CONFLICT")
        connection.cursor.return_value.execute.side_effect = failure
        store = PostgreSQLTimestampNonceReplayStore(
            connection_factory=Mock(return_value=connection),
        )
        with self.assertRaisesRegex(RuntimeError, "no unique constraint"):
            store.consume(authority_id="tsa", nonce="n-1", consumed_at=123)
        connection.rollback.assert_called_once()
        connection.close.assert_called_once()

    def test_invalid_table_identifier_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "identifier"):
            PostgreSQLTimestampNonceReplayStore(
                connection_factory=Mock(), table_name="x; DROP TABLE users",
            )


    def test_reopen_does_not_repair_missing_tsa_compromise_trigger(self):
        with tempfile.TemporaryDirectory() as directory:
            root, tsa = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
            database = Path(directory) / "tsa-trigger-tamper.sqlite3"
            registry = TimestampAuthorityKeyRegistry(
                database=database, root_public_key=raw_public(root),
            )
            key = TimestampAuthorityKey(
                "tsa-primary", 1, raw_public(tsa), 10, 500, "REGISTER", 100,
            )
            registry.register(
                record=key,
                root_signature=root.sign(key.to_audit_record().canonical_bytes()),
            )
            with sqlite3.connect(database) as connection:
                connection.execute("DROP TRIGGER tsa_key_compromise_no_delete")
            reopened = TimestampAuthorityKeyRegistry(
                database=database, root_public_key=raw_public(root),
            )
            with self.assertRaisesRegex(RuntimeError, "immutability triggers are missing"):
                reopened.verify_integrity()
            with sqlite3.connect(database) as connection:
                triggers = {row[0] for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='trigger'"
                )}
            self.assertNotIn("tsa_key_compromise_no_delete", triggers)



    def test_tsa_registry_uses_rotated_root_for_new_lifecycle_and_compromise_records(self):
        with tempfile.TemporaryDirectory() as directory:
            root1 = Ed25519PrivateKey.generate()
            root2 = Ed25519PrivateKey.generate()
            chain = TrustRootTransitionChain(
                database=Path(directory) / "trust-chain.sqlite3",
                bootstrap_root_public_key=raw_public(root1),
            )
            transition = TrustRootTransition(
                sequence=1,
                previous_root_sha256=chain.root_digest(raw_public(root1)),
                new_root_public_key=raw_public(root2),
                effective_at=200,
                recorded_at=200,
            )
            transition_payload = transition.canonical_bytes()
            chain.append_transition(
                transition=transition,
                old_root_signature=root1.sign(transition_payload),
                new_root_signature=root2.sign(transition_payload),
            )
            resolver = lambda payload, signature, claimed_at: claimed_at
            registry = TimestampAuthorityKeyRegistry(
                database=Path(directory) / "tsa-keys.sqlite3",
                root_public_key=raw_public(root1),
                trust_root_chain=chain,
                root_signature_timestamp_resolver=resolver,
                clock=lambda: 300,
            )
            tsa = Ed25519PrivateKey.generate()
            key = TimestampAuthorityKey(
                "tsa-rotated-root", 1, raw_public(tsa), 250, 600, "REGISTER", 250,
            )
            registry.register(
                record=key,
                root_signature=root2.sign(key.to_audit_record().canonical_bytes()),
            )
            compromise = TimestampAuthorityKeyCompromise(
                "tsa-rotated-root", 1, 300, "TEST_COMPROMISE", "REJECT_ALL", None,
            )
            registry.compromise(
                record=compromise,
                root_signature=root2.sign(compromise.canonical_bytes()),
            )
            registry.verify_integrity()
            with self.assertRaisesRegex(ValueError, "quarantined due to compromise"):
                registry.verify_attestation(
                    authority_id="tsa-rotated-root", version=1,
                    signed_at=275, payload=b"tsa-attestation", signature=tsa.sign(b"tsa-attestation"),
                )

    def test_tsa_registry_rejects_root_signature_from_wrong_transition_epoch(self):
        with tempfile.TemporaryDirectory() as directory:
            root1 = Ed25519PrivateKey.generate()
            root2 = Ed25519PrivateKey.generate()
            chain = TrustRootTransitionChain(
                database=Path(directory) / "trust-chain.sqlite3",
                bootstrap_root_public_key=raw_public(root1),
            )
            transition = TrustRootTransition(
                1, chain.root_digest(raw_public(root1)), raw_public(root2), 200, 200,
            )
            payload = transition.canonical_bytes()
            chain.append_transition(
                transition=transition, old_root_signature=root1.sign(payload),
                new_root_signature=root2.sign(payload),
            )
            registry = TimestampAuthorityKeyRegistry(
                database=Path(directory) / "tsa-keys.sqlite3",
                root_public_key=raw_public(root1), trust_root_chain=chain,
                root_signature_timestamp_resolver=lambda payload, signature, claimed: claimed,
            )
            tsa = Ed25519PrivateKey.generate()
            key = TimestampAuthorityKey(
                "tsa-wrong-epoch", 1, raw_public(tsa), 250, 600, "REGISTER", 250,
            )
            with self.assertRaisesRegex(ValueError, "Trust-root chain signature verification failed"):
                registry.register(
                    record=key,
                    root_signature=root1.sign(key.to_audit_record().canonical_bytes()),
                )



if __name__ == "__main__":
    unittest.main()
