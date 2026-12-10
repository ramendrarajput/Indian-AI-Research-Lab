"""Tests for cross-signed trust-root continuity and tamper detection."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.CORE.IMPLEMENTATION.runtime_trust_root_chain import (
    TrustRootTransition, TrustRootTransitionChain,
)


def raw_public(key):
    return key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


class TrustRootTransitionChainTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "trust-roots.sqlite3"
        self.root1 = Ed25519PrivateKey.generate()
        self.root2 = Ed25519PrivateKey.generate()
        self.root3 = Ed25519PrivateKey.generate()
        self.chain = TrustRootTransitionChain(
            database=self.database, bootstrap_root_public_key=raw_public(self.root1),
        )

    def transition(self, sequence, old_root, new_root, effective, recorded):
        return TrustRootTransition(
            sequence=sequence,
            previous_root_sha256=self.chain.root_digest(raw_public(old_root)),
            new_root_public_key=raw_public(new_root),
            effective_at=effective, recorded_at=recorded,
        )

    def append(self, transition, old_root, new_root):
        payload = transition.canonical_bytes()
        return self.chain.append_transition(
            transition=transition,
            old_root_signature=old_root.sign(payload),
            new_root_signature=new_root.sign(payload),
        )

    def test_bootstrap_root_is_current_without_transitions(self):
        self.assertEqual(self.chain.current_root(), raw_public(self.root1))
        self.chain.verify_integrity()

    def test_cross_signed_transition_updates_current_root(self):
        transition = self.transition(1, self.root1, self.root2, 100, 100)
        digest = self.append(transition, self.root1, self.root2)
        self.assertEqual(len(digest), 64)
        self.assertEqual(self.chain.current_root(), raw_public(self.root2))
        self.chain.verify_integrity()

    def test_transition_chain_supports_multiple_rotations(self):
        first = self.transition(1, self.root1, self.root2, 100, 100)
        self.append(first, self.root1, self.root2)
        second = self.transition(2, self.root2, self.root3, 200, 210)
        self.append(second, self.root2, self.root3)
        self.assertEqual(self.chain.current_root(), raw_public(self.root3))
        self.chain.verify_integrity()

    def test_rejects_old_root_signature_without_new_root_proof_of_possession(self):
        transition = self.transition(1, self.root1, self.root2, 100, 100)
        with self.assertRaisesRegex(ValueError, "cross-signature is invalid"):
            self.chain.append_transition(
                transition=transition,
                old_root_signature=self.root1.sign(transition.canonical_bytes()),
                new_root_signature=self.root3.sign(transition.canonical_bytes()),
            )
        self.assertEqual(self.chain.current_root(), raw_public(self.root1))

    def test_rejects_transition_not_signed_by_current_root(self):
        transition = self.transition(1, self.root1, self.root2, 100, 100)
        with self.assertRaisesRegex(ValueError, "cross-signature is invalid"):
            self.chain.append_transition(
                transition=transition,
                old_root_signature=self.root3.sign(transition.canonical_bytes()),
                new_root_signature=self.root2.sign(transition.canonical_bytes()),
            )

    def test_rejects_sequence_gap_and_stale_predecessor(self):
        gap = self.transition(2, self.root1, self.root2, 100, 100)
        with self.assertRaisesRegex(ValueError, "sequence must be contiguous"):
            self.append(gap, self.root1, self.root2)
        wrong_predecessor = TrustRootTransition(
            1, "0" * 64, raw_public(self.root2), 100, 100,
        )
        with self.assertRaisesRegex(ValueError, "does not extend the current root"):
            self.append(wrong_predecessor, self.root1, self.root2)

    def test_rejects_non_monotonic_transition_times(self):
        first = self.transition(1, self.root1, self.root2, 100, 100)
        self.append(first, self.root1, self.root2)
        second = self.transition(2, self.root2, self.root3, 99, 99)
        with self.assertRaisesRegex(ValueError, "times must be monotonic"):
            self.append(second, self.root2, self.root3)

    def test_existing_database_missing_trigger_fails_closed_on_reopen(self):
        first = self.transition(1, self.root1, self.root2, 100, 100)
        self.append(first, self.root1, self.root2)
        with sqlite3.connect(self.database) as connection:
            connection.execute("DROP TRIGGER trust_root_transitions_no_update")
        reopened = TrustRootTransitionChain(
            database=self.database, bootstrap_root_public_key=raw_public(self.root1),
        )
        with self.assertRaisesRegex(RuntimeError, "immutability triggers are missing"):
            reopened.verify_integrity()
        with sqlite3.connect(self.database) as connection:
            names = {row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            )}
        self.assertNotIn("trust_root_transitions_no_update", names)

    def test_detects_row_tampering_after_trigger_bypass(self):
        first = self.transition(1, self.root1, self.root2, 100, 100)
        self.append(first, self.root1, self.root2)
        with sqlite3.connect(self.database) as connection:
            connection.execute("DROP TRIGGER trust_root_transitions_no_update")
            connection.execute(
                "UPDATE trust_root_transitions SET effective_at=effective_at+1"
            )
        with self.assertRaisesRegex(RuntimeError, "differs from its signed payload"):
            self.chain.verify_integrity()

    def test_rejects_direct_update_and_delete(self):
        first = self.transition(1, self.root1, self.root2, 100, 100)
        self.append(first, self.root1, self.root2)
        with sqlite3.connect(self.database) as connection:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("UPDATE trust_root_transitions SET recorded_at=101")
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("DELETE FROM trust_root_transitions")
        self.chain.verify_integrity()


    def test_historical_root_resolution_obeys_effective_at(self):
        first = self.transition(1, self.root1, self.root2, 100, 100)
        self.append(first, self.root1, self.root2)
        second = self.transition(2, self.root2, self.root3, 200, 210)
        self.append(second, self.root2, self.root3)
        self.assertEqual(self.chain.root_for_timestamp(99), raw_public(self.root1))
        self.assertEqual(self.chain.root_for_timestamp(100), raw_public(self.root2))
        self.assertEqual(self.chain.root_for_timestamp(199), raw_public(self.root2))
        self.assertEqual(self.chain.root_for_timestamp(200), raw_public(self.root3))

    def test_historical_signature_verification_uses_timestamp_root(self):
        first = self.transition(1, self.root1, self.root2, 100, 100)
        self.append(first, self.root1, self.root2)
        payload = b"historical audit record"
        self.chain.verify_signature(
            payload=payload, signature=self.root1.sign(payload), signed_at=99,
        )
        self.chain.verify_signature(
            payload=payload, signature=self.root2.sign(payload), signed_at=100,
        )
        with self.assertRaisesRegex(ValueError, "signature verification failed"):
            self.chain.verify_signature(
                payload=payload, signature=self.root1.sign(payload), signed_at=100,
            )

    def test_historical_root_resolution_rejects_invalid_timestamp(self):
        with self.assertRaisesRegex(ValueError, "timestamp must be an integer"):
            self.chain.root_for_timestamp(True)



    def test_signed_recovery_bundle_round_trip(self):
        first = self.transition(1, self.root1, self.root2, 100, 100)
        self.append(first, self.root1, self.root2)
        bundle = self.chain.export_recovery_bundle(
            signing_key=self.root2, generated_at=150,
        )
        verified = TrustRootTransitionChain.verify_recovery_bundle(
            bundle, pinned_bootstrap_root=raw_public(self.root1),
            expected_min_sequence=1,
        )
        self.assertTrue(verified["valid"])
        self.assertEqual(verified["sequence"], 1)
        self.assertEqual(verified["current_root_public_key"], raw_public(self.root2))

    def test_recovery_bundle_rejects_wrong_pinned_bootstrap_root(self):
        bundle = self.chain.export_recovery_bundle(
            signing_key=self.root1, generated_at=100,
        )
        with self.assertRaisesRegex(ValueError, "does not match pinned root"):
            TrustRootTransitionChain.verify_recovery_bundle(
                bundle, pinned_bootstrap_root=raw_public(self.root2),
            )

    def test_recovery_bundle_rejects_rollback_below_external_minimum_sequence(self):
        first = self.transition(1, self.root1, self.root2, 100, 100)
        self.append(first, self.root1, self.root2)
        bundle = self.chain.export_recovery_bundle(
            signing_key=self.root2, generated_at=150,
        )
        with self.assertRaisesRegex(ValueError, "independently pinned minimum sequence"):
            TrustRootTransitionChain.verify_recovery_bundle(
                bundle, pinned_bootstrap_root=raw_public(self.root1),
                expected_min_sequence=2,
            )

    def test_recovery_bundle_rejects_tampered_transition_signature(self):
        first = self.transition(1, self.root1, self.root2, 100, 100)
        self.append(first, self.root1, self.root2)
        bundle = self.chain.export_recovery_bundle(
            signing_key=self.root2, generated_at=150,
        )
        bundle["transitions"][0]["old_root_signature"] = "AA=="
        with self.assertRaisesRegex(ValueError, "cross-signature is invalid"):
            TrustRootTransitionChain.verify_recovery_bundle(
                bundle, pinned_bootstrap_root=raw_public(self.root1),
            )

    def test_recovery_bundle_rejects_tampered_checkpoint_signature(self):
        bundle = self.chain.export_recovery_bundle(
            signing_key=self.root1, generated_at=100,
        )
        bundle["checkpoint_signature"] = "AA=="
        with self.assertRaisesRegex(ValueError, "checkpoint signature or metadata is invalid"):
            TrustRootTransitionChain.verify_recovery_bundle(
                bundle, pinned_bootstrap_root=raw_public(self.root1),
            )

    def test_recovery_bundle_export_requires_current_root_signer(self):
        first = self.transition(1, self.root1, self.root2, 100, 100)
        self.append(first, self.root1, self.root2)
        with self.assertRaisesRegex(ValueError, "not the current trust root"):
            self.chain.export_recovery_bundle(
                signing_key=self.root1, generated_at=150,
            )



    def test_independent_witness_binds_recovery_bundle(self):
        import base64
        import hashlib
        import json
        witness = Ed25519PrivateKey.generate()
        bundle = self.chain.export_recovery_bundle(
            signing_key=self.root1, generated_at=100,
        )
        digest = hashlib.sha256(json.dumps(
            bundle, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        payload = json.dumps({
            "schema_version": 1, "bundle_sha256": digest,
            "sequence": 0, "witnessed_at": 110, "nonce": "challenge-001",
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")
        record = {
            "bundle_sha256": digest, "sequence": 0, "witnessed_at": 110,
            "signature": base64.b64encode(witness.sign(payload)).decode("ascii"),
            "nonce": "challenge-001",
        }
        result = TrustRootTransitionChain.verify_witnessed_recovery_bundle(
            bundle, pinned_bootstrap_root=raw_public(self.root1),
            witness_public_key=raw_public(witness), witness_record=record,
            expected_nonce="challenge-001",
            expected_nonce="challenge-001",
        )
        self.assertTrue(result["witnessed"])
        self.assertEqual(result["sequence"], 0)

    def test_independent_witness_rejects_bundle_substitution(self):
        import base64
        import hashlib
        import json
        witness = Ed25519PrivateKey.generate()
        bundle = self.chain.export_recovery_bundle(
            signing_key=self.root1, generated_at=100,
        )
        digest = hashlib.sha256(json.dumps(
            bundle, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        payload = json.dumps({
            "schema_version": 1, "bundle_sha256": digest,
            "sequence": 0, "witnessed_at": 110, "nonce": "challenge-001",
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")
        record = {
            "bundle_sha256": digest, "sequence": 0, "witnessed_at": 110,
            "signature": base64.b64encode(witness.sign(payload)).decode("ascii"),
            "nonce": "challenge-001",
        }
        bundle["checkpoint"]["generated_at"] = 101
        with self.assertRaisesRegex(ValueError, "does not bind this recovery bundle"):
            TrustRootTransitionChain.verify_witnessed_recovery_bundle(
                bundle, pinned_bootstrap_root=raw_public(self.root1),
                witness_public_key=raw_public(witness), witness_record=record,
            expected_nonce="challenge-001",
            expected_nonce="challenge-001",
            )

    def test_independent_witness_rejects_invalid_signature(self):
        import base64
        import hashlib
        import json
        witness = Ed25519PrivateKey.generate()
        bundle = self.chain.export_recovery_bundle(
            signing_key=self.root1, generated_at=100,
        )
        digest = hashlib.sha256(json.dumps(
            bundle, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        payload = json.dumps({
            "schema_version": 1, "bundle_sha256": digest,
            "sequence": 0, "witnessed_at": 110, "nonce": "challenge-001",
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")
        record = {
            "bundle_sha256": digest, "sequence": 0, "witnessed_at": 110,
            "signature": base64.b64encode(witness.sign(payload)).decode("ascii"),
            "nonce": "challenge-001",
        }
        with self.assertRaisesRegex(ValueError, "witness signature is invalid"):
            TrustRootTransitionChain.verify_witnessed_recovery_bundle(
                bundle, pinned_bootstrap_root=raw_public(self.root1),
                witness_public_key=raw_public(self.root2), witness_record=record,
                expected_nonce="challenge-001",
            )


    def test_independent_witness_rejects_replayed_challenge(self):
        import base64
        import hashlib
        import json
        witness = Ed25519PrivateKey.generate()
        bundle = self.chain.export_recovery_bundle(
            signing_key=self.root1, generated_at=100,
        )
        digest = hashlib.sha256(json.dumps(
            bundle, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        payload = json.dumps({
            "schema_version": 1, "bundle_sha256": digest,
            "sequence": 0, "witnessed_at": 110, "nonce": "old-challenge",
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")
        record = {
            "bundle_sha256": digest, "sequence": 0, "witnessed_at": 110,
            "nonce": "old-challenge",
            "signature": base64.b64encode(witness.sign(payload)).decode("ascii"),
        }
        with self.assertRaisesRegex(ValueError, "challenge does not match"):
            TrustRootTransitionChain.verify_witnessed_recovery_bundle(
                bundle, pinned_bootstrap_root=raw_public(self.root1),
                witness_public_key=raw_public(witness), witness_record=record,
                expected_nonce="new-challenge",
            )


if __name__ == "__main__":
    unittest.main()
