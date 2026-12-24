"""Tests for cryptographically bound recovery evidence and approvals."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.AGENTS.ORCHESTRATION.recovery_attestation import RecoveryAttestationVerifier


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def public_bytes(private):
    return private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


class RecoveryAttestationTests(unittest.TestCase):
    def setUp(self):
        self.evidence_key = Ed25519PrivateKey.generate()
        self.operator_a = Ed25519PrivateKey.generate()
        self.operator_b = Ed25519PrivateKey.generate()
        self.body = b"external-ledger: transaction tx-991 committed"
        self.digest = hashlib.sha256(self.body).hexdigest()
        evidence = {
            "evidence_ref": "evidence:tx-991", "issuer_key_id": "ledger-issuer-v1",
            "task_id": "task-7", "attempt": 3, "outcome": "SUCCEEDED",
            "content_sha256": self.digest, "issued_at": 100,
        }
        self.evidence = dict(evidence, signature=self.evidence_key.sign(canonical(evidence)))
        approval = {
            "approval_ref": "approval:task-7:3", "task_id": "task-7", "attempt": 3,
            "idempotency_key": "msg-7", "outcome": "SUCCEEDED",
            "evidence_ref": "evidence:tx-991", "evidence_digest": self.digest,
            "issued_at": 110, "expires_at": 300,
        }
        self.approval_body = approval
        self.approval = dict(approval, signatures=[
            {"principal_id": "operator-a", "key_id": "operator-a-v1",
             "signature": self.operator_a.sign(canonical(approval))}
        ])
        self.verifier = RecoveryAttestationVerifier(
            evidence_issuer_keys={"ledger-issuer-v1": public_bytes(self.evidence_key)},
            operator_keys={"operator-a-v1": public_bytes(self.operator_a),
                           "operator-b-v1": public_bytes(self.operator_b)},
        )

    def verify(self, **overrides):
        args = dict(
            task_id="task-7", attempt=3, idempotency_key="msg-7", outcome="SUCCEEDED",
            evidence_ref="evidence:tx-991", evidence_record=self.evidence,
            evidence_bytes=self.body, approval_ref="approval:task-7:3",
            approval_record=self.approval, now=200,
        )
        args.update(overrides)
        return self.verifier.verify(**args)

    def test_controller_backed_verification_observes_revoked_evidence_key(self):
        from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import (
            AuthenticatedRevocationController, RevocationSnapshot,
        )
        with tempfile.TemporaryDirectory() as directory:
            now = 200
            controller = AuthenticatedRevocationController(
                issuer="brahma-security-control-plane",
                verification_key=b"R" * 32,
                checkpoint_database=Path(directory) / "revocations.db",
                clock=lambda: now,
            )
            snapshot = RevocationSnapshot(
                issuer="brahma-security-control-plane", version=1,
                revoked_key_ids=("ledger-issuer-v1",),
                issued_at=190, expires_at=300,
            )
            controller.accept(snapshot, controller.sign_for_testing_or_control_plane(snapshot))
            with self.assertRaisesRegex(PermissionError, "has been revoked"):
                self.verifier.verify_with_revocation_controller(
                    revocation_controller=controller,
                    task_id="task-7", attempt=3, idempotency_key="msg-7",
                    outcome="SUCCEEDED", evidence_ref="evidence:tx-991",
                    evidence_record=self.evidence, evidence_bytes=self.body,
                    approval_ref="approval:task-7:3", approval_record=self.approval,
                    now=now,
                )

    def test_controller_backed_verification_observes_revoked_operator_key(self):
        from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import (
            AuthenticatedRevocationController, RevocationSnapshot,
        )
        with tempfile.TemporaryDirectory() as directory:
            now = 200
            controller = AuthenticatedRevocationController(
                issuer="brahma-security-control-plane",
                verification_key=b"R" * 32,
                checkpoint_database=Path(directory) / "revocations.db",
                clock=lambda: now,
            )
            snapshot = RevocationSnapshot(
                issuer="brahma-security-control-plane", version=1,
                revoked_key_ids=("operator-a-v1",),
                issued_at=190, expires_at=300,
            )
            controller.accept(snapshot, controller.sign_for_testing_or_control_plane(snapshot))
            with self.assertRaisesRegex(PermissionError, "Insufficient"):
                self.verifier.verify_with_revocation_controller(
                    revocation_controller=controller,
                    task_id="task-7", attempt=3, idempotency_key="msg-7",
                    outcome="SUCCEEDED", evidence_ref="evidence:tx-991",
                    evidence_record=self.evidence, evidence_bytes=self.body,
                    approval_ref="approval:task-7:3", approval_record=self.approval,
                    now=now,
                )

    def test_valid_evidence_and_task_bound_approval(self):
        result = self.verify()
        self.assertEqual(result.task_id, "task-7")
        self.assertEqual(result.evidence_digest, self.digest)
        self.assertEqual(result.approval_principal_id, "operator-a")

    def test_evidence_content_tampering_rejected(self):
        with self.assertRaisesRegex(PermissionError, "digest mismatch"):
            self.verify(evidence_bytes=b"tampered evidence")

    def test_evidence_for_another_task_rejected(self):
        with self.assertRaisesRegex(PermissionError, "not bound"):
            self.verify(task_id="task-other")

    def test_approval_attempt_substitution_rejected(self):
        with self.assertRaisesRegex(PermissionError, "attempt"):
            self.verify(attempt=4)

    def test_expired_approval_rejected(self):
        with self.assertRaisesRegex(PermissionError, "expired"):
            self.verify(now=301)

    def test_untrusted_operator_signature_rejected(self):
        approval = dict(self.approval_body, signatures=[{
            "principal_id": "intruder", "key_id": "unknown",
            "signature": self.operator_a.sign(canonical(self.approval_body)),
        }])
        with self.assertRaisesRegex(PermissionError, "Insufficient"):
            self.verify(approval_record=approval)

    def test_dual_control_requires_distinct_operator_signatures(self):
        dual = dict(self.approval_body, signatures=[
            {"principal_id": "operator-a", "key_id": "operator-a-v1",
             "signature": self.operator_a.sign(canonical(self.approval_body))},
            {"principal_id": "operator-b", "key_id": "operator-b-v1",
             "signature": self.operator_b.sign(canonical(self.approval_body))},
        ])
        result = self.verify(approval_record=dual, minimum_approvals=2)
        self.assertEqual(result.approval_principal_id, "operator-a,operator-b")

    def test_revoked_evidence_issuer_key_is_rejected(self):
        verifier = RecoveryAttestationVerifier(
            evidence_issuer_keys={"ledger-issuer-v1": public_bytes(self.evidence_key)},
            operator_keys={"operator-a-v1": public_bytes(self.operator_a)},
            revoked_evidence_key_ids=frozenset({"ledger-issuer-v1"}),
        )
        with self.assertRaisesRegex(PermissionError, "has been revoked"):
            self.verify_with(verifier)

    def test_revoked_operator_key_does_not_satisfy_approval(self):
        verifier = RecoveryAttestationVerifier(
            evidence_issuer_keys={"ledger-issuer-v1": public_bytes(self.evidence_key)},
            operator_keys={"operator-a-v1": public_bytes(self.operator_a)},
            revoked_operator_key_ids=frozenset({"operator-a-v1"}),
        )
        with self.assertRaisesRegex(PermissionError, "Insufficient"):
            self.verify_with(verifier)

    def test_same_public_key_under_two_key_ids_cannot_satisfy_dual_control(self):
        verifier = RecoveryAttestationVerifier(
            evidence_issuer_keys={"ledger-issuer-v1": public_bytes(self.evidence_key)},
            operator_keys={"operator-a-v1": public_bytes(self.operator_a),
                           "operator-a-alias": public_bytes(self.operator_a)},
        )
        duplicate_key = dict(self.approval_body, signatures=[
            {"principal_id": "operator-a", "key_id": "operator-a-v1",
             "signature": self.operator_a.sign(canonical(self.approval_body))},
            {"principal_id": "operator-b", "key_id": "operator-a-alias",
             "signature": self.operator_a.sign(canonical(self.approval_body))},
        ])
        with self.assertRaisesRegex(PermissionError, "Insufficient"):
            self.verify_with(verifier, approval_record=duplicate_key, minimum_approvals=2)

    def verify_with(self, verifier, **overrides):
        args = dict(
            task_id="task-7", attempt=3, idempotency_key="msg-7", outcome="SUCCEEDED",
            evidence_ref="evidence:tx-991", evidence_record=self.evidence,
            evidence_bytes=self.body, approval_ref="approval:task-7:3",
            approval_record=self.approval, now=200,
        )
        args.update(overrides)
        return verifier.verify(**args)

    def test_duplicate_principal_does_not_satisfy_dual_control(self):
        duplicate = dict(self.approval_body, signatures=[
            {"principal_id": "operator-a", "key_id": "operator-a-v1",
             "signature": self.operator_a.sign(canonical(self.approval_body))},
            {"principal_id": "operator-a", "key_id": "operator-b-v1",
             "signature": self.operator_b.sign(canonical(self.approval_body))},
        ])
        with self.assertRaisesRegex(PermissionError, "Insufficient"):
            self.verify(approval_record=duplicate, minimum_approvals=2)


if __name__ == "__main__":
    unittest.main()
