"""Tests for TSA key lifecycle facade and remote PostgreSQL nonce store."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.CORE.IMPLEMENTATION.runtime_checkpoint_freshness import (
    CheckpointTimestampAttestation, RuntimeCheckpointFreshnessVerifier,
    TimestampNonceReplayStore,
)
from ENGINEERING.CORE.IMPLEMENTATION.runtime_tsa_security import (
    PostgreSQLTimestampNonceReplayStore, TimestampAuthorityKey,
    TimestampAuthorityKeyRegistry,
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

    def test_invalid_table_identifier_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "identifier"):
            PostgreSQLTimestampNonceReplayStore(
                connection_factory=Mock(), table_name="x; DROP TABLE users",
            )


if __name__ == "__main__":
    unittest.main()
