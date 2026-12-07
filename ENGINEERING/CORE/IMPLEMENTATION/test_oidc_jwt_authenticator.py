"""Tests for pinned-key OIDC JWT verification."""
import base64
import json
import os
import tempfile
import unittest

from cryptography.hazmat.primitives.asymmetric import ed25519, rsa, ec
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from ENGINEERING.CORE.IMPLEMENTATION.oidc_jwt_authenticator import (
    OIDCReplayGuard, PinnedKeyOIDCAuthenticator, SQLiteOIDCReplayGuard,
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


    def test_rs256_signed_assertion_is_accepted(self):
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.auth._keys = {"key-1": private.public_key()}
        claims = {"iss":"https://issuer.example","sub":"rsa-user","aud":"brahma-runtime","iat":990,"nbf":990,"exp":1100,"jti":"rsa-1","nonce":"nonce-ok"}
        header = {"alg":"RS256","kid":"key-1","typ":"JWT"}
        signing = b64(header)+"."+b64(claims)
        sig = private.sign(signing.encode(), padding.PKCS1v15(), hashes.SHA256())
        token = signing+"."+base64.urlsafe_b64encode(sig).rstrip(b"=").decode()
        self.assertEqual(self.auth.authenticate(token).subject,"rsa-user")

    def test_es256_signed_assertion_is_accepted(self):
        private = ec.generate_private_key(ec.SECP256R1())
        self.auth._keys = {"key-1": private.public_key()}
        claims = {"iss":"https://issuer.example","sub":"ec-user","aud":"brahma-runtime","iat":990,"nbf":990,"exp":1100,"jti":"ec-1","nonce":"nonce-ok"}
        header = {"alg":"ES256","kid":"key-1","typ":"JWT"}
        signing = b64(header)+"."+b64(claims)
        der = private.sign(signing.encode(), ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        sig = r.to_bytes(32,"big")+s.to_bytes(32,"big")
        token = signing+"."+base64.urlsafe_b64encode(sig).rstrip(b"=").decode()
        self.assertEqual(self.auth.authenticate(token).subject,"ec-user")

    def test_rotating_key_set_rejects_key_outside_validity_window(self):
        from ENGINEERING.CORE.IMPLEMENTATION.rotating_oidc_key_set import RotatingOIDCKeySet
        keys = RotatingOIDCKeySet({"key-1": (self.public, 1100, 1200)})
        self.auth._keys = keys
        with self.assertRaises(AuthenticationError):
            self.auth.authenticate(self.token())


    def test_sqlite_replay_guard_persists_across_instances(self):
        with tempfile.TemporaryDirectory() as directory:
            database = os.path.join(directory, "replay.sqlite3")
            first = SQLiteOIDCReplayGuard(database)
            self.assertTrue(first.consume("https://issuer.example", "jti-1", 1100, 1000))
            second = SQLiteOIDCReplayGuard(database)
            self.assertFalse(second.consume("https://issuer.example", "jti-1", 1100, 1000))

    def test_sqlite_replay_guard_expires_old_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            database = os.path.join(directory, "replay.sqlite3")
            guard = SQLiteOIDCReplayGuard(database)
            self.assertTrue(guard.consume("https://issuer.example", "jti-1", 1100, 1000))
            self.assertTrue(guard.consume("https://issuer.example", "jti-1", 1200, 1100))

    def test_sqlite_replay_guard_rejects_memory_database(self):
        with self.assertRaises(ValueError):
            SQLiteOIDCReplayGuard(":memory:")

    def test_unsigned_or_malformed_assertion_is_rejected(self):
        with self.assertRaises(AuthenticationError):
            self.auth.authenticate("a.b.c")


if __name__ == "__main__":
    unittest.main()
