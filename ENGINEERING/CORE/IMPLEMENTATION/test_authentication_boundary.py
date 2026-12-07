"""Tests for the trusted Principal authentication boundary."""
import unittest

try:
    from .authentication_boundary import (
        AuthenticationError, TrustedPrincipalBoundary, VerifiedIdentity,
    )
except ImportError:
    from authentication_boundary import (
        AuthenticationError, TrustedPrincipalBoundary, VerifiedIdentity,
    )


class Authenticator:
    def __init__(self, result=None, error=None):
        self.result, self.error = result, error

    def authenticate(self, assertion):
        if self.error:
            raise self.error
        return self.result


class TrustedPrincipalBoundaryTests(unittest.TestCase):
    def identity(self, expires_at=200):
        return VerifiedIdentity("https://id.example", "subject-7", "brahma", expires_at, 100)

    def boundary(self, identity=None, *, error=None, audit=None, permissions=None):
        events = audit if audit is not None else []
        return TrustedPrincipalBoundary(
            authenticator=Authenticator(identity, error),
            map_principal_id=lambda verified: f"oidc:{verified.issuer}:{verified.subject}",
            resolve_permissions=lambda principal_id: (
                frozenset({"memory.read"}) if permissions is None else permissions
            ),
            audit_sink=lambda *event: events.append(event),
            clock=lambda: 150,
        ), events

    def test_verified_claims_map_to_authenticated_principal(self):
        boundary, events = self.boundary(self.identity())
        principal = boundary.authenticate(object())
        self.assertTrue(principal.authenticated)
        self.assertEqual(principal.principal_id, "oidc:https://id.example:subject-7")
        self.assertEqual(principal.permissions, frozenset({"memory.read"}))
        self.assertTrue(events[0][2])

    def test_expired_identity_is_rejected(self):
        boundary, events = self.boundary(self.identity(expires_at=150))
        with self.assertRaises(AuthenticationError):
            boundary.authenticate(object())
        self.assertFalse(events[-1][2])

    def test_authenticator_failure_fails_closed(self):
        boundary, events = self.boundary(error=ValueError("sensitive provider detail"))
        with self.assertRaises(AuthenticationError):
            boundary.authenticate(object())
        self.assertFalse(events[-1][2])
        self.assertNotIn("sensitive provider detail", repr(events))

    def test_invalid_permission_policy_fails_closed(self):
        boundary, _ = self.boundary(self.identity(), permissions={"memory.read"})
        with self.assertRaises(AuthenticationError):
            boundary.authenticate(object())

    def test_success_audit_failure_prevents_principal_return(self):
        def broken_audit(*event):
            raise OSError("audit unavailable")
        boundary, _ = self.boundary(self.identity(), audit=BrokenList(broken_audit))
        with self.assertRaises(AuthenticationError):
            boundary.authenticate(object())


class BrokenList(list):
    def __init__(self, callback):
        super().__init__()
        self.callback = callback

    def append(self, item):
        self.callback(*item)


if __name__ == "__main__":
    unittest.main()
