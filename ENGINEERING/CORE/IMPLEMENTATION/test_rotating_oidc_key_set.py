"""Tests for deployment-managed OIDC key rotation."""
import unittest
from cryptography.hazmat.primitives.asymmetric import ed25519

from ENGINEERING.CORE.IMPLEMENTATION.rotating_oidc_key_set import RotatingOIDCKeySet


class RotatingOIDCKeySetTests(unittest.TestCase):
    def setUp(self):
        self.old = ed25519.Ed25519PrivateKey.generate().public_key()
        self.new = ed25519.Ed25519PrivateKey.generate().public_key()

    def test_overlap_allows_old_and_new_keys(self):
        keys = RotatingOIDCKeySet({
            "old": (self.old, 100, 300),
            "new": (self.new, 200, 400),
        })
        self.assertIs(keys.get("old", 250), self.old)
        self.assertIs(keys.get("new", 250), self.new)

    def test_key_validity_window_is_enforced(self):
        keys = RotatingOIDCKeySet({"new": (self.new, 200, 400)})
        self.assertIsNone(keys.get("new", 199))
        self.assertIs(keys.get("new", 200), self.new)
        self.assertIsNone(keys.get("new", 400))

    def test_atomic_replacement_removes_retired_key(self):
        keys = RotatingOIDCKeySet({"old": (self.old, 100, 300)})
        keys.replace({"new": (self.new, 200, 400)})
        self.assertIsNone(keys.get("old", 250))
        self.assertIs(keys.get("new", 250), self.new)

    def test_invalid_replacement_preserves_previous_snapshot(self):
        keys = RotatingOIDCKeySet({"old": (self.old, 100, 300)})
        with self.assertRaises(ValueError):
            keys.replace({"bad": (self.new, 500, 400)})
        self.assertIs(keys.get("old", 250), self.old)

    def test_unknown_key_is_rejected(self):
        keys = RotatingOIDCKeySet({"old": (self.old, 100, 300)})
        self.assertIsNone(keys.get("attacker-key", 250))


if __name__ == "__main__":
    unittest.main()
