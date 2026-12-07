"""Tests for trusted JWKS loading and bounded key refresh."""
import base64
import unittest
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from ENGINEERING.CORE.IMPLEMENTATION.jwks_provider import (
    JWKSProviderError, TrustedJWKSProvider,
)


def enc(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class TrustedJWKSTests(unittest.TestCase):
    def setUp(self):
        self.private = ed25519.Ed25519PrivateKey.generate()
        self.raw = self.private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.calls = []
        self.now = 100
        self.document = {"keys": [{
            "kty": "OKP", "crv": "Ed25519", "kid": "key-a",
            "alg": "EdDSA", "use": "sig", "key_ops": ["verify"],
            "x": enc(self.raw),
        }]}
        self.provider = TrustedJWKSProvider(
            jwks_uri="https://id.example/.well-known/jwks.json",
            fetch_json=self.fetch,
            clock=lambda: self.now,
            cache_ttl_seconds=10,
            max_cache_ttl_seconds=20,
        )

    def fetch(self, uri):
        self.calls.append(uri)
        return self.document

    def test_loads_and_caches_trusted_key(self):
        first = self.provider.resolve("key-a", self.now)
        second = self.provider.resolve("key-a", self.now)
        self.assertIsNotNone(first)
        self.assertIs(first, second)
        self.assertEqual(len(self.calls), 1)

    def test_refreshes_after_cache_expiry(self):
        self.provider.resolve("key-a", self.now)
        self.now = 110
        self.provider.resolve("key-a", self.now)
        self.assertEqual(len(self.calls), 2)

    def test_unknown_kid_triggers_one_rotation_refresh(self):
        self.provider.resolve("key-a", self.now)
        self.assertIsNone(self.provider.resolve("not-installed", self.now))
        self.assertEqual(len(self.calls), 2)

    def test_duplicate_kid_is_rejected(self):
        self.document["keys"].append(dict(self.document["keys"][0]))
        with self.assertRaises(JWKSProviderError):
            self.provider.resolve("key-a", self.now)

    def test_non_https_uri_is_rejected(self):
        with self.assertRaises(ValueError):
            TrustedJWKSProvider(
                jwks_uri="http://id.example/jwks", fetch_json=self.fetch,
                clock=lambda: self.now,
            )

    def test_private_or_unsupported_key_is_not_loaded(self):
        self.document = {"keys": [{
            "kty": "OKP", "crv": "Ed25519", "kid": "private",
            "alg": "EdDSA", "d": enc(b"x" * 32), "x": enc(self.raw),
        }]}
        self.assertIsNone(self.provider.resolve("private", self.now))


if __name__ == "__main__":
    unittest.main()
