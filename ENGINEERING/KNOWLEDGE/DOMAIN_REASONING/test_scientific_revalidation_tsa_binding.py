"""Tests for TSA binding around signed external scientific anchors."""
import base64
import hashlib
import json
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.CORE.IMPLEMENTATION.runtime_checkpoint_freshness import CheckpointTimestampAttestation
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_revalidation_tsa_binding import (
    TsaBoundExternalAnchorAdapter,
)


class FakeVerifier:
    def __init__(self):
        self.calls = []
    def verify(self, **kwargs):
        self.calls.append(kwargs)
        if kwargs["attestation"].nonce == "replayed":
            raise ValueError("Timestamp attestation nonce replay detected.")


class TsaBindingTests(unittest.TestCase):
    def setUp(self):
        self.remote = {}
        self.verifier = FakeVerifier()
        self.private = Ed25519PrivateKey.generate()
        self.record = {
            "anchor_key": "job:1",
            "event_sequence": 1,
            "record_version": 1,
        }
        digest = hashlib.sha256(json.dumps(
            self.record, sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest()
        self.record["record_sha256"] = digest
        unsigned = {**self.record, "signature_algorithm": "Ed25519", "key_id": "signer-1"}
        self.record.update({
            "signature_algorithm": "Ed25519",
            "key_id": "signer-1",
            "signature": base64.b64encode(self.private.sign(json.dumps(
                unsigned, sort_keys=True, separators=(",", ":"),
            ).encode())).decode(),
        })

    def adapter(self, nonce="nonce-1"):
        def provider(checkpoint):
            payload = checkpoint.canonical_bytes()
            digest = hashlib.sha256(payload + checkpoint.signature).hexdigest()
            attestation = CheckpointTimestampAttestation(
                "tsa-primary", digest, 100, nonce, 1, 1,
            )
            return attestation, b"t" * 64
        return TsaBoundExternalAnchorAdapter(
            anchor_writer=lambda record: self.remote.update({record["anchor_key"]: dict(record)}) or {
                "anchor_id": record["anchor_key"], "record_sha256": record["record_sha256"],
            },
            anchor_reader=lambda key: self.remote.get(key),
            timestamp_provider=provider,
            freshness_verifier=self.verifier,
            clock=lambda: 105,
        )

    def test_write_attaches_timestamp_and_read_verifies_before_return(self):
        adapter = self.adapter()
        receipt = adapter.write(self.record)
        self.assertEqual(receipt["anchor_id"], "job:1")
        self.assertIn("tsa_attestation", self.remote["job:1"])
        verified = adapter.read("job:1")
        self.assertNotIn("tsa_attestation", verified)
        self.assertEqual(len(self.verifier.calls), 1)
        self.assertEqual(self.verifier.calls[0]["now"], 105)

    def test_missing_tsa_attestation_fails_closed(self):
        self.remote["job:1"] = dict(self.record)
        with self.assertRaisesRegex(ValueError, "missing its TSA"):
            self.adapter().read("job:1")

    def test_replay_rejection_propagates(self):
        self.adapter("replayed").write(self.record)
        with self.assertRaisesRegex(ValueError, "replay"):
            self.adapter("replayed").read("job:1")


if __name__ == "__main__":
    unittest.main()
