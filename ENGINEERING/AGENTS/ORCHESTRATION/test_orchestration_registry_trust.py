"""Trusted Agent registry identity checks reject ID spoofing."""
import unittest

from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_registry import OrchestrationRegistry


class Agent:
    pass


class OrchestrationRegistryTrustTests(unittest.TestCase):
    def test_exact_registered_instance_is_accepted(self):
        registry = OrchestrationRegistry()
        agent = Agent()
        registry.register("agent:trusted", agent)
        registry.assert_registered("agent:trusted", agent)

    def test_same_id_different_instance_is_rejected(self):
        registry = OrchestrationRegistry()
        registry.register("agent:trusted", Agent())
        with self.assertRaisesRegex(PermissionError, "trusted registered implementation"):
            registry.assert_registered("agent:trusted", Agent())

    def test_unregistered_and_noncanonical_ids_are_rejected(self):
        registry = OrchestrationRegistry()
        with self.assertRaises(PermissionError):
            registry.assert_registered("agent:missing", Agent())
        with self.assertRaises(PermissionError):
            registry.assert_registered(" agent:trusted", Agent())

    def test_unregistration_revokes_registry_trust(self):
        registry = OrchestrationRegistry()
        agent = Agent()
        registry.register("agent:trusted", agent)
        registry.unregister("agent:trusted")
        with self.assertRaises(PermissionError):
            registry.assert_registered("agent:trusted", agent)


if __name__ == "__main__":
    unittest.main()
