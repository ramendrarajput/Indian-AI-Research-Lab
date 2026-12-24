"""Tests for authenticated and rollback-resistant revocation snapshots."""
import tempfile
import unittest
from pathlib import Path

from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import (
    AuthenticatedRevocationController, RevocationSnapshot,
)


def _hold_cross_process_key_use(database, now, entered, release):
    controller = AuthenticatedRevocationController(
        issuer="brahma-security-control-plane",
        verification_key=b"R" * 32,
        checkpoint_database=database,
        clock=lambda: now,
    )
    with controller.key_use_transaction():
        entered.set()
        if not release.wait(timeout=10):
            raise TimeoutError("parent did not release cross-process key-use transaction")



def _attempt_keyring_sign_after_release(database, now, ready, release, results):
    from ENGINEERING.AGENTS.ORCHESTRATION.verified_memory_gateway import HMACProvenanceKeyring
    controller = AuthenticatedRevocationController(
        issuer="brahma-security-control-plane",
        verification_key=b"R" * 32,
        checkpoint_database=database,
        clock=lambda: now,
    )
    keyring = HMACProvenanceKeyring(
        keys={"shared-runtime-key-v1": b"K" * 32},
        active_key_id="shared-runtime-key-v1",
        authenticated_revocation_controller=controller,
    )
    ready.set()
    if not release.wait(timeout=10):
        results.put(("error", "parent release timeout"))
        return
    try:
        keyring.sign(b"cross-runtime-memory-write")
        results.put(("signed", "unexpected"))
    except RuntimeError as exc:
        results.put(("denied", str(exc)))



class AuthenticatedRevocationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "revocations.db"
        self.now = 1_800_000_000
        self.controller = AuthenticatedRevocationController(
            issuer="brahma-security-control-plane",
            verification_key=b"R" * 32,
            checkpoint_database=self.path,
            clock=lambda: self.now,
        )

    def snapshot(self, version, ids, *, issuer="brahma-security-control-plane"):
        return RevocationSnapshot(
            issuer=issuer, version=version, revoked_key_ids=tuple(ids),
            issued_at=self.now - 10, expires_at=self.now + 300,
        )

    def signed(self, snapshot):
        return self.controller.sign_for_testing_or_control_plane(snapshot)

    def test_valid_snapshot_is_authenticated_and_persisted(self):
        item = self.snapshot(1, ["compromised-v1"])
        accepted = self.controller.accept(item, self.signed(item))
        self.assertEqual(accepted, frozenset({"compromised-v1"}))
        self.assertEqual(self.controller.high_water_mark()[0], 1)

    def test_checkpoint_validity_window_is_persisted(self):
        import sqlite3

        item = self.snapshot(1, ["key-a"])
        self.controller.accept(item, self.signed(item))
        with sqlite3.connect(self.path) as connection:
            issued_at, expires_at = connection.execute(
                "SELECT issued_at, expires_at "
                "FROM provenance_revocation_checkpoint WHERE singleton=1"
            ).fetchone()
        self.assertEqual(issued_at, item.issued_at)
        self.assertEqual(expires_at, item.expires_at)

    def test_legacy_checkpoint_schema_is_migrated_fail_closed(self):
        import sqlite3

        legacy_path = Path(self.tmp.name) / "legacy.db"
        with sqlite3.connect(legacy_path) as connection:
            connection.execute("""
                CREATE TABLE provenance_revocation_checkpoint (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    version INTEGER NOT NULL,
                    snapshot_digest TEXT NOT NULL,
                    revoked_key_ids_json TEXT NOT NULL
                )
            """)
            connection.execute("""
                INSERT INTO provenance_revocation_checkpoint
                VALUES (1, 4, 'legacy-digest', '["legacy-key"]')
            """)
        migrated = AuthenticatedRevocationController(
            issuer="brahma-security-control-plane",
            verification_key=b"R" * 32,
            checkpoint_database=legacy_path,
            clock=lambda: self.now,
        )
        with self.assertRaisesRegex(PermissionError, "stale or not currently valid"):
            migrated.revoked_key_ids()
        with sqlite3.connect(legacy_path) as connection:
            issued_at, expires_at = connection.execute(
                "SELECT issued_at, expires_at "
                "FROM provenance_revocation_checkpoint WHERE singleton=1"
            ).fetchone()
        # Legacy checkpoints have no authenticated validity metadata. They
        # must remain unusable for verified recovery until a fresh snapshot
        # is accepted by the trusted control plane.
        self.assertEqual((issued_at, expires_at), (0, 0))

    def test_invalid_signature_and_wrong_issuer_are_rejected(self):
        item = self.snapshot(1, ["key-v1"])
        with self.assertRaises(PermissionError):
            self.controller.accept(item, "0" * 64)
        wrong = self.snapshot(1, ["key-v1"], issuer="attacker")
        with self.assertRaises(PermissionError):
            self.controller.accept(wrong, self.signed(wrong))

    def test_lower_version_and_same_version_equivocation_are_rejected(self):
        initial = self.snapshot(1, ["key-initial"])
        self.controller.accept(initial, self.signed(initial))
        first = self.snapshot(2, ["key-a"])
        self.controller.accept(first, self.signed(first))
        stale = self.snapshot(1, ["key-b"])
        with self.assertRaisesRegex(ValueError, "rollback"):
            self.controller.accept(stale, self.signed(stale))
        equivocation = self.snapshot(2, ["key-b"])
        with self.assertRaisesRegex(ValueError, "equivocation"):
            self.controller.accept(equivocation, self.signed(equivocation))

    def test_snapshot_version_gap_is_rejected_without_advancing_checkpoint(self):
        skipped = self.snapshot(2, ["key-skipped"])
        with self.assertRaisesRegex(ValueError, "version gap"):
            self.controller.accept(skipped, self.signed(skipped))
        self.assertEqual(self.controller.high_water_mark()[0], 0)
        # No checkpoint was accepted: authenticated reads must fail closed.
        with self.assertRaisesRegex(PermissionError, "stale or not currently valid"):
            self.controller.revoked_key_ids()

    def test_identical_same_version_snapshot_is_idempotent(self):
        item = self.snapshot(1, ["key-a"])
        signature = self.signed(item)
        self.controller.accept(item, signature)
        self.assertEqual(self.controller.accept(item, signature), frozenset({"key-a"}))

    def test_revocations_merge_monotonically_and_survive_restart(self):
        first = self.snapshot(1, ["key-a", "key-b"])
        self.controller.accept(first, self.signed(first))
        second = self.snapshot(2, ["key-b", "key-c"])
        self.controller.accept(second, self.signed(second))
        restarted = AuthenticatedRevocationController(
            issuer="brahma-security-control-plane",
            verification_key=b"R" * 32,
            checkpoint_database=self.path,
            clock=lambda: self.now,
        )
        self.assertEqual(restarted.revoked_key_ids(), frozenset({"key-a", "key-b", "key-c"}))
        self.assertEqual(restarted.high_water_mark()[0], 2)

    def test_expired_and_future_snapshots_are_rejected(self):
        expired = RevocationSnapshot("brahma-security-control-plane", 1, ("key-a",),
                                     self.now - 500, self.now - 1)
        with self.assertRaisesRegex(ValueError, "not currently valid"):
            self.controller.accept(expired, self.signed(expired))
        future = RevocationSnapshot("brahma-security-control-plane", 1, ("key-a",),
                                    self.now + 10, self.now + 100)
        with self.assertRaisesRegex(ValueError, "not currently valid"):
            self.controller.accept(future, self.signed(future))

    def test_ed25519_public_key_verification_accepts_valid_signature(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import Ed25519SnapshotVerifier

        private_key = Ed25519PrivateKey.generate()
        public_bytes = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        verifier = Ed25519SnapshotVerifier(public_bytes)
        controller = AuthenticatedRevocationController(
            issuer="brahma-security-control-plane",
            signature_verifier=verifier,
            checkpoint_database=Path(self.tmp.name) / "ed25519.db",
            clock=lambda: self.now,
        )
        item = self.snapshot(1, ["ed25519-compromised"])
        signature = private_key.sign(item.canonical_bytes())
        self.assertEqual(
            controller.accept(item, signature),
            frozenset({"ed25519-compromised"}),
        )

    def test_ed25519_rejects_forged_signature_and_has_no_signing_api(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import Ed25519SnapshotVerifier

        private_key = Ed25519PrivateKey.generate()
        public_bytes = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        controller = AuthenticatedRevocationController(
            issuer="brahma-security-control-plane",
            signature_verifier=Ed25519SnapshotVerifier(public_bytes),
            checkpoint_database=Path(self.tmp.name) / "ed25519-forged.db",
            clock=lambda: self.now,
        )
        item = self.snapshot(1, ["forged-key"])
        with self.assertRaises(PermissionError):
            controller.accept(item, b"not-a-valid-ed25519-signature")
        with self.assertRaisesRegex(RuntimeError, "unavailable"):
            controller.sign_for_testing_or_control_plane(item)

    def test_key_use_transaction_serializes_revocation_across_processes(self):
        import multiprocessing
        import threading
        import time

        # A protected key-use operation requires a fresh authenticated checkpoint.
        # Seed version 1 before spawning the process so the test isolates SQLite
        # serialization rather than relying on an uninitialized checkpoint.
        baseline = self.snapshot(1, [])
        self.controller.accept(baseline, self.signed(baseline))

        context = multiprocessing.get_context("spawn")
        entered = context.Event()
        release = context.Event()
        process = context.Process(
            target=_hold_cross_process_key_use,
            args=(str(self.path), self.now, entered, release),
        )
        process.start()
        self.assertTrue(entered.wait(timeout=8), "child did not acquire SQLite key-use transaction")

        snapshot = self.snapshot(2, ["cross-process-compromised"])
        signature = self.signed(snapshot)
        accepted = []
        errors = []

        def accept_snapshot():
            try:
                accepted.append(self.controller.accept(snapshot, signature))
            except Exception as exc:
                errors.append(exc)

        revoker = threading.Thread(target=accept_snapshot)
        revoker.start()
        time.sleep(0.15)
        self.assertTrue(
            revoker.is_alive(),
            "snapshot acceptance must wait while another process is using a key",
        )
        release.set()
        process.join(timeout=8)
        revoker.join(timeout=8)
        if process.is_alive():
            process.terminate()
            process.join(timeout=3)
        self.assertEqual(process.exitcode, 0)
        self.assertFalse(revoker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(accepted, [frozenset({"cross-process-compromised"})])

    def test_second_runtime_process_cannot_sign_after_shared_revocation(self):
        import multiprocessing

        context = multiprocessing.get_context("spawn")
        ready = context.Event()
        release = context.Event()
        results = context.Queue()
        process = context.Process(
            target=_attempt_keyring_sign_after_release,
            args=(str(self.path), self.now, ready, release, results),
        )
        process.start()
        self.assertTrue(ready.wait(timeout=8), "second Runtime did not initialize its Keyring")

        snapshot = self.snapshot(1, ["shared-runtime-key-v1"])
        self.controller.accept(snapshot, self.signed(snapshot))
        release.set()
        process.join(timeout=10)
        if process.is_alive():
            process.terminate()
            process.join(timeout=3)
        self.assertEqual(process.exitcode, 0)
        outcome = results.get(timeout=3)
        self.assertEqual(outcome[0], "denied", outcome)
        self.assertIn("revoked", outcome[1])

    def test_append_only_journal_authenticates_cumulative_revocations(self):
        import sqlite3

        first = self.snapshot(1, ["key-a"])
        second = self.snapshot(2, ["key-b"])
        self.controller.accept(first, self.signed(first))
        self.controller.accept(second, self.signed(second))
        with sqlite3.connect(self.path) as connection:
            connection.row_factory = sqlite3.Row
            revoked = self.controller.verify_checkpoint_in_transaction(
                connection, now=self.now
            )
        self.assertEqual(revoked, frozenset({"key-a", "key-b"}))

    def test_revoked_key_ids_rejects_tampered_checkpoint(self):
        import sqlite3

        first = self.snapshot(1, ["key-a"])
        second = self.snapshot(2, ["key-b"])
        self.controller.accept(first, self.signed(first))
        self.controller.accept(second, self.signed(second))

        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "UPDATE provenance_revocation_checkpoint "
                "SET revoked_key_ids_json=? WHERE singleton=1",
                ('["key-b"]',),
            )

        with self.assertRaisesRegex(PermissionError, "does not authenticate"):
            self.controller.revoked_key_ids()

    def test_revoked_key_ids_rejects_tampered_checkpoint(self):
        import sqlite3

        first = self.snapshot(1, ["key-a"])
        second = self.snapshot(2, ["key-b"])
        self.controller.accept(first, self.signed(first))
        self.controller.accept(second, self.signed(second))

        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "UPDATE provenance_revocation_checkpoint "
                "SET revoked_key_ids_json=? WHERE singleton=1",
                ('["key-b"]',),
            )

        with self.assertRaisesRegex(PermissionError, "does not authenticate"):
            self.controller.revoked_key_ids()

    def test_key_use_transaction_rejects_tampered_cumulative_checkpoint(self):
        import sqlite3

        first = self.snapshot(1, ["key-a"])
        second = self.snapshot(2, ["key-b"])
        self.controller.accept(first, self.signed(first))
        self.controller.accept(second, self.signed(second))

        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "UPDATE provenance_revocation_checkpoint "
                "SET revoked_key_ids_json=? WHERE singleton=1",
                ('["key-b"]',),
            )

        # Protected operations must fail before yielding control to the caller.
        with self.assertRaisesRegex(PermissionError, "continuity|does not authenticate"):
            with self.controller.key_use_transaction():
                self.fail("tampered revocation state must never authorize key use")

    def test_journal_detects_tampered_cumulative_checkpoint(self):
        import sqlite3

        first = self.snapshot(1, ["key-a"])
        second = self.snapshot(2, ["key-b"])
        self.controller.accept(first, self.signed(first))
        self.controller.accept(second, self.signed(second))
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "UPDATE provenance_revocation_checkpoint "
                "SET revoked_key_ids_json=? WHERE singleton=1",
                ('["key-b"]',),
            )
            connection.row_factory = sqlite3.Row
            with self.assertRaisesRegex(PermissionError, "continuity|does not authenticate"):
                self.controller.verify_checkpoint_in_transaction(
                    connection, now=self.now
                )

    def test_journal_rejects_skipped_version_even_with_matching_checkpoint(self):
        import sqlite3

        first = self.snapshot(1, ["key-a"])
        second = self.snapshot(2, ["key-b"])
        self.controller.accept(first, self.signed(first))
        self.controller.accept(second, self.signed(second))
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "DELETE FROM provenance_revocation_journal WHERE version=1"
            )
            # Simulate an attacker rewriting the checkpoint to match the
            # remaining signed version-2 row. A contiguous history is still
            # required; a matching tip alone must not hide the missing prefix.
            connection.execute(
                "UPDATE provenance_revocation_checkpoint SET "
                "revoked_key_ids_json=?, version=2 WHERE singleton=1",
                ('["key-b"]',),
            )
            connection.row_factory = sqlite3.Row
            with self.assertRaisesRegex(PermissionError, "continuity"):
                self.controller.verify_checkpoint_in_transaction(
                    connection, now=self.now
                )

    def test_journal_detects_missing_intermediate_version(self):
        import sqlite3

        first = self.snapshot(1, ["key-a"])
        second = self.snapshot(2, ["key-b"])
        self.controller.accept(first, self.signed(first))
        self.controller.accept(second, self.signed(second))
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "DELETE FROM provenance_revocation_journal WHERE version=1"
            )
            connection.row_factory = sqlite3.Row
            with self.assertRaisesRegex(PermissionError, "continuity|does not authenticate"):
                self.controller.verify_checkpoint_in_transaction(
                    connection, now=self.now
                )

    def test_journal_detects_legacy_unsigned_checkpoint_state(self):
        import sqlite3

        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "UPDATE provenance_revocation_checkpoint SET "
                "version=1, snapshot_digest=?, revoked_key_ids_json=?, "
                "issued_at=?, expires_at=? WHERE singleton=1",
                ("f" * 64, '["forged-key"]', self.now - 10, self.now + 300),
            )
            connection.row_factory = sqlite3.Row
            with self.assertRaisesRegex(PermissionError, "does not authenticate"):
                self.controller.verify_checkpoint_in_transaction(
                    connection, now=self.now
                )

    def test_journal_detects_tampered_snapshot_payload_or_signature(self):
        import sqlite3

        item = self.snapshot(1, ["key-a"])
        self.controller.accept(item, self.signed(item))
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "UPDATE provenance_revocation_journal SET signature=? WHERE version=1",
                (b"forged-signature",),
            )
            connection.row_factory = sqlite3.Row
            with self.assertRaises(PermissionError):
                self.controller.verify_checkpoint_in_transaction(
                    connection, now=self.now
                )

    def test_control_plane_key_is_independent_and_required(self):
        with self.assertRaises(ValueError):
            AuthenticatedRevocationController(
                issuer="trusted", verification_key=b"short",
                checkpoint_database=self.path,
            )
        item = self.snapshot(1, ["key-a"])
        wrong_key_controller = AuthenticatedRevocationController(
            issuer="brahma-security-control-plane",
            verification_key=b"X" * 32,
            checkpoint_database=Path(self.tmp.name) / "other.db",
            clock=lambda: self.now,
        )
        with self.assertRaises(PermissionError):
            wrong_key_controller.accept(item, self.signed(item))


if __name__ == "__main__":
    unittest.main()
