"""Tests for trusted timestamp attestation, freshness and nonce replay protection."""
import tempfile
import unittest
from unittest.mock import Mock
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.CORE.IMPLEMENTATION.runtime_checkpoint_freshness import (
    CheckpointTimestampAttestation, RuntimeCheckpointFreshnessVerifier,
    RuntimeClockHighWaterMark, TimestampNonceReplayStore,
)


def raw_public(key):
    return key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


class CheckpointFreshnessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.tsa = Ed25519PrivateKey.generate()
        self.payload = b"canonical checkpoint payload"
        self.checkpoint_signature = b"checkpoint-signature"
        self.now = 1_800_000_000
        self.nonce_store = TimestampNonceReplayStore(Path(self.temp.name) / "nonce.sqlite3")
        self.verifier = RuntimeCheckpointFreshnessVerifier(
            authority_id="brahma-tsa-primary",
            authority_public_key=raw_public(self.tsa),
            maximum_age_seconds=300,
            maximum_future_skew_seconds=15,
            nonce_replay_store=self.nonce_store,
        )

    def attest(self, timestamp=None, *, payload=None, nonce="test-nonce-001"):
        record = CheckpointTimestampAttestation(
            authority_id="brahma-tsa-primary",
            checkpoint_hash=self.verifier.checkpoint_digest(
                payload if payload is not None else self.payload,
                self.checkpoint_signature,
            ),
            timestamp=self.now if timestamp is None else timestamp,
            nonce=nonce,
        )
        return record, self.tsa.sign(record.canonical_bytes())

    def verify(self, record=None, signature=None, *, now=None, payload=None):
        if record is None:
            record, signature = self.attest()
        self.verifier.verify(
            checkpoint_payload=self.payload if payload is None else payload,
            checkpoint_signature=self.checkpoint_signature,
            attestation=record, attestation_signature=signature,
            now=self.now if now is None else now,
        )

    def test_valid_timestamp_attestation_is_accepted_once(self):
        self.verify()

    def test_replayed_nonce_is_rejected(self):
        record, signature = self.attest()
        self.verify(record, signature)
        with self.assertRaisesRegex(ValueError, "replay"):
            self.verify(record, signature)

    def test_invalid_signature_does_not_consume_nonce(self):
        record, _ = self.attest()
        with self.assertRaisesRegex(ValueError, "signature is invalid"):
            self.verify(record, b"invalid-signature")
        self.verify(record, self.tsa.sign(record.canonical_bytes()))

    def test_distinct_nonces_from_same_authority_are_accepted(self):
        first, first_signature = self.attest(nonce="nonce-a")
        second, second_signature = self.attest(nonce="nonce-b")
        self.verify(first, first_signature)
        self.verify(second, second_signature)

    def test_stale_checkpoint_is_rejected(self):
        record, signature = self.attest(self.now - 301)
        with self.assertRaisesRegex(ValueError, "stale"):
            self.verify(record, signature)

    def test_future_timestamp_beyond_skew_is_rejected(self):
        record, signature = self.attest(self.now + 16)
        with self.assertRaisesRegex(ValueError, "future"):
            self.verify(record, signature)

    def test_wrong_checkpoint_binding_is_rejected(self):
        record, signature = self.attest()
        with self.assertRaisesRegex(ValueError, "not bound"):
            self.verify(record, signature, payload=b"different checkpoint")

    def test_invalid_tsa_signature_is_rejected(self):
        record, _ = self.attest()
        with self.assertRaisesRegex(ValueError, "signature is invalid"):
            self.verify(record, b"not-a-valid-signature")

    def test_untrusted_authority_id_is_rejected(self):
        record, _ = self.attest()
        altered = CheckpointTimestampAttestation(
            authority_id="attacker-tsa",
            checkpoint_hash=record.checkpoint_hash,
            timestamp=record.timestamp, nonce=record.nonce,
        )
        signature = self.tsa.sign(altered.canonical_bytes())
        with self.assertRaisesRegex(ValueError, "authority is not trusted"):
            self.verify(altered, signature)

    def test_registry_resolves_versioned_tsa_attestation_key(self):
        registry = Mock()
        verifier = RuntimeCheckpointFreshnessVerifier(
            authority_id="brahma-tsa-primary",
            authority_public_key=None,
            maximum_age_seconds=300,
            authority_key_registry=registry,
        )
        record, _signature = self.attest(nonce="registry-key-nonce")
        record = CheckpointTimestampAttestation(
            authority_id=record.authority_id,
            checkpoint_hash=record.checkpoint_hash,
            timestamp=record.timestamp,
            nonce=record.nonce,
            key_version=7,
        )
        signature = self.tsa.sign(record.canonical_bytes())
        verifier.verify(
            checkpoint_payload=self.payload,
            checkpoint_signature=self.checkpoint_signature,
            attestation=record,
            attestation_signature=signature,
            now=self.now,
        )
        registry.verify_attestation.assert_called_once_with(
            authority_id="brahma-tsa-primary", version=7,
            signed_at=self.now, payload=record.canonical_bytes(),
            signature=signature,
        )

    def test_clock_high_water_mark_rejects_rollback(self):
        with tempfile.TemporaryDirectory() as directory:
            mark = RuntimeClockHighWaterMark(Path(directory) / "clock.sqlite3")
            mark.observe(1000)
            with self.assertRaisesRegex(RuntimeError, "rollback"):
                mark.observe(999)

    def test_clock_high_water_mark_allows_forward_progress(self):
        with tempfile.TemporaryDirectory() as directory:
            mark = RuntimeClockHighWaterMark(Path(directory) / "clock.sqlite3")
            mark.observe(1000)
            mark.observe(1001)
            mark.observe(1001)


if __name__ == "__main__":
    unittest.main()
