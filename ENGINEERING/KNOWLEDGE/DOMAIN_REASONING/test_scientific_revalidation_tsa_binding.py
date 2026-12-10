"""Tests for TSA binding around signed external scientific anchors."""
import base64
import hashlib
import json
import unittest
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.CORE.IMPLEMENTATION.runtime_checkpoint_freshness import (
    CheckpointTimestampAttestation, RuntimeCheckpointFreshnessVerifier,
    TimestampNonceReplayStore,
)
from ENGINEERING.CORE.IMPLEMENTATION.runtime_tsa_security import (
    TimestampAuthorityKey, TimestampAuthorityKeyCompromise,
    TimestampAuthorityKeyRegistry,
)
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_revalidation_tsa_binding import (
    TsaBoundExternalAnchorAdapter,
)


class TsaBindingTests(unittest.TestCase):
    def setUp(self):
        self.remote = {}
        self.private = Ed25519PrivateKey.generate()
        self.tsa_private = Ed25519PrivateKey.generate()
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        tsa_public = self.tsa_private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        self.nonce_store = TimestampNonceReplayStore(
            Path(self.tempdir.name) / "nonce.sqlite3",
        )
        self.verifier = RuntimeCheckpointFreshnessVerifier(
            authority_id="tsa-primary", authority_public_key=tsa_public,
            maximum_age_seconds=20, nonce_replay_store=self.nonce_store,
        )
        self.record = {
            "anchor_key": "job:1",
            "event_sequence": 1,
            "record_version": 1,
        }
        digest = hashlib.sha256(json.dumps(
            self.record, sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest()
        self.record["record_sha256"] = digest
        self.record.update({
            "signature_algorithm": "Ed25519",
            "key_id": "signer-1",
            "signature": base64.b64encode(self.private.sign(json.dumps(
                self.record, sort_keys=True, separators=(",", ":"),
            ).encode())).decode(),
        })

    def adapter(self, nonce="nonce-1"):
        def provider(checkpoint):
            payload = checkpoint.canonical_bytes()
            digest = hashlib.sha256(payload + checkpoint.signature).hexdigest()
            attestation = CheckpointTimestampAttestation(
                "tsa-primary", digest, 100, nonce, 1, 1,
            )
            return attestation, self.tsa_private.sign(attestation.canonical_bytes())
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
        self.assertEqual(verified["record_sha256"], self.record["record_sha256"])

    def test_missing_tsa_attestation_fails_closed(self):
        self.remote["job:1"] = dict(self.record)
        with self.assertRaisesRegex(ValueError, "missing its TSA"):
            self.adapter().read("job:1")

    def test_replay_rejection_propagates(self):
        adapter = self.adapter("replayed")
        adapter.write(self.record)
        adapter.read("job:1")
        with self.assertRaisesRegex(ValueError, "replay"):
            adapter.read("job:1")

    def test_wrong_checkpoint_imprint_is_rejected(self):
        adapter = self.adapter()
        adapter.write(self.record)
        stored = self.remote["job:1"]["tsa_attestation"]
        stored["checkpoint_hash"] = "0" * 64
        attestation = CheckpointTimestampAttestation(
            stored["authority_id"], stored["checkpoint_hash"],
            stored["timestamp"], stored["nonce"], stored["policy_version"],
            stored["key_version"],
        )
        stored["signature"] = base64.b64encode(
            self.tsa_private.sign(attestation.canonical_bytes())
        ).decode("ascii")
        with self.assertRaisesRegex(ValueError, "not bound to this checkpoint"):
            adapter.read("job:1")

    def test_stale_tsa_timestamp_is_rejected(self):
        adapter = self.adapter()
        adapter.write(self.record)
        stored = self.remote["job:1"]["tsa_attestation"]
        stale = CheckpointTimestampAttestation(
            stored["authority_id"], stored["checkpoint_hash"],
            50, stored["nonce"], stored["policy_version"], stored["key_version"],
        )
        stored["timestamp"] = 50
        stored["signature"] = base64.b64encode(
            self.tsa_private.sign(stale.canonical_bytes())
        ).decode("ascii")
        with self.assertRaisesRegex(ValueError, "stale"):
            adapter.read("job:1")


    def test_real_queue_publish_and_verify_uses_both_signature_layers(self):
        from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_revalidation_queue import (
            SQLiteScientificRevalidationQueue,
        )

        queue = SQLiteScientificRevalidationQueue(
            Path(self.tempdir.name) / "queue.db",
            authorizer=lambda **request: True,
            principal_id="test:tsa-integration",
        )
        queued = queue.enqueue_plan(
            {
                "execution_started": False,
                "revalidation_plan": [{
                    "model_id": "model-integration",
                    "priority": 0,
                    "execution_authorized": False,
                    "revalidation_required": True,
                }],
            },
            idempotency_key="tsa-e2e-integration",
        )
        job_id = queued["jobs"][0]["job_id"]
        adapter = self.adapter(nonce="queue-integration-nonce")
        published = queue.publish_signed_external_integrity_anchor(
            job_id=job_id,
            key_id="publisher-key-1",
            signing_key=self.private,
            anchor_writer=adapter.write,
        )
        sequence = published["record"]["event_sequence"]
        public_bytes = self.private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )

        verified = queue.verify_signed_external_integrity_anchor(
            job_id=job_id,
            event_sequence=sequence,
            anchor_reader=adapter.read,
            public_key_resolver=lambda key_id: (
                public_bytes if key_id == "publisher-key-1"
                else (_ for _ in ()).throw(KeyError(key_id))
            ),
        )

        self.assertTrue(verified["valid"])
        self.assertEqual(verified["key_id"], "publisher-key-1")
        self.assertEqual(
            verified["record_sha256"],
            published["record"]["record_sha256"],
        )
        self.assertIn(
            "tsa_attestation",
            self.remote[published["record"]["anchor_key"]],
        )


    def test_real_queue_rejects_tampered_tsa_attestation(self):
        from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_revalidation_queue import (
            SQLiteScientificRevalidationQueue,
        )

        queue = SQLiteScientificRevalidationQueue(
            Path(self.tempdir.name) / "tamper-queue.db",
            authorizer=lambda **request: True,
            principal_id="test:tsa-tamper",
        )
        queued = queue.enqueue_plan(
            {
                "execution_started": False,
                "revalidation_plan": [{
                    "model_id": "model-tamper",
                    "priority": 0,
                    "execution_authorized": False,
                    "revalidation_required": True,
                }],
            },
            idempotency_key="tsa-e2e-tamper",
        )
        job_id = queued["jobs"][0]["job_id"]
        adapter = self.adapter(nonce="tamper-unique-nonce")
        published = queue.publish_signed_external_integrity_anchor(
            job_id=job_id,
            key_id="publisher-key-2",
            signing_key=self.private,
            anchor_writer=adapter.write,
        )
        sequence = published["record"]["event_sequence"]
        anchor_key = published["record"]["anchor_key"]
        self.remote[anchor_key]["tsa_attestation"]["signature"] = base64.b64encode(
            b"\x00" * 64
        ).decode("ascii")
        public_bytes = self.private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )

        with self.assertRaisesRegex(ValueError, "signature is invalid"):
            queue.verify_signed_external_integrity_anchor(
                job_id=job_id,
                event_sequence=sequence,
                anchor_reader=adapter.read,
                public_key_resolver=lambda _: public_bytes,
            )


    def _versioned_registry_verifier(self, tsa_key, *, maximum_age=100):
        root = Ed25519PrivateKey.generate()
        registry = TimestampAuthorityKeyRegistry(
            database=Path(self.tempdir.name) / "versioned-tsa.sqlite3",
            root_public_key=root.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            ),
            clock=lambda: 90,
        )
        registered = TimestampAuthorityKey(
            "tsa-primary", 1,
            tsa_key.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            ),
            90, 500, "REGISTER", 90,
        )
        registry.register(
            record=registered,
            root_signature=root.sign(registered.to_audit_record().canonical_bytes()),
        )
        verifier = RuntimeCheckpointFreshnessVerifier(
            authority_id="tsa-primary", authority_public_key=None,
            maximum_age_seconds=maximum_age,
            nonce_replay_store=self.nonce_store,
            authority_key_registry=registry,
        )
        return root, registry, verifier

    def test_adapter_accepts_historical_tsa_attestation_after_routine_rotation(self):
        old_tsa = Ed25519PrivateKey.generate()
        root, registry, verifier = self._versioned_registry_verifier(old_tsa)
        adapter = self.adapter(nonce="rotation-historical")
        adapter._verifier = verifier
        adapter._clock = lambda: 150
        original_provider = adapter._provider

        def versioned_provider(checkpoint):
            payload = checkpoint.canonical_bytes()
            digest = hashlib.sha256(payload + checkpoint.signature).hexdigest()
            attestation = CheckpointTimestampAttestation(
                "tsa-primary", digest, 100, "rotation-historical", 1, 1,
            )
            return attestation, old_tsa.sign(attestation.canonical_bytes())

        adapter._provider = versioned_provider
        adapter.write(self.record)
        revoked = TimestampAuthorityKey(
            "tsa-primary", 1,
            old_tsa.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            ),
            90, 500, "REVOKE", 120,
        )
        registry.revoke(
            record=revoked,
            root_signature=root.sign(revoked.to_audit_record().canonical_bytes()),
        )
        adapter.read("job:1")
        registry.verify_integrity()

    def test_adapter_rejects_historical_attestation_after_reject_all_compromise(self):
        tsa = Ed25519PrivateKey.generate()
        root, registry, verifier = self._versioned_registry_verifier(tsa)
        adapter = self.adapter(nonce="compromise-reject-all")
        adapter._verifier = verifier
        adapter._clock = lambda: 150

        def provider(checkpoint):
            digest = hashlib.sha256(
                checkpoint.canonical_bytes() + checkpoint.signature
            ).hexdigest()
            attestation = CheckpointTimestampAttestation(
                "tsa-primary", digest, 100, "compromise-reject-all", 1, 1,
            )
            return attestation, tsa.sign(attestation.canonical_bytes())

        adapter._provider = provider
        adapter.write(self.record)
        compromise = TimestampAuthorityKeyCompromise(
            "tsa-primary", 1, 120, "KEY_COMPROMISE", "REJECT_ALL", None,
        )
        registry.compromise(
            record=compromise,
            root_signature=root.sign(compromise.canonical_bytes()),
        )
        with self.assertRaisesRegex(ValueError, "quarantined due to compromise"):
            adapter.read("job:1")
        registry.verify_integrity()

    def test_adapter_preserves_only_pre_effective_time_compromise_attestations(self):
        tsa = Ed25519PrivateKey.generate()
        root, registry, verifier = self._versioned_registry_verifier(tsa)
        adapter = self.adapter(nonce="compromise-preserve")
        adapter._verifier = verifier
        adapter._clock = lambda: 150

        def provider(checkpoint):
            digest = hashlib.sha256(
                checkpoint.canonical_bytes() + checkpoint.signature
            ).hexdigest()
            attestation = CheckpointTimestampAttestation(
                "tsa-primary", digest, 100, "compromise-preserve", 1, 1,
            )
            return attestation, tsa.sign(attestation.canonical_bytes())

        adapter._provider = provider
        adapter.write(self.record)
        compromise = TimestampAuthorityKeyCompromise(
            "tsa-primary", 1, 120, "LATE_DISCOVERY",
            "PRESERVE_PRE_COMPROMISE", 110,
        )
        registry.compromise(
            record=compromise,
            root_signature=root.sign(compromise.canonical_bytes()),
        )
        adapter.read("job:1")
        registry.verify_integrity()
        # A fresh attestation after effective_at must be rejected by policy.
        self.remote["job:1"]["tsa_attestation"]["nonce"] = "compromise-preserve-after-effective"
        changed = CheckpointTimestampAttestation(
            "tsa-primary",
            self.remote["job:1"]["tsa_attestation"]["checkpoint_hash"],
            115, "compromise-preserve-after-effective", 1, 1,
        )
        self.remote["job:1"]["tsa_attestation"]["timestamp"] = 115
        self.remote["job:1"]["tsa_attestation"]["signature"] = base64.b64encode(
            tsa.sign(changed.canonical_bytes())
        ).decode("ascii")
        changed = CheckpointTimestampAttestation(
            "tsa-primary",
            self.remote["job:1"]["tsa_attestation"]["checkpoint_hash"],
            115, "compromise-preserve-after-effective", 1, 1,
        )
        self.remote["job:1"]["tsa_attestation"]["nonce"] = changed.nonce
        self.remote["job:1"]["tsa_attestation"]["signature"] = base64.b64encode(
            tsa.sign(changed.canonical_bytes())
        ).decode("ascii")
        with self.assertRaisesRegex(ValueError, "quarantined due to compromise"):
            adapter.read("job:1")


if __name__ == "__main__":
    unittest.main()
