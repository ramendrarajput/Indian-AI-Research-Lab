"""Regression tests for root-authorized audit signing key lifecycle."""
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.CORE.IMPLEMENTATION.runtime_session_registry import RuntimeAuditCheckpoint
from ENGINEERING.CORE.IMPLEMENTATION.runtime_trust_root_chain import TrustRootTransition, TrustRootTransitionChain
from ENGINEERING.CORE.IMPLEMENTATION.runtime_audit_key_registry import (
    AuditSigningKeyRecord, AuditSigningKeyRegistry,
)


def raw_public(key):
    return key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


class AuditSigningKeyRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Ed25519PrivateKey.generate()
        self.signing = Ed25519PrivateKey.generate()
        self.now = 1_800_000_000
        self.registry = AuditSigningKeyRegistry(
            database=Path(self.temp.name) / "audit-keys.sqlite3",
            root_public_key=raw_public(self.root),
            clock=lambda: self.now,
        )

    def record(self, version, action, key, *, recorded_at=None):
        return AuditSigningKeyRecord(
            key_id="brahma-audit-primary", version=version,
            public_key=raw_public(key), valid_from=self.now - 10,
            valid_until=self.now + 3600, action=action,
            recorded_at=self.now if recorded_at is None else recorded_at,
        )

    def test_register_resolve_and_revoke_key(self):
        record = self.record(1, "REGISTER", self.signing)
        self.registry.register_key(record=record, root_signature=self.root.sign(record.canonical_bytes()))
        self.assertEqual(
            self.registry.resolve_public_key(key_id=record.key_id, now=self.now),
            raw_public(self.signing),
        )
        revoke = self.record(1, "REVOKE", self.signing, recorded_at=self.now + 1)
        self.registry.revoke_key(record=revoke, root_signature=self.root.sign(revoke.canonical_bytes()))
        with self.assertRaisesRegex(ValueError, "revoked"):
            self.registry.resolve_public_key(key_id=record.key_id, now=self.now)

    def test_rotation_requires_revocation_and_increments_version(self):
        first = self.record(1, "REGISTER", self.signing)
        self.registry.register_key(record=first, root_signature=self.root.sign(first.canonical_bytes()))
        replacement_key = Ed25519PrivateKey.generate()
        second_without_revoke = self.record(2, "REGISTER", replacement_key)
        with self.assertRaisesRegex(ValueError, "must be revoked"):
            self.registry.register_key(
                record=second_without_revoke,
                root_signature=self.root.sign(second_without_revoke.canonical_bytes()),
            )
        revoke = self.record(1, "REVOKE", self.signing, recorded_at=self.now + 1)
        self.registry.revoke_key(record=revoke, root_signature=self.root.sign(revoke.canonical_bytes()))
        second = self.record(2, "REGISTER", replacement_key, recorded_at=self.now + 2)
        self.registry.register_key(record=second, root_signature=self.root.sign(second.canonical_bytes()))
        self.assertEqual(
            self.registry.resolve_public_key(key_id=second.key_id, now=self.now),
            raw_public(replacement_key),
        )
        self.registry.verify_integrity()


    def test_revocation_recorded_before_registration_is_rejected(self):
        record = self.record(1, "REGISTER", self.signing)
        self.registry.register_key(record=record, root_signature=self.root.sign(record.canonical_bytes()))
        retroactive = self.record(1, "REVOKE", self.signing, recorded_at=self.now - 1)
        with self.assertRaisesRegex(ValueError, "timestamps must be monotonic"):
            self.registry.revoke_key(
                record=retroactive,
                root_signature=self.root.sign(retroactive.canonical_bytes()),
            )

    def test_rotation_event_cannot_predate_prior_revocation(self):
        first = self.record(1, "REGISTER", self.signing)
        self.registry.register_key(record=first, root_signature=self.root.sign(first.canonical_bytes()))
        revoke = self.record(1, "REVOKE", self.signing, recorded_at=self.now + 10)
        self.registry.revoke_key(record=revoke, root_signature=self.root.sign(revoke.canonical_bytes()))
        replacement = Ed25519PrivateKey.generate()
        retroactive = self.record(2, "REGISTER", replacement, recorded_at=self.now + 9)
        with self.assertRaisesRegex(ValueError, "timestamps must be monotonic"):
            self.registry.register_key(
                record=retroactive,
                root_signature=self.root.sign(retroactive.canonical_bytes()),
            )

    def test_invalid_root_signature_is_rejected(self):
        record = self.record(1, "REGISTER", self.signing)
        other_root = Ed25519PrivateKey.generate()
        with self.assertRaisesRegex(ValueError, "root authorization"):
            self.registry.register_key(record=record, root_signature=other_root.sign(record.canonical_bytes()))

    def test_expired_key_is_not_resolved(self):
        record = AuditSigningKeyRecord(
            key_id="expired-key", version=1, public_key=raw_public(self.signing),
            valid_from=self.now - 100, valid_until=self.now - 1,
            action="REGISTER", recorded_at=self.now - 100,
        )
        self.registry.register_key(record=record, root_signature=self.root.sign(record.canonical_bytes()))
        with self.assertRaisesRegex(ValueError, "validity window"):
            self.registry.resolve_public_key(key_id="expired-key", now=self.now)

    def test_checkpoint_signature_verifies_against_registered_key_version(self):
        record = self.record(1, "REGISTER", self.signing)
        self.registry.register_key(record=record, root_signature=self.root.sign(record.canonical_bytes()))
        unsigned = RuntimeAuditCheckpoint(
            chain_id=0, chain_hash="0" * 64, event_count=0,
            created_at=self.now, signature=b"", signing_key_id=record.key_id,
            signing_key_version=record.version,
        )
        signature = self.signing.sign(unsigned.canonical_bytes())
        self.registry.verify_checkpoint_signature(
            key_id=record.key_id, version=record.version, signed_at=self.now,
            payload=unsigned.canonical_bytes(), signature=signature,
        )

    def test_historical_checkpoint_remains_verifiable_after_later_revocation(self):
        record = self.record(1, "REGISTER", self.signing)
        self.registry.register_key(record=record, root_signature=self.root.sign(record.canonical_bytes()))
        unsigned = RuntimeAuditCheckpoint(
            chain_id=0, chain_hash="0" * 64, event_count=0,
            created_at=self.now, signature=b"", signing_key_id=record.key_id,
            signing_key_version=record.version,
        )
        signature = self.signing.sign(unsigned.canonical_bytes())
        revoke = self.record(1, "REVOKE", self.signing, recorded_at=self.now + 10)
        self.registry.revoke_key(record=revoke, root_signature=self.root.sign(revoke.canonical_bytes()))
        self.registry.verify_checkpoint_signature(
            key_id=record.key_id, version=record.version, signed_at=self.now,
            payload=unsigned.canonical_bytes(), signature=signature,
        )

    def test_checkpoint_signed_after_revocation_is_rejected(self):
        record = self.record(1, "REGISTER", self.signing)
        self.registry.register_key(record=record, root_signature=self.root.sign(record.canonical_bytes()))
        revoke = self.record(1, "REVOKE", self.signing, recorded_at=self.now + 10)
        self.registry.revoke_key(record=revoke, root_signature=self.root.sign(revoke.canonical_bytes()))
        unsigned = RuntimeAuditCheckpoint(
            chain_id=0, chain_hash="0" * 64, event_count=0,
            created_at=self.now + 11, signature=b"", signing_key_id=record.key_id,
            signing_key_version=record.version,
        )
        signature = self.signing.sign(unsigned.canonical_bytes())
        with self.assertRaisesRegex(ValueError, "after its key was revoked"):
            self.registry.verify_checkpoint_signature(
                key_id=record.key_id, version=record.version, signed_at=self.now + 11,
                payload=unsigned.canonical_bytes(), signature=signature,
            )

    def test_key_registry_detects_signed_row_column_tampering(self):
        record = self.record(1, "REGISTER", self.signing)
        self.registry.register_key(record=record, root_signature=self.root.sign(record.canonical_bytes()))
        import sqlite3
        with sqlite3.connect(self.registry._database) as connection:
            connection.execute("DROP TRIGGER audit_signing_key_events_no_update")
            connection.execute("UPDATE audit_signing_key_events SET valid_until=valid_until+1")
        with self.assertRaisesRegex(RuntimeError, "does not match its root-signed record"):
            self.registry.verify_integrity()

    def test_key_history_rejects_update_and_delete(self):
        record = self.record(1, "REGISTER", self.signing)
        self.registry.register_key(record=record, root_signature=self.root.sign(record.canonical_bytes()))
        import sqlite3
        with sqlite3.connect(self.registry._database) as connection:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("DELETE FROM audit_signing_key_events")
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("UPDATE audit_signing_key_events SET action='REVOKE'")
        self.registry.verify_integrity()


    def test_reopen_does_not_repair_missing_immutability_trigger(self):
        import sqlite3
        record = self.record(1, "REGISTER", self.signing)
        self.registry.register_key(
            record=record, root_signature=self.root.sign(record.canonical_bytes()),
        )
        with sqlite3.connect(self.registry._database) as connection:
            connection.execute("DROP TRIGGER audit_signing_key_events_no_update")
        reopened = AuditSigningKeyRegistry(
            database=self.registry._database,
            root_public_key=raw_public(self.root),
            clock=lambda: self.now,
        )
        with self.assertRaisesRegex(RuntimeError, "immutability triggers are missing"):
            reopened.verify_integrity()
        with sqlite3.connect(self.registry._database) as connection:
            triggers = {row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            )}
        self.assertNotIn("audit_signing_key_events_no_update", triggers)



    def test_registry_verifies_root_authorization_through_rotated_trust_chain(self):
        next_root = Ed25519PrivateKey.generate()
        chain = TrustRootTransitionChain(
            database=Path(self.temp.name) / "trust-chain.sqlite3",
            bootstrap_root_public_key=raw_public(self.root),
        )
        transition = TrustRootTransition(
            sequence=1,
            previous_root_sha256=chain.root_digest(raw_public(self.root)),
            new_root_public_key=raw_public(next_root),
            effective_at=self.now + 100,
            recorded_at=self.now + 100,
        )
        payload = transition.canonical_bytes()
        chain.append_transition(
            transition=transition,
            old_root_signature=self.root.sign(payload),
            new_root_signature=next_root.sign(payload),
        )
        registry = AuditSigningKeyRegistry(
            database=Path(self.temp.name) / "rotated-audit-keys.sqlite3",
            root_public_key=raw_public(self.root),
            clock=lambda: self.now + 200,
            trust_root_chain=chain,
            # Production must replace this test resolver with TSA-backed
            # evidence binding payload and signature to an independently trusted time.
            root_signature_timestamp_resolver=lambda signed_payload, signature, claimed: claimed,
        )
        record = AuditSigningKeyRecord(
            key_id="rotated-root-audit-key", version=1,
            public_key=raw_public(self.signing),
            valid_from=self.now + 100, valid_until=self.now + 3600,
            action="REGISTER", recorded_at=self.now + 200,
        )
        registry.register_key(
            record=record, root_signature=next_root.sign(record.canonical_bytes()),
        )
        registry.verify_integrity()
        with self.assertRaisesRegex(ValueError, "signature verification failed"):
            registry._verify_root(
                record.canonical_bytes(), self.root.sign(record.canonical_bytes()),
                record.recorded_at,
            )

    def test_registry_rejects_trust_chain_bootstrap_mismatch(self):
        chain = TrustRootTransitionChain(
            database=Path(self.temp.name) / "mismatched-chain.sqlite3",
            bootstrap_root_public_key=raw_public(self.root),
        )
        other_root = Ed25519PrivateKey.generate()
        with self.assertRaisesRegex(ValueError, "bootstrap root does not match"):
            AuditSigningKeyRegistry(
                database=Path(self.temp.name) / "mismatch-audit.sqlite3",
                root_public_key=raw_public(other_root),
                trust_root_chain=chain,
                root_signature_timestamp_resolver=lambda payload, signature, claimed: claimed,
            )



if __name__ == "__main__":
    unittest.main()
