"""Security tests for the cooperative Emergency Stop Controller."""
import unittest
from ENGINEERING.AGENTS.ORCHESTRATION.emergency_stop_controller import EmergencyStopController, EmergencyStopError
from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_context import OrchestrationContext

class EmergencyStopControllerTests(unittest.TestCase):
    def setUp(self):
        self.allowed = True
        def authorize(**_kwargs):
            return self.allowed
        self.controller = EmergencyStopController(authorize_stop=authorize, authorize_resume=authorize)
        self.context = OrchestrationContext()
        self.controller.register(self.context)

    def test_stop_cancels_registered_context(self):
        self.controller.request_stop(orchestration_id=self.context.orchestration_id, reason="operator request")
        self.assertTrue(self.context.cancellation_requested)
        with self.assertRaises(EmergencyStopError):
            self.controller.assert_running(orchestration_id=self.context.orchestration_id)

    def test_global_stop_cancels_all_registered_contexts(self):
        other = OrchestrationContext()
        self.controller.register(other)
        self.controller.request_stop(orchestration_id="*", reason="incident")
        self.assertTrue(self.context.cancellation_requested)
        self.assertTrue(other.cancellation_requested)

    def test_unauthorized_stop_is_denied(self):
        self.allowed = False
        with self.assertRaises(EmergencyStopError):
            self.controller.request_stop(orchestration_id=self.context.orchestration_id, reason="unauthorized")
        self.assertFalse(self.context.cancellation_requested)

    def test_unknown_orchestration_is_denied(self):
        with self.assertRaises(EmergencyStopError):
            self.controller.request_stop(orchestration_id="unknown", reason="stop")

    def test_resume_requires_authorization_and_fresh_context(self):
        self.controller.request_stop(orchestration_id="*", reason="incident")
        self.allowed = False
        with self.assertRaises(EmergencyStopError):
            self.controller.resume(orchestration_id="*", reason="not approved")
        self.allowed = True
        self.controller.resume(orchestration_id="*", reason="approved recovery")
        with self.assertRaises(EmergencyStopError):
            self.controller.assert_running(orchestration_id=self.context.orchestration_id)

    def test_missing_authorizer_is_rejected(self):
        with self.assertRaises(TypeError):
            EmergencyStopController(authorize_stop=None, authorize_resume=lambda **_: True)

if __name__ == "__main__":
    unittest.main()
