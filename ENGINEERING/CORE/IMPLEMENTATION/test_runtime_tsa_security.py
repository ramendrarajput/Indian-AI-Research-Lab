"""Tests for TSA key lifecycle facade and remote PostgreSQL nonce store."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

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

    def test_remote_store_maps_unique_violation_to_replay(self):
        error = RuntimeError("duplicate")
        error.sqlstate = "23505"
        connection = Mock()
        connection.cursor.return_value.execute.side_effect = error
        store = PostgreSQLTimestampNonceReplayStore(
            connection_factory=Mock(return_value=connection),
        )
        with self.assertRaisesRegex(ValueError, "replay"):
            store.consume(authority_id="tsa", nonce="n-1", consumed_at=123)
        connection.rollback.assert_called_once()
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
