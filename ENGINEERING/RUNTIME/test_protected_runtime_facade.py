"""Compatibility tests for the public Runtime protected-bootstrap facade."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ENGINEERING.RUNTIME.runtime import Runtime


class ProtectedRuntimeFacadeTests(unittest.TestCase):
    def setUp(self):
        self.context = SimpleNamespace(
            runtime_kernel=SimpleNamespace(is_running=True, start=Mock()),
        )
        self.manager = Mock()
        self.manager.runtime = self.context
        self.runtime = Runtime(protected_boot_manager=self.manager)

    def test_boot_delegates_to_protected_boot_manager_and_returns_core_context(self):
        result = self.runtime.boot()

        self.manager.boot.assert_called_once_with()
        self.assertIs(result, self.context)
        self.assertTrue(self.runtime._protected_booted)

    def test_start_is_compatibility_noop_when_boot_manager_already_started_kernel(self):
        self.runtime.boot()

        self.runtime.start()

        self.context.runtime_kernel.start.assert_not_called()

    def test_execute_routes_only_through_boot_manager_security_gate(self):
        self.runtime.boot()
        agent = SimpleNamespace(identity=SimpleNamespace(uid="agent:facade"))
        self.runtime.register_agent(agent)
        expected = {"result": "delegated"}
        self.manager.execute_agent.return_value = expected

        result = self.runtime.execute(
            agent=agent, observation={"x": 1}, objective="test",
        )

        self.manager.execute_agent.assert_called_once_with(
            agent=agent, observation={"x": 1}, objective="test",
        )
        self.assertIs(result, expected)

    def test_unregistered_agent_is_rejected_before_security_dispatch(self):
        self.runtime.boot()
        agent = SimpleNamespace(identity=SimpleNamespace(uid="agent:unregistered"))

        with self.assertRaisesRegex(PermissionError, "exact registered Agent instance"):
            self.runtime.execute(agent=agent, observation=None, objective="test")
        self.manager.execute_agent.assert_not_called()

    def test_execute_before_protected_boot_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "must be booted"):
            self.runtime.execute(agent=object(), observation=None, objective=None)
        self.manager.execute_agent.assert_not_called()

    def test_shutdown_delegates_to_boot_manager(self):
        self.runtime.boot()
        with patch("ENGINEERING.RUNTIME.runtime.runtime_metadata.record_shutdown") as record:
            self.runtime.shutdown()

        self.manager.shutdown.assert_called_once_with()
        record.assert_called_once_with()
        self.assertFalse(self.runtime._protected_booted)

    def test_factory_constructs_protected_boot_manager_from_trusted_inputs(self):
        with patch("ENGINEERING.RUNTIME.runtime.BootManager") as boot_manager:
            instance = Runtime.from_protected_bootstrap(
                session_registry=object(), execution_resource="resource:test",
            )

        boot_manager.assert_called_once_with(
            session_registry=unittest.mock.ANY,
            execution_resource="resource:test",
        )
        self.assertIs(instance._protected_boot_manager, boot_manager.return_value)

    def test_legacy_runtime_path_remains_default(self):
        runtime = Runtime()
        self.assertIsNone(runtime._protected_boot_manager)


if __name__ == "__main__":
    unittest.main()
