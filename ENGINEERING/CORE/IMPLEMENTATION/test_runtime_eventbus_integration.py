"""RuntimeBuilder, RuntimeKernel and EventBus integration tests."""

import unittest

from ENGINEERING.CORE.EVENTBUS.event_bus import EventBus
from ENGINEERING.CORE.EVENTBUS.event_type import EventType
from ENGINEERING.CORE.IMPLEMENTATION.runtime_builder import RuntimeBuilder
from ENGINEERING.CORE.IMPLEMENTATION.runtime_kernel import RuntimeState


class RuntimeEventBusIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.context = RuntimeBuilder().build()
        # Isolate tests from the module-level shared EventBus/history.
        self.context.event_bus = EventBus()
        self.context.runtime_kernel.attach_bus(self.context.event_bus)

    def test_runtime_builder_constructs_event_bus_and_kernel(self):
        self.assertIsInstance(self.context.event_bus, EventBus)
        self.assertIsNotNone(self.context.runtime_kernel)
        self.assertIs(self.context.runtime_kernel.context, self.context)

    def test_kernel_lifecycle_publishes_events(self):
        kernel = self.context.runtime_kernel
        kernel.initialize()
        kernel.start()
        kernel.stop()
        kernel.shutdown()

        self.assertEqual(kernel.current_state, RuntimeState.SHUTDOWN)
        self.assertEqual(
            [event.event_type for event in self.context.event_bus.history()],
            [
                EventType.KERNEL_READY.value,
                EventType.KERNEL_START.value,
                EventType.KERNEL_STOP.value,
                EventType.RUNTIME_STOP.value,
            ],
        )

    def test_event_bus_statistics_are_initialized_and_updated(self):
        bus = self.context.event_bus
        self.context.runtime_kernel.initialize()
        stats = bus.statistics()
        self.assertEqual(stats["published_events"], 1)
        self.assertEqual(stats["events_by_type"][EventType.KERNEL_READY.value], 1)
        self.assertEqual(stats["events_by_source"]["runtime.kernel"], 1)

    def test_event_bus_clear_history_resets_history_and_counters(self):
        bus = self.context.event_bus
        self.context.runtime_kernel.initialize()
        bus.clear_history()
        stats = bus.statistics()
        self.assertEqual(bus.history(), [])
        self.assertEqual(stats["published_events"], 0)
        self.assertEqual(stats["events_by_type"], {})


if __name__ == "__main__":
    unittest.main()
