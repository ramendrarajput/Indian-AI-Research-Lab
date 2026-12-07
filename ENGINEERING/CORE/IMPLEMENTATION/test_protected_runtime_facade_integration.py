"""Protected Runtime facade lifecycle and dispatch integration tests."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from ENGINEERING.RUNTIME.runtime import Runtime


class FakeKernel:
    def __init__(self):
        self.is_running = False
        self.state = SimpleNamespace(name="INITIALIZED")
        self.started = 0
    def start(self):
        self.started += 1
        self.is_running = True
        self.state = SimpleNamespace(name="RUNNING")


class FakeBootManager:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.runtime = None
        self.boot_calls = 0
        self.shutdown_calls = 0
        self.execute_calls = []
    def boot(self):
        self.boot_calls += 1
        self.runtime = SimpleNamespace(runtime_kernel=FakeKernel(), statistics=lambda: {})
    def shutdown(self):
        self.shutdown_calls += 1
    def execute_agent(self, **kwargs):
        self.execute_calls.append(kwargs)
        return {"ok": True}


class ProtectedRuntimeFacadeTests(unittest.TestCase):
    def make_runtime(self):
        with patch("ENGINEERING.RUNTIME.runtime.BootManager", FakeBootManager):
            runtime = Runtime.from_protected_bootstrap(
                session_registry=object(),
                session_lease=object(),
                session_signature=b"signature",
                authenticated_principal=object(),
                capability_authority=object(),
                execution_resource="brahma:runtime:test",
                security_manager=object(),
            )
        return runtime

    def test_protected_boot_and_start_are_required_and_delegate(self):
        runtime = self.make_runtime()
        with self.assertRaises(RuntimeError):
            runtime.start()
        context = runtime.boot()
        self.assertIs(runtime.context, context)
        self.assertTrue(runtime.is_ready)
        runtime.start()
        self.assertTrue(runtime.is_running)
        self.assertEqual(runtime._protected_boot_manager.boot_calls, 1)
        self.assertEqual(context.runtime_kernel.started, 1)

    def test_dispatch_requires_exact_registered_agent_instance(self):
        runtime = self.make_runtime()
        runtime.boot()
        agent = SimpleNamespace(identity=SimpleNamespace(uid="agent:one"))
        runtime.register_agent(agent)
        self.assertEqual(
            runtime.execute(agent=agent, observation={"x": 1}, objective="test"),
            {"ok": True},
        )
        impostor = SimpleNamespace(identity=SimpleNamespace(uid="agent:one"))
        with self.assertRaises(PermissionError):
            runtime.execute(agent=impostor, observation={}, objective="test")
        self.assertEqual(len(runtime._protected_boot_manager.execute_calls), 1)

    def test_dispatch_requires_boot_and_shutdown_delegates(self):
        runtime = self.make_runtime()
        agent = SimpleNamespace(identity=SimpleNamespace(uid="agent:one"))
        with self.assertRaises(RuntimeError):
            runtime.execute(agent=agent, observation={}, objective="test")
        runtime.boot()
        runtime.shutdown()
        self.assertEqual(runtime._protected_boot_manager.shutdown_calls, 1)
        self.assertFalse(runtime._protected_booted)


if __name__ == "__main__":
    unittest.main()
