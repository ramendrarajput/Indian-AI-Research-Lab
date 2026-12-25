"""Security regression tests for scoped Agent capability tokens."""
import unittest

from ENGINEERING.CORE.IMPLEMENTATION.agent_capability import (
    AgentCapabilityAuthority, CapabilityError,
)


class AgentCapabilityTests(unittest.TestCase):
    def setUp(self):
        self.now = [1000]
        self.authority = AgentCapabilityAuthority(
            secret=b"x" * 32, clock=lambda: self.now[0],
            max_lifetime_seconds=120,
        )
        self.scope = dict(
            principal_id="principal:alice", agent_id="agent:research",
            action="memory.read", resource="memory:public",
        )

    def test_valid_capability_verifies_exact_scope(self):
        token = self.authority.issue(**self.scope, lifetime_seconds=30)
        result = self.authority.verify(token, **self.scope)
        self.assertEqual(result.agent_id, "agent:research")
        self.assertEqual(result.expires_at, 1030)

    def test_expired_capability_is_rejected(self):
        token = self.authority.issue(**self.scope, lifetime_seconds=10)
        self.now[0] = 1010
        with self.assertRaises(CapabilityError):
            self.authority.verify(token, **self.scope)

    def test_cross_agent_and_cross_resource_replay_are_rejected(self):
        token = self.authority.issue(**self.scope)
        with self.assertRaises(CapabilityError):
            self.authority.verify(token, **{**self.scope, "agent_id": "agent:other"})
        with self.assertRaises(CapabilityError):
            self.authority.verify(token, **{**self.scope, "resource": "memory:secret"})

    def test_tampering_and_wrong_signing_key_are_rejected(self):
        token = self.authority.issue(**self.scope)
        encoded, signature = token.split(".")
        tampered = encoded[:-1] + ("A" if encoded[-1] != "A" else "B") + "." + signature
        with self.assertRaises(CapabilityError):
            self.authority.verify(tampered, **self.scope)
        other = AgentCapabilityAuthority(secret=b"y" * 32, clock=lambda: self.now[0])
        with self.assertRaises(CapabilityError):
            other.verify(token, **self.scope)

    def test_task_scoped_capability_rejects_cross_task_replay(self):
        token = self.authority.issue(**self.scope, task_id="task:alpha")
        valid = self.authority.verify(token, **self.scope, task_id="task:alpha")
        self.assertEqual(valid.task_id, "task:alpha")
        with self.assertRaises(CapabilityError):
            self.authority.verify(token, **self.scope, task_id="task:beta")
        with self.assertRaises(CapabilityError):
            self.authority.verify(token, **self.scope)

    def test_lifetime_and_normalization_are_enforced(self):
        with self.assertRaises(ValueError):
            self.authority.issue(**self.scope, lifetime_seconds=121)
        with self.assertRaises(ValueError):
            self.authority.issue(**{**self.scope, "resource": " memory:public"})


if __name__ == "__main__":
    unittest.main()
