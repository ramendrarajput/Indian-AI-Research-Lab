"""Tests for pinned-key OIDC JWT verification."""
import base64
import json
import unittest

from cryptography.hazmat.primitives.asymmetric import ed25519

from ENGINEERING.CORE.IMPLEMENTATION.oidc_jwt_authenticator import (
    OIDCReplayGuard, PinnedKeyOIDCAuthenticator,
)
from ENGINEERING.CORE.IMPLEMENTATION.authentication_boundary import AuthenticationError


def b64(value):
    raw = value if isinstance(value, bytes) else json.dumps(value, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class PinnedKeyOIDCTests(unittest.TestCase):
    def setUp(self):
        self.private = ed25519.Ed25519PrivateKey.generate()
        self.public = self.private.public_key()
        self.now = 1000
        self.guard = OIDCReplayGuard()
        self.auth = PinnedKeyOIDCAuthenticator(
            issuer="https://issuer.example",
            audience="brahma-runtime",
            public_keys={"key-1": self.public},
            clock=lambda: self.now,
            replay_guard=self.guard,
            nonce_validator=lambda nonce: nonce == "nonce-ok",
            leeway_seconds=0,
        )

    def token(self, **overrides):
        claims = {
            "iss": "https://issuer.example", "sub": "user-7",
            "aud": "brahma-runtime", "iat": 990, "nbf": 990,
            "exp": 1100, "jti": "token-1", "nonce": "nonce-ok",
        }
        claims.update(overrides)
        header = {"alg": "EdDSA", "kid": "key-1", "typ": "JWT"}
        signing = b64(header) + "." + b64(claims)
        signature = self.private.sign(signing.encode())
        return signing + "." + base64.urlsafe_b64encode(signature).rstrip(b"=").decode()

    def test_valid_signed_assertion_returns_verified_identity(self):
        identity = self.auth.authenticate(self.token())
        self.assertEqual(identity.subject, "user-7")
        self.assertEqual(identity.audience, "brahma-runtime")

    def test_replayed_jti_is_rejected(self):
        token = self.token()
        self.auth.authenticate(token)
        with self.assertRaises(AuthenticationError):
            self.auth.authenticate(token)

    def test_wrong_audience_is_rejected(self):
        with self.assertRaises(AuthenticationError):
            self.auth.authenticate(self.token(aud="other-runtime"))

    def test_expired_assertion_is_rejected(self):
        with self.assertRaises(AuthenticationError):
            self.auth.authenticate(self.token(exp=999))

    def test_invalid_nonce_is_rejected(self):
        with self.assertRaises(AuthenticationError):
            self.auth.authenticate(self.token(nonce="wrong"))

    def test_unknown_key_id_is_rejected(self):
        with self.assertRaises(AuthenticationError):
            self.auth.authenticate(self.token())

    def test_unsigned_or_malformed_assertion_is_rejected(self):
        with self.assertRaises(AuthenticationError):
            self.auth.authenticate("a.b.c")


if __name__ == "__main__":
    unittest.main()
