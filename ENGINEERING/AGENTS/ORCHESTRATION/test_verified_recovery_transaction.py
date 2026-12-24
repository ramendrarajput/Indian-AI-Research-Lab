"""End-to-end tests for atomic verified recovery and revocation fencing."""
import hashlib
import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import (
    AuthenticatedRevocationController, Ed25519SnapshotVerifier, RevocationSnapshot,
)
from ENGINEERING.AGENTS.ORCHESTRATION.recovery_attestation import RecoveryAttestationVerifier
from ENGINEERING.AGENTS.ORCHESTRATION.task_state_store import SQLiteTaskStateStore


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def public_bytes(key):
    return key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
    )


class VerifiedRecoveryTransactionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Path(self.temp.name) / "brahma-recovery.sqlite3"
        self.store = SQLiteTaskStateStore(self.database)
        self.now = 200
        self.evidence_key = Ed25519PrivateKey.generate()
        self.operator_key = Ed25519PrivateKey.generate()
        self.revocation_key = Ed25519PrivateKey.generate()
        self.evidence_bytes = b"ledger-record: committed"
        digest = hashlib.sha256(self.evidence_bytes).hexdigest()
        evidence_body = {
            "evidence_ref": "evidence:task-1", "issuer_key_id": "ledger-v1",
            "task_id": "task-1", "attempt": 1, "outcome": "SUCCEEDED",
            "content_sha256": digest, "issued_at": 150,
        }
        self.evidence = dict(
            evidence_body, signature=self.evidence_key.sign(canonical(evidence_body))
        )
        approval_body = {
            "approval_ref": "approval:task-1", "task_id": "task-1", "attempt": 1,
            "idempotency_key": "idem-1", "outcome": "SUCCEEDED",
            "evidence_ref": "evidence:task-1", "evidence_digest": digest,
            "issued_at": 160, "expires_at": 260,
        }
        self.approval = dict(approval_body, signatures=[{
            "principal_id": "operator-1", "key_id": "operator-v1",
            "signature": self.operator_key.sign(canonical(approval_body)),
        }])
        self.verifier = RecoveryAttestationVerifier(
            evidence_issuer_keys={"ledger-v1": public_bytes(self.evidence_key)},
            operator_keys={"operator-v1": public_bytes(self.operator_key)},
        )
        self.controller = AuthenticatedRevocationController(
            issuer="brahma-control-plane", checkpoint_database=self.database,
            clock=lambda: self.now,
            signature_verifier=Ed25519SnapshotVerifier(public_bytes(self.revocation_key)),
        )
        self.store.create_pending(
            task_id="task-1", idempotency_key="idem-1",
            orchestration_session_id="session-1", principal_id="operator-1",
        )
        self.store.claim_pending(
            task_id="task-1", idempotency_key="idem-1",
            orchestration_session_id="session-1", principal_id="operator-1",
        )
        self.store.record(
            task_id="task-1", state="RECONCILIATION_REQUIRED",
            attempts=1, idempotency_key="idem-1",
        )
        with sqlite3.connect(self.database) as connection:
            connection.executescript("""
                CREATE TABLE principal_authority_epochs (
                    principal_id TEXT PRIMARY KEY,
                    authority_epoch INTEGER NOT NULL CHECK (authority_epoch >= 0),
                    updated_at INTEGER NOT NULL
                );
                CREATE TABLE runtime_sessions (
                    session_id TEXT PRIMARY KEY, principal_id TEXT NOT NULL,
                    issuer TEXT NOT NULL, issued_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
                    lease_digest TEXT NOT NULL, state TEXT NOT NULL,
                    revocation_reason TEXT, authority_epoch INTEGER NOT NULL DEFAULT 0
                );
                INSERT INTO principal_authority_epochs VALUES ('operator-1', 0, 100);
                INSERT INTO runtime_sessions VALUES (
                    'session-1', 'operator-1', 'trusted-runtime', 100, 500,
                    'lease-digest', 'ACTIVE', NULL, 0
                );
            """)
        self.arguments = dict(
            task_id="task-1", attempt=1, idempotency_key="idem-1",
            outcome="SUCCEEDED", evidence_ref="evidence:task-1",
            evidence_record=self.evidence, evidence_bytes=self.evidence_bytes,
            approval_ref="approval:task-1", approval_record=self.approval, now=self.now,
        )

    def tearDown(self):
        self.temp.cleanup()

    def accept_snapshot(self, revoked, *, expires_at=300):
        snapshot = RevocationSnapshot(
            issuer="brahma-control-plane", version=1,
            revoked_key_ids=tuple(revoked), issued_at=190, expires_at=expires_at,
        )
        self.controller.accept(snapshot, self.revocation_key.sign(snapshot.canonical_bytes()))

    def reconcile(self):
        return self.store.reconcile_with_verified_recovery(
            verifier=self.verifier, revocation_controller=self.controller,
            verification_arguments=self.arguments,
            task_id="task-1", outcome="SUCCEEDED", agent_name="recovery-agent",
            evidence_ref="evidence:task-1", approval_ref="approval:task-1",
            expected_attempts=1, expected_idempotency_key="idem-1",
            principal_id="operator-1", session_id="session-1",
            expected_authority_epoch=0, now=self.now,
        )

    def test_valid_recovery_verifies_and_commits_state_and_audit(self):
        self.accept_snapshot(())
        result = self.reconcile()
        self.assertEqual(result["state"], "SUCCEEDED")
        events = self.store.list_events("task-1")
        self.assertEqual(
            [event["event_type"] for event in events],
            ["STATE_RUNNING", "TASK_RECONCILED_VERIFIED"],
        )
        self.assertIn("revocation_version=1", events[-1]["detail"])

    def test_revoked_evidence_key_blocks_reconciliation(self):
        self.accept_snapshot(("ledger-v1",))
        with self.assertRaisesRegex(PermissionError, "revoked"):
            self.reconcile()
        self.assertEqual(self.store.get("task-1")["state"], "RECONCILIATION_REQUIRED")
        # The execution-claim lifecycle event remains; failed verification
        # must not append a verified-reconciliation event.
        self.assertEqual(
            [event["event_type"] for event in self.store.list_events("task-1")],
            ["STATE_RUNNING"],
        )

    def test_revoked_operator_key_blocks_reconciliation(self):
        self.accept_snapshot(("operator-v1",))
        with self.assertRaisesRegex(PermissionError, "Insufficient"):
            self.reconcile()
        self.assertEqual(self.store.get("task-1")["state"], "RECONCILIATION_REQUIRED")
        # The execution claim is durable, but no verified recovery event
        # may be appended when an operator key is revoked.
        self.assertEqual(
            [event["event_type"] for event in self.store.list_events("task-1")],
            ["STATE_RUNNING"],
        )

    def test_expired_revocation_checkpoint_blocks_reconciliation(self):
        self.accept_snapshot((), expires_at=210)
        self.now = 220
        self.arguments["now"] = self.now
        with self.assertRaisesRegex(PermissionError, "checkpoint is stale"):
            self.reconcile()
        self.assertEqual(
            self.store.get("task-1")["state"], "RECONCILIATION_REQUIRED"
        )
        self.assertFalse(any(
            event["event_type"] == "TASK_RECONCILED_VERIFIED"
            for event in self.store.list_events("task-1")
        ))

    def test_revocation_registry_must_share_exact_database_file(self):
        other = AuthenticatedRevocationController(
            issuer="brahma-control-plane",
            checkpoint_database=Path(self.temp.name) / "different.sqlite3",
            clock=lambda: self.now,
            signature_verifier=Ed25519SnapshotVerifier(public_bytes(self.revocation_key)),
        )
        with self.assertRaisesRegex(ValueError, "share one database"):
            self.store.reconcile_with_verified_recovery(
                verifier=self.verifier, revocation_controller=other,
                verification_arguments=self.arguments,
                task_id="task-1", outcome="SUCCEEDED", agent_name="recovery-agent",
                evidence_ref="evidence:task-1", approval_ref="approval:task-1",
                expected_attempts=1, expected_idempotency_key="idem-1",
                principal_id="operator-1", session_id="session-1",
                expected_authority_epoch=0, now=self.now,
            )

    def test_two_concurrent_recoveries_commit_exactly_once(self):
        self.accept_snapshot(())
        barrier = threading.Barrier(3)
        results = []
        errors = []

        def worker():
            try:
                barrier.wait(timeout=5)
                results.append(self.reconcile())
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait(timeout=5)
        for thread in threads:
            thread.join(timeout=10)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        self.assertEqual(sum(result is not None for result in results), 1)
        self.assertEqual(self.store.get("task-1")["state"], "SUCCEEDED")
        events = self.store.list_events("task-1")
        self.assertEqual(
            sum(event["event_type"] == "TASK_RECONCILED_VERIFIED" for event in events), 1
        )

    def test_audit_insert_failure_rolls_back_terminal_task_state(self):
        self.accept_snapshot(())
        with sqlite3.connect(self.database) as connection:
            connection.execute("""
                CREATE TRIGGER reject_verified_recovery_audit
                BEFORE INSERT ON task_events
                WHEN NEW.event_type='TASK_RECONCILED_VERIFIED'
                BEGIN SELECT RAISE(ABORT, 'injected audit write failure'); END;
            """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "injected audit write failure"):
            self.reconcile()
        self.assertEqual(self.store.get("task-1")["state"], "RECONCILIATION_REQUIRED")
        self.assertFalse(any(
            event["event_type"] == "TASK_RECONCILED_VERIFIED"
            for event in self.store.list_events("task-1")
        ))

    def test_task_attempt_substitution_rejected_before_commit(self):
        self.accept_snapshot(())
        with self.assertRaisesRegex(PermissionError, "arguments do not match"):
            self.store.reconcile_with_verified_recovery(
                verifier=self.verifier, revocation_controller=self.controller,
                verification_arguments=self.arguments,
                task_id="task-1", outcome="SUCCEEDED", agent_name="recovery-agent",
                evidence_ref="evidence:task-1", approval_ref="approval:task-1",
                expected_attempts=2, expected_idempotency_key="idem-1",
                principal_id="operator-1", session_id="session-1",
                expected_authority_epoch=0, now=self.now,
            )
        self.assertEqual(self.store.get("task-1")["state"], "RECONCILIATION_REQUIRED")


if __name__ == "__main__":
    unittest.main()
