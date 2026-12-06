"""Tests for durable, signed Authority Revocation snapshots."""
import tempfile
import unittest
import multiprocessing
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import Ed25519SnapshotVerifier
from ENGINEERING.CORE.IMPLEMENTATION.authority_revocation import (
    AuthorityRevocationSnapshot, AuthorityRevocationStore,
)
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import (
    AuthorizationRequest, PolicyRule, Principal, SecurityManager,
)


def _cross_process_revocation_reader(database, public_key, authority, output):
    verifier = Ed25519SnapshotVerifier(public_key)
    store = AuthorityRevocationStore(
        issuer="brahma-authority-control-plane",
        checkpoint_database=database,
        signature_verifier=verifier,
    )
    output.put(store.is_revoked(
        principal_id=authority[0], action=authority[1], resource=authority[2],
    ))

class AuthorityRevocationStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "authority-revocations.sqlite3"
        self.now = 1_800_000_000
        self.private_key = Ed25519PrivateKey.generate()
        public_key = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        self.verifier = Ed25519SnapshotVerifier(public_key)
        self.store = self.make_store()

    def make_store(self, database=None):
        return AuthorityRevocationStore(
            issuer="brahma-authority-control-plane",
            checkpoint_database=database or self.database,
            signature_verifier=self.verifier,
            clock=lambda: self.now,
        )

    def snapshot(self, version, authorities, issuer="brahma-authority-control-plane"):
        return AuthorityRevocationSnapshot(
            issuer, version, tuple(authorities), self.now - 5, self.now + 300,
        )

    def sign(self, snapshot):
        return self.private_key.sign(snapshot.canonical_bytes())

    def test_signed_exact_tuple_revocation_persists_after_restart(self):
        authority = ("agent:alpha", "agent.execute", "task:private")
        item = self.snapshot(1, [authority])
        self.store.accept(item, self.sign(item))
        restarted = self.make_store()
        self.assertTrue(restarted.is_revoked(
            principal_id=authority[0], action=authority[1], resource=authority[2],
        ))
        self.assertFalse(restarted.is_revoked(
            principal_id=authority[0], action=authority[1], resource="task:other",
        ))
        self.assertEqual(restarted.high_water_mark()[0], 1)

    def test_forged_signature_wrong_issuer_and_expiry_fail(self):
        item = self.snapshot(1, [("agent:a", "read", "resource:a")])
        with self.assertRaises(PermissionError):
            self.store.accept(item, b"forged")
        wrong_issuer = self.snapshot(1, [], issuer="untrusted")
        with self.assertRaises(PermissionError):
            self.store.accept(wrong_issuer, self.sign(wrong_issuer))
        expired = AuthorityRevocationSnapshot(
            "brahma-authority-control-plane", 1, (), self.now - 20, self.now - 1,
        )
        with self.assertRaisesRegex(ValueError, "not currently valid"):
            self.store.accept(expired, self.sign(expired))

    def test_rollback_equivocation_and_removal_are_rejected_or_prevented(self):
        first = self.snapshot(2, [("agent:a", "read", "resource:a")])
        self.store.accept(first, self.sign(first))
        stale = self.snapshot(1, [])
        with self.assertRaisesRegex(ValueError, "rollback"):
            self.store.accept(stale, self.sign(stale))
        equivocation = self.snapshot(2, [("agent:b", "read", "resource:b")])
        with self.assertRaisesRegex(ValueError, "equivocation"):
            self.store.accept(equivocation, self.sign(equivocation))
        later = self.snapshot(3, [("agent:b", "read", "resource:b")])
        merged = self.store.accept(later, self.sign(later))
        self.assertEqual(merged, frozenset({
            ("agent:a", "read", "resource:a"),
            ("agent:b", "read", "resource:b"),
        }))

    def test_second_process_observes_revocation_from_shared_sqlite_checkpoint(self):
        authority = ("agent:cross-process", "agent.execute", "task:shared")
        item = self.snapshot(1, [authority])
        self.store.accept(item, self.sign(item))
        public_key = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        context = multiprocessing.get_context("spawn")
        output = context.Queue()
        process = context.Process(
            target=_cross_process_revocation_reader,
            args=(str(self.database), public_key, authority, output),
        )
        process.start()
        process.join(timeout=15)
        self.assertFalse(process.is_alive(), "cross-process reader timed out")
        self.assertEqual(process.exitcode, 0)
        self.assertTrue(output.get(timeout=2))

    def test_security_manager_refreshes_durable_revocation_on_each_authorize(self):
        principal = Principal("agent:alpha", frozenset({"agent.execute"}), authenticated=True)
        authority = ("agent:alpha", "agent.execute", "task:private")
        manager = SecurityManager(
            rules=[PolicyRule(*authority)],
            authority_revocation_store=self.store,
        )
        manager.initialize()
        request = AuthorizationRequest(principal, authority[1], authority[2])
        self.assertTrue(manager.authorize(request).allowed)
        item = self.snapshot(1, [authority])
        self.store.accept(item, self.sign(item))
        denied = manager.authorize(request)
        self.assertFalse(denied.allowed)
        self.assertEqual(denied.reason, "authority_revoked")

    def test_security_manager_fails_closed_if_checkpoint_becomes_unavailable(self):
        principal = Principal("agent:alpha", frozenset({"agent.execute"}), authenticated=True)
        authority = ("agent:alpha", "agent.execute", "task:private")
        manager = SecurityManager(
            rules=[PolicyRule(*authority)],
            authority_revocation_store=self.store,
        )
        manager.initialize()
        request = AuthorizationRequest(principal, authority[1], authority[2])
        self.assertTrue(manager.authorize(request).allowed)
        self.database.unlink()
        denied = manager.authorize(request)
        self.assertFalse(denied.allowed)
        self.assertEqual(
            denied.reason, "authority_revocation_store_unavailable_fail_closed"
        )


if __name__ == "__main__":
    unittest.main()
