"""Protected Runtime bootstrap composition tests."""

import unittest

from ENGINEERING.CORE.IMPLEMENTATION.boot_manager import BootManager
from ENGINEERING.CORE.IMPLEMENTATION.runtime_builder import RuntimeBuilder
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import SecurityManager


class BootManagerSecurityBootstrapTests(unittest.TestCase):
    def test_partial_protected_bootstrap_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Protected Runtime bootstrap requires"):
            BootManager(execution_resource="resource:protected")

    def test_protected_bootstrap_requires_injected_security_manager(self):
        # A security manager alone must activate protected mode and be required
        # with the rest of the deployment-owned bootstrap contract.
        with self.assertRaisesRegex(ValueError, "Protected Runtime bootstrap requires"):
            BootManager(security_manager=SecurityManager())

    def test_unprotected_manager_cannot_execute_agent(self):
        manager = BootManager()
        with self.assertRaisesRegex(PermissionError, "protected Runtime bootstrap"):
            manager.execute_agent(
                agent=object(), observation="test", objective="test",
            )

    def test_runtime_builder_uses_injected_security_manager(self):
        configured = SecurityManager()
        context = RuntimeBuilder().build(security_manager=configured)
        self.assertIs(context.security_manager, configured)

    def test_runtime_builder_keeps_deny_by_default_manager_without_injection(self):
        context = RuntimeBuilder().build()
        self.assertIsInstance(context.security_manager, SecurityManager)
        self.assertEqual(context.security_manager.health(), "unavailable")


if __name__ == "__main__":
    unittest.main()
