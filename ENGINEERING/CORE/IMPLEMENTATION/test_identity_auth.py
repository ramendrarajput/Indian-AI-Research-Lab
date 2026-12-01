"""Tests for BRAHMA identity, token rotation and approval integrations."""
import tempfile
import unittest
from pathlib import Path

from ENGINEERING.CORE.IMPLEMENTATION.identity_auth import (
    AuthenticationError, IdentityAuthService
)
from ENGINEERING.CORE.IMPLEMENTATION.security_integrations import (
    SignedApprovalProvider, SQLiteAuditSink, TrustedApprovalIssuer
)
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import (
    AuthorizationRequest, PolicyRule, SecurityManager
)


class IdentityAuthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.auth = IdentityAuthService(
            root / "identity.db", signing_key="test-signing-key-" + ("x" * 40)
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_password_login_and_signed_access_token(self):
        uid = self.auth.create_user("researcher", "a-very-long-password", ["memory.read"])
        pair = self.auth.authenticate("researcher", "a-very-long-password")
        identity = self.auth.verify_access_token(pair.access_token)
        self.assertEqual(uid, identity.subject)
        self.assertIn("memory.read", identity.permissions)

    def test_password_change_revokes_refresh_and_stales_access_token(self):
        uid = self.auth.create_user("researcher", "a-very-long-password", ["memory.read"])
        pair = self.auth.authenticate("researcher", "a-very-long-password")
        self.auth.change_password(uid, "a-new-long-password")
        with self.assertRaises(AuthenticationError):
            self.auth.verify_access_token(pair.access_token)
        with self.assertRaises(AuthenticationError):
            self.auth.refresh(pair.refresh_token)
        replacement = self.auth.authenticate("researcher", "a-new-long-password")
        self.assertEqual(self.auth.verify_access_token(replacement.access_token).subject, uid)

    def test_permission_change_invalidates_old_access_token(self):
        uid = self.auth.create_user("researcher", "a-very-long-password", ["memory.read"])
        pair = self.auth.authenticate("researcher", "a-very-long-password")
        self.auth.set_user_permissions(uid, ["memory.write"])
        with self.assertRaises(AuthenticationError):
            self.auth.verify_access_token(pair.access_token)
        updated = self.auth.authenticate("researcher", "a-very-long-password")
        identity = self.auth.verify_access_token(updated.access_token)
        self.assertEqual(identity.permissions, frozenset({"memory.write"}))

    def test_login_throttling_activates_after_repeated_failures(self):
        self.auth.create_user("researcher", "a-very-long-password")
        for _ in range(self.auth.max_failed_attempts):
            with self.assertRaises(AuthenticationError):
                self.auth.authenticate("researcher", "wrong-password")
        with self.assertRaisesRegex(AuthenticationError, "locked"):
            self.auth.authenticate("researcher", "a-very-long-password")

    def test_invalid_password_rejected(self):
        self.auth.create_user("researcher", "a-very-long-password")
        with self.assertRaises(AuthenticationError):
            self.auth.authenticate("researcher", "wrong-password")

    def test_refresh_rotates_and_old_token_is_rejected(self):
        self.auth.create_user("researcher", "a-very-long-password")
        first = self.auth.authenticate("researcher", "a-very-long-password")
        second = self.auth.refresh(first.refresh_token)
        with self.assertRaises(AuthenticationError):
            self.auth.refresh(first.refresh_token)
        self.assertTrue(self.auth.verify_access_token(second.access_token).subject)

    def test_access_token_revocation_is_immediate(self):
        self.auth.create_user("researcher", "a-very-long-password")
        pair = self.auth.authenticate("researcher", "a-very-long-password")
        self.auth.revoke_session(pair.access_token, pair.refresh_token)
        with self.assertRaises(AuthenticationError):
            self.auth.verify_access_token(pair.access_token)
        with self.assertRaises(AuthenticationError):
            self.auth.refresh(pair.refresh_token)

    def test_disabled_user_access_token_rejected(self):
        uid = self.auth.create_user("researcher", "a-very-long-password")
        pair = self.auth.authenticate("researcher", "a-very-long-password")
        self.auth.set_user_disabled(uid)
        with self.assertRaises(AuthenticationError):
            self.auth.verify_access_token(pair.access_token)

    def test_security_manager_checks_signed_principal_credential(self):
        uid = self.auth.create_user("researcher", "a-very-long-password", ["memory.read"])
        pair = self.auth.authenticate("researcher", "a-very-long-password")
        principal = self.auth.principal_from_access_token(pair.access_token)
        manager = SecurityManager(
            rules=[PolicyRule(uid, "memory.read", "memory:public")],
            principal_verifier=self.auth.verify_access_token,
        )
        manager.initialize()
        self.assertTrue(manager.authorize(AuthorizationRequest(
            principal, "memory.read", "memory:public"
        )).allowed)

    def test_forged_authenticated_flag_without_credential_is_denied(self):
        from ENGINEERING.CORE.IMPLEMENTATION.security_manager import Principal
        manager = SecurityManager(
            rules=[PolicyRule("*", "*", "*")],
            principal_verifier=self.auth.verify_access_token,
        )
        manager.initialize()
        forged = Principal("user:fake", frozenset({"memory.read"}), authenticated=True)
        decision = manager.authorize(AuthorizationRequest(
            forged, "memory.read", "memory:public"
        ))
        self.assertFalse(decision.allowed)

    def test_signed_approval_is_bound_and_single_use(self):
        database = str(Path(self.tmp.name) / "approvals.db")
        signing_key = "approval-signing-key-" + ("z" * 40)
        provider = SignedApprovalProvider(database, signing_key)
        issuer = TrustedApprovalIssuer(database, signing_key)
        ref = issuer.issue(
            principal_id="user:1", action="data.delete", resource="record:5"
        )
        args = dict(principal_id="user:1", action="data.delete",
                    resource="record:5", approval_reference=ref)
        self.assertTrue(provider.verify(**args))
        self.assertFalse(provider.verify(**args))
        self.assertFalse(provider.verify(
            principal_id="user:1", action="data.delete",
            resource="record:6", approval_reference=ref
        ))

    def test_sqlite_audit_sink_persists_record(self):
        from ENGINEERING.CORE.IMPLEMENTATION.security_manager import AuditRecord
        sink = SQLiteAuditSink(str(Path(self.tmp.name) / "audit.db"))
        sink(AuditRecord("user:1", "memory.read", "memory:public", True, "allowed"))
        import sqlite3
        with sqlite3.connect(Path(self.tmp.name) / "audit.db") as db:
            count = db.execute("SELECT COUNT(*) FROM security_audit").fetchone()[0]
        self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
