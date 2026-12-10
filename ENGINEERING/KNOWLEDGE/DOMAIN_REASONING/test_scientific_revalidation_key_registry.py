import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_revalidation_key_registry import (
    SQLiteEd25519TrustRegistry,
)


class Decision:
    def __init__(self, allowed):
        self.allowed = allowed


class TestEd25519TrustRegistry(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.decisions = []
        self.registry = SQLiteEd25519TrustRegistry(
            Path(self.temp.name) / "keys.db", principal_id="operator:test",
            authorizer=self.authorize,
        )

    def authorize(self, **request):
        self.decisions.append(request)
        return Decision(True)

    @staticmethod
    def keypair():
        private = Ed25519PrivateKey.generate()
        public = private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        return private, public

    def test_register_and_resolve_active_key(self):
        _, public = self.keypair()
        self.registry.register_key(key_id="key-1", public_key=public, reason="initial trust")
        self.assertEqual(self.registry.resolve_active_public_key("key-1"), public)
        self.assertEqual(self.registry.get_key_status("key-1")["status"], "active")

    def test_rotation_is_atomic_and_revokes_old_key(self):
        _, old_public = self.keypair()
        _, new_public = self.keypair()
        self.registry.register_key(key_id="old", public_key=old_public, reason="initial")
        result = self.registry.rotate_key(
            old_key_id="old", new_key_id="new", new_public_key=new_public,
            reason="scheduled rotation",
        )
        self.assertEqual(result["old_status"], "revoked")
        self.assertEqual(self.registry.resolve_active_public_key("new"), new_public)
        with self.assertRaisesRegex(KeyError, "revoked"):
            self.registry.resolve_active_public_key("old")
        self.assertEqual(self.registry.get_key_status("old")["replaced_by"], "new")

    def test_revoked_key_fails_closed(self):
        _, public = self.keypair()
        self.registry.register_key(key_id="compromised", public_key=public, reason="initial")
        self.registry.revoke_key(key_id="compromised", reason="suspected compromise")
        with self.assertRaisesRegex(KeyError, "revoked"):
            self.registry.resolve_active_public_key("compromised")

    def test_rotation_rolls_back_if_new_key_id_exists(self):
        _, first = self.keypair()
        _, second = self.keypair()
        self.registry.register_key(key_id="old", public_key=first, reason="initial")
        self.registry.register_key(key_id="new", public_key=second, reason="pre-existing")
        with self.assertRaises(Exception):
            self.registry.rotate_key(
                old_key_id="old", new_key_id="new", new_public_key=second,
                reason="collision",
            )
        self.assertEqual(self.registry.resolve_active_public_key("old"), first)

    def test_denied_lifecycle_action_fails_closed(self):
        _, public = self.keypair()
        denied = SQLiteEd25519TrustRegistry(
            Path(self.temp.name) / "denied.db", principal_id="agent:untrusted",
            authorizer=lambda **_: Decision(False),
        )
        with self.assertRaises(PermissionError):
            denied.register_key(key_id="denied", public_key=public, reason="test")

    def test_invalid_public_key_is_rejected(self):
        with self.assertRaises(ValueError):
            self.registry.register_key(key_id="bad", public_key=b"short", reason="test")


if __name__ == "__main__":
    unittest.main()
