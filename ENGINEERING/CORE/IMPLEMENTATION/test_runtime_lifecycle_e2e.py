"""End-to-end BootManager lifecycle and failure rollback tests."""

import unittest

from ENGINEERING.CORE.IMPLEMENTATION.boot_manager import BootManager
from ENGINEERING.CORE.IMPLEMENTATION.runtime_kernel import RuntimeState


class RuntimeLifecycleE2ETests(unittest.TestCase):
    def test_boot_start_and_graceful_shutdown_event_order(self):
        manager = BootManager()
        manager.boot()
        context = manager.runtime

        self.assertEqual(context.runtime_kernel.current_state, RuntimeState.RUNNING)
        self.assertFalse(context.event_bus.is_stopped)
        startup_events = [event.event_type for event in context.event_bus.history()]
        self.assertEqual(startup_events[0], "runtime.boot")
        self.assertIn("runtime.ready", startup_events)
        self.assertEqual(startup_events[-1], "kernel.start")

        manager.shutdown()
        self.assertEqual(context.runtime_kernel.current_state, RuntimeState.SHUTDOWN)
        self.assertTrue(context.event_bus.is_stopped)
        final_events = [event.event_type for event in context.event_bus.history()]
        self.assertEqual(final_events[-1], "runtime.stop")

    def test_stopped_event_bus_rejects_new_events(self):
        manager = BootManager()
        manager.boot()
        bus = manager.runtime.event_bus
        manager.shutdown()
        with self.assertRaises(RuntimeError):
            bus.publish(__import__(
                "ENGINEERING.CORE.EVENTBUS.event", fromlist=["Event"]
            ).Event(event_type="test.after_shutdown", source="test"))

    def test_boot_failure_rolls_back_runtime_components(self):
        manager = BootManager()
        from unittest.mock import patch
        with patch(
            "ENGINEERING.CORE.IMPLEMENTATION.startup_sequence.StartupSequence.execute",
            side_effect=RuntimeError("simulated startup failure"),
        ):
            with self.assertRaisesRegex(RuntimeError, "simulated startup failure"):
                manager.boot()

        self.assertIsNotNone(manager.runtime)
        self.assertEqual(
            manager.runtime.runtime_kernel.current_state, RuntimeState.SHUTDOWN
        )
        self.assertTrue(manager.runtime.event_bus.is_stopped)

    def test_shutdown_is_safe_when_called_twice(self):
        manager = BootManager()
        manager.boot()
        manager.shutdown()
        manager.shutdown()
        self.assertEqual(manager.runtime.runtime_kernel.current_state, RuntimeState.SHUTDOWN)


if __name__ == "__main__":
    unittest.main()
