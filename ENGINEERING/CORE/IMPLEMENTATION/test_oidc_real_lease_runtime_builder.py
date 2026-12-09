"""OIDC-to-real signed lease and RuntimeBuilder integration test.

Exercises real cryptographic lease signing/verification and SQLite session
registration; Runtime startup and Agent dispatch remain outside this test.
"""
import base64
import json
import os
import tempfile
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import Ed25519SnapshotVerifier
from ENGINEERING.CORE.IMPLEMENTATION.oidc_runtime_auth import create_oidc_authentication_stack
from ENGINEERING.CORE.IMPLEMENTATION.runtime_session_registry import (
    RuntimeSessionLeaseIssuer, RuntimeSessionRegistry,
)
from ENGINEERING.CORE.IMPLEMENTATION.runtime_builder import RuntimeBuilder
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import SecurityManager


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def segment(value):
    return b64(json.dumps(value, separators=(",", ":")).encode())


class Ed25519Signer:
    def __init__(self, key):
        self.key = key
    def sign(self, payload):
        return self.key.sign(payload)


class OIDCRealLeaseRuntimeBuilderIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = 1_800_000_000
        self.db = os.path.join(self.temp.name, "runtime-authority.sqlite3")
        self.lease_key = Ed25519PrivateKey.generate()
        self.registry = RuntimeSessionRegistry(
            issuer="brahma-control-plane",
            database=self.db,
            signature_verifier=Ed25519SnapshotVerifier(
                self.lease_key.public_key().public_bytes(
                    encoding=serialization.Encoding.Raw,
                    format=serialization.PublicFormat.Raw,
                )
            ),
            clock=lambda: self.now,
        )
        self.lease_issuer = RuntimeSessionLeaseIssuer(
            issuer="brahma-control-plane",
            registry=self.registry,
            signer=Ed25519Signer(self.lease_key),
            clock=lambda: self.now,
        )
        self.idp_key = Ed25519PrivateKey.generate()
        self.jwks = {"keys": [{
            "kty": "OKP", "crv": "Ed25519", "kid": "idp-key",
            "alg": "EdDSA", "use": "sig", "key_ops": ["verify"],
            "x": b64(self.idp_key.public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw
            )),
        }]}
        self.metadata = {
            "issuer": "https://issuer.example",
            "jwks_uri": "https://keys.example/jwks",
            "id_token_signing_alg_values_supported": ["EdDSA"],
        }
        def fetch(uri):
            if uri.endswith("/.well-known/openid-configuration"):
                return self.metadata
            if uri == "https://keys.example/jwks":
                return self.jwks
            raise AssertionError("Unexpected outbound URL: " + uri)
        self.oidc = create_oidc_authentication_stack(
            issuer="https://issuer.example",
            audience="brahma-runtime",
            discovery_uri="https://issuer.example/.well-known/openid-configuration",
            allowed_hosts={"issuer.example", "keys.example"},
            replay_database=os.path.join(self.temp.name, "oidc-replay.sqlite3"),
            fetch_json=fetch,
            clock=lambda: self.now,
            nonce_validator=lambda value: value == "nonce-ok",
            map_principal_id=lambda identity: "principal:" + identity.subject,
            resolve_permissions=lambda principal_id: frozenset({"runtime.execute"}),
            audit_sink=lambda *args: None,
            leeway_seconds=0,
        )
        claims = {
            "iss": "https://issuer.example", "sub": "operator-9",
            "aud": "brahma-runtime", "iat": self.now - 2,
            "nbf": self.now - 2, "exp": self.now + 300,
            "jti": "oidc-jti-unique", "nonce": "nonce-ok",
        }
        signing = segment({"alg": "EdDSA", "kid": "idp-key", "typ": "JWT"}) + "." + segment(claims)
        self.assertion = signing + "." + b64(self.idp_key.sign(signing.encode("ascii")))

    def test_oidc_principal_gets_real_signed_lease_registered_by_runtime_builder(self):
        authenticated = self.oidc.principal_boundary.authenticate_and_issue_lease(
            self.assertion,
            session_id="runtime-session-9",
            lease_issuer=self.lease_issuer,
            lifetime_seconds=120,
        )
        self.assertEqual(authenticated.principal.principal_id, "principal:operator-9")
        self.assertEqual(authenticated.principal.permissions, frozenset({"runtime.execute"}))
        # Issuing a signed lease must not activate it; RuntimeBuilder registers
        # the lease only after the trusted Runtime context has been constructed.
        self.assertFalse(self.registry.is_active(
            session_id=authenticated.lease.session_id,
            principal_id=authenticated.principal.principal_id,
        ))

        context = RuntimeBuilder().build(
            session_registry=self.registry,
            session_lease=authenticated.lease,
            session_signature=authenticated.signature,
            authenticated_principal=authenticated.principal,
            session_id=authenticated.lease.session_id,
            security_manager=SecurityManager(),
        )
        self.assertTrue(self.registry.is_active(
            session_id=authenticated.lease.session_id,
            principal_id=authenticated.principal.principal_id,
        ))
        self.assertIs(context.session_registry, self.registry)
        self.assertEqual(context.metadata.session_id, "runtime-session-9")
        self.registry.assert_active(
            session_id=context.metadata.session_id,
            principal_id=context.authenticated_principal.principal_id,
        )
        self.assertEqual(context.task_state_store.database, self.db)

    def test_tampered_lease_signature_is_rejected_by_real_registry(self):
        authenticated = self.oidc.principal_boundary.authenticate_and_issue_lease(
            self.assertion,
            session_id="tamper-session",
            lease_issuer=self.lease_issuer,
            lifetime_seconds=120,
        )
        with self.assertRaises(Exception):
            self.registry.register(authenticated.lease, b"not-a-valid-signature")
        self.assertFalse(self.registry.is_active(
            session_id="tamper-session",
            principal_id=authenticated.principal.principal_id,
        ))


if __name__ == "__main__":
    unittest.main()
