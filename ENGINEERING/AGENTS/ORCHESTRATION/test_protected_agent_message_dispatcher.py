"""Tests for authenticated-message dispatch through protected Runtime."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from ENGINEERING.AGENTS.ORCHESTRATION.agent_message_envelope import AgentMessageEnvelope
from ENGINEERING.AGENTS.ORCHESTRATION.agent_message_transport import AgentMessageTransport
from ENGINEERING.AGENTS.ORCHESTRATION.protected_agent_message_dispatcher import (
    ProtectedAgentMessageDispatcher,
)
from ENGINEERING.AGENTS.ORCHESTRATION.task_state_store import SQLiteTaskStateStore


class ProtectedAgentMessageDispatcherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SQLiteTaskStateStore(Path(self.temp.name) / "tasks.sqlite")
        self.agent = SimpleNamespace(identity=SimpleNamespace(uid="agent:analyst"))
        self.calls = []
        self.boot = SimpleNamespace(
            context=SimpleNamespace(
                metadata=SimpleNamespace(session_id="runtime-session-1"),
                authenticated_principal=SimpleNamespace(
                    principal_id="principal-runtime", authenticated=True
                ),
            ),
            _secure_bootstrap=True,
        )
        def execute_agent(**kwargs):
            self.calls.append(kwargs)
            return {"status": "ok"}
        self.boot.execute_agent = execute_agent
        self.transport = object.__new__(AgentMessageTransport)
        self.envelope = AgentMessageEnvelope.create(
            orchestration_id="orch-1", task_id="task-1",
            sender_agent="agent:planner", recipient_agent="agent:analyst",
            message_type="agent.task.execute",
            payload={"observation": {"query": "test"}, "objective": "analyze"},
        )
        self.dispatcher = ProtectedAgentMessageDispatcher(
            transport=self.transport, boot_manager=self.boot,
            task_state_store=self.store,
            agent_resolver=lambda agent_id: self.agent if agent_id == "agent:analyst" else None,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_valid_message_dispatches_through_boot_manager_and_records_success(self):
        self.transport.receive_next = lambda **kwargs: kwargs["on_authenticated"](self.envelope) or self.envelope
        result = self.dispatcher.dispatch_next(recipient_agent="agent:analyst")
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0]["agent"], self.agent)
        self.assertEqual(self.store.get(self.envelope.message_id)["state"], "SUCCEEDED")

    def test_duplicate_succeeded_message_is_not_executed_twice(self):
        self.dispatcher._dispatch_authenticated_envelope(
            self.envelope, expected_recipient="agent:analyst"
        )
        result = self.dispatcher._dispatch_authenticated_envelope(
            self.envelope, expected_recipient="agent:analyst"
        )
        self.assertEqual(result["status"], "already_succeeded")
        self.assertEqual(len(self.calls), 1)

    def test_existing_task_from_different_runtime_identity_is_rejected(self):
        task_id = self.envelope.message_id
        self.store.create_pending(
            task_id=task_id, idempotency_key=task_id,
            orchestration_session_id="different-session",
            principal_id="different-principal",
        )
        with self.assertRaisesRegex(PermissionError, "different Runtime identity"):
            self.dispatcher._dispatch_authenticated_envelope(
                self.envelope, expected_recipient="agent:analyst"
            )
        self.assertEqual(self.calls, [])

    def test_running_task_is_not_automatically_replayed(self):
        task_id = self.envelope.message_id
        self.store.create_pending(
            task_id=task_id, idempotency_key=task_id,
            orchestration_session_id="runtime-session-1",
            principal_id="principal-runtime",
        )
        self.store.claim_pending(
            task_id=task_id, idempotency_key=task_id,
            orchestration_session_id="runtime-session-1",
            principal_id="principal-runtime",
        )
        result = self.dispatcher._dispatch_authenticated_envelope(
            self.envelope, expected_recipient="agent:analyst"
        )
        self.assertEqual(result["status"], "reconciliation_required")
        self.assertEqual(self.calls, [])

    def test_execution_exception_moves_task_to_reconciliation_required(self):
        def fail(**kwargs):
            self.calls.append(kwargs)
            raise OSError("ambiguous side effect")
        self.boot.execute_agent = fail
        with self.assertRaisesRegex(OSError, "ambiguous side effect"):
            self.dispatcher._dispatch_authenticated_envelope(
                self.envelope, expected_recipient="agent:analyst"
            )
        self.assertEqual(
            self.store.get(self.envelope.message_id)["state"],
            "RECONCILIATION_REQUIRED",
        )

    def test_untrusted_or_wrong_recipient_object_is_rejected(self):
        self.dispatcher.agent_resolver = lambda _agent_id: SimpleNamespace(
            identity=SimpleNamespace(uid="agent:substitute")
        )
        with self.assertRaisesRegex(PermissionError, "exact registered Agent identity"):
            self.dispatcher._dispatch_authenticated_envelope(
                self.envelope, expected_recipient="agent:analyst"
            )
        self.assertEqual(self.calls, [])

    def test_message_cannot_choose_arbitrary_execution_method_or_payload_fields(self):
        bad = AgentMessageEnvelope.create(
            orchestration_id="orch-1", task_id="task-1",
            sender_agent="agent:planner", recipient_agent="agent:analyst",
            message_type="agent.execute.shell",
            payload={"observation": "x", "objective": "y"},
        )
        with self.assertRaisesRegex(ValueError, "unsupported Agent message type"):
            self.dispatcher._dispatch_authenticated_envelope(bad, expected_recipient="agent:analyst")
        self.assertEqual(self.calls, [])

    def test_unprotected_runtime_fails_closed(self):
        self.boot._secure_bootstrap = False
        with self.assertRaisesRegex(PermissionError, "Protected Runtime bootstrap"):
            self.dispatcher._dispatch_authenticated_envelope(
                self.envelope, expected_recipient="agent:analyst"
            )
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
