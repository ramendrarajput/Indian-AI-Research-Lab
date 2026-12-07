"""Integration tests for the composed OIDC-to-Principal authentication stack."""
import base64
import json
import os
import tempfile
import unittest

from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from ENGINEERING.CORE.IMPLEMENTATION.oidc_runtime_auth import create_oidc_authentication_stack
from ENGINEERING.CORE.IMPLEMENTATION.authentication_boundary import AuthenticationError


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def segment(value):
    return b64(json.dumps(value, separators=(",", ":")).encode())


class OIDCRuntimeAuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000
        self.private = ed25519.Ed25519PrivateKey.generate()
        public_raw = self.private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.jwks = {"keys": [{
            "kty": "OKP", "crv": "Ed25519", "kid": "key-1",
            "alg": "EdDSA", "use": "sig", "key_ops": ["verify"],
            "x": b64(public_raw),
        }]}
        self.metadata = {
            "issuer": "https://id.example",
            "jwks_uri": "https://keys.example/jwks",
            "id_token_signing_alg_values_supported": ["EdDSA"],
        }
        self.calls = []

        def fetch(uri):
            self.calls.append(uri)
            if uri.endswith("openid-configuration"):
                return self.metadata
            if uri == "https://keys.example/jwks":
                return self.jwks
            raise AssertionError("Unexpected outbound URL")

        self.temp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.temp.name, "oidc-replay.sqlite3")
        self.audit = []
        self.stack = create_oidc_authentication_stack(
            issuer="https://id.example",
            audience="brahma-runtime",
            discovery_uri="https://id.example/.well-known/openid-configuration",
            allowed_hosts={"id.example", "keys.example"},
            replay_database=self.db,
            fetch_json=fetch,
            clock=lambda: self.now,
            nonce_validator=lambda value: value == "nonce-expected",
            map_principal_id=lambda identity: "principal:" + identity.subject,
            resolve_permissions=lambda principal_id: frozenset({"memory.read"}),
            audit_sink=lambda *entry: self.audit.append(entry),
            leeway_seconds=0,
        )

    def tearDown(self):
        self.temp.cleanup()

    def token(self, jti="jti-1", extra_claims=None):
        claims = {
            "iss": "https://id.example",
            "sub": "subject-42",
            "aud": "brahma-runtime",
            "iat": 990,
            "nbf": 990,
            "exp": 1100,
            "jti": jti,
            "nonce": "nonce-expected",
            "permissions": ["admin", "runtime.root"],
        }
        if extra_claims:
            claims.update(extra_claims)
        signing = segment({"alg": "EdDSA", "kid": "key-1", "typ": "JWT"}) + "." + segment(claims)
        signature = self.private.sign(signing.encode("ascii"))
        return signing + "." + b64(signature)

    def test_full_discovery_jwks_jwt_to_principal_path(self):
        principal = self.stack.principal_boundary.authenticate(self.token())
        self.assertEqual(principal.principal_id, "principal:subject-42")
        self.assertTrue(principal.authenticated)
        self.assertEqual(principal.permissions, frozenset({"memory.read"}))
        self.assertEqual(len(self.audit), 1)
        self.assertTrue(self.audit[0][2])

    def test_same_assertion_cannot_create_second_principal(self):
        assertion = self.token()
        self.stack.principal_boundary.authenticate(assertion)
        with self.assertRaises(AuthenticationError):
            self.stack.principal_boundary.authenticate(assertion)

    def test_token_permission_claims_do_not_grant_brahma_permissions(self):
        principal = self.stack.principal_boundary.authenticate(self.token())
        self.assertNotIn("admin", principal.permissions)
        self.assertNotIn("runtime.root", principal.permissions)

    def test_invalid_nonce_fails_before_principal_creation(self):
        with self.assertRaises(AuthenticationError):
            self.stack.principal_boundary.authenticate(
                self.token(jti="bad-nonce", extra_claims={"nonce": "wrong"})
            )
        self.assertEqual(self.audit[-1][2], False)

    def test_discovery_and_jwks_use_only_configured_urls(self):
        self.stack.principal_boundary.authenticate(self.token())
        self.assertEqual(self.calls, [
            "https://id.example/.well-known/openid-configuration",
            "https://keys.example/jwks",
        ])


if __name__ == "__main__":
    unittest.main()
