"""Fail-closed bridge from authenticated Agent messages to protected Runtime dispatch.

The resolver and BootManager are trusted composition-root dependencies. This
adapter never accepts an Agent object from the message payload.
"""
from __future__ import annotations

from typing import Any, Callable

from .agent_message_envelope import AgentMessageEnvelope
from .agent_message_transport import AgentMessageTransport
from .task_state_store import SQLiteTaskStateStore


class ProtectedAgentMessageDispatcher:
    """Resolve a registered recipient and execute only through BootManager."""

    def __init__(
        self, *, transport: AgentMessageTransport,
        boot_manager: Any, task_state_store: SQLiteTaskStateStore,
        agent_resolver: Callable[[str], Any],
    ) -> None:
        if not isinstance(transport, AgentMessageTransport):
            raise TypeError("transport must be an AgentMessageTransport")
        if not isinstance(task_state_store, SQLiteTaskStateStore):
            raise TypeError("task_state_store must be a SQLiteTaskStateStore")
        if not callable(getattr(boot_manager, "execute_agent", None)):
            raise TypeError("boot_manager must expose execute_agent()")
        if not callable(agent_resolver):
            raise TypeError("agent_resolver must be a trusted callable")
        self.transport = transport
        self.boot_manager = boot_manager
        self.task_state_store = task_state_store
        self.agent_resolver = agent_resolver

    @staticmethod
    def _runtime_identity(boot_manager: Any) -> tuple[str, str]:
        context = getattr(boot_manager, "context", None)
        if context is None or not getattr(boot_manager, "_secure_bootstrap", False):
            raise PermissionError("Protected Runtime bootstrap is required for message dispatch")
        metadata = getattr(context, "metadata", None)
        principal = getattr(context, "authenticated_principal", None)
        session_id = getattr(metadata, "session_id", None)
        principal_id = getattr(principal, "principal_id", None)
        if (type(session_id) is not str or not session_id
                or type(principal_id) is not str or not principal_id
                or not getattr(principal, "authenticated", False)):
            raise PermissionError("Trusted Runtime session and authenticated Principal are required")
        return session_id, principal_id

    @staticmethod
    def _task_input(envelope: AgentMessageEnvelope) -> tuple[Any, Any]:
        if envelope.message_type != "agent.task.execute":
            raise ValueError("unsupported Agent message type")
        payload = envelope.payload
        if type(payload) is not dict or set(payload) != {"observation", "objective"}:
            raise ValueError("task payload must contain exactly observation and objective")
        observation, objective = payload["observation"], payload["objective"]
        if type(objective) is not str or not objective or objective != objective.strip():
            raise ValueError("objective must be a non-empty canonical string")
        if not isinstance(observation, (str, dict, list, int, float, bool, type(None))):
            raise ValueError("observation must be bounded JSON-compatible data")
        return observation, objective

    def dispatch_next(self, *, recipient_agent: str) -> dict[str, Any] | None:
        """Receive one authenticated message and submit it through protected Runtime.

        A task identity is keyed by the immutable message UUID. RUNNING tasks
        are never automatically replayed: recovery must reconcile their
        external side effects before any operator-authorized retry.
        """
        result: dict[str, Any] = {}

        def dispatch_after_authentication(envelope: AgentMessageEnvelope) -> None:
            result.update(self._dispatch_authenticated_envelope(
                envelope, expected_recipient=recipient_agent,
            ))

        envelope = self.transport.receive_next(
            recipient_agent=recipient_agent,
            on_authenticated=dispatch_after_authentication,
        )
        if envelope is None:
            return None
        return result

    def _dispatch_authenticated_envelope(
        self, envelope: AgentMessageEnvelope, *, expected_recipient: str,
    ) -> dict[str, Any]:
        if not isinstance(envelope, AgentMessageEnvelope):
            raise TypeError("an authenticated AgentMessageEnvelope is required")
        if envelope.recipient_agent != expected_recipient:
            raise PermissionError("message recipient does not match dispatch target")
        observation, objective = self._task_input(envelope)
        session_id, principal_id = self._runtime_identity(self.boot_manager)

        # Resolve only from the trusted Runtime registry. The message carries
        # an identity string, never executable code or a Python object.
        agent = self.agent_resolver(expected_recipient)
        identity = getattr(agent, "identity", None)
        if agent is None or getattr(identity, "uid", None) != expected_recipient:
            raise PermissionError("recipient did not resolve to the exact registered Agent identity")

        task_id = envelope.message_id
        self.task_state_store.create_pending(
            task_id=task_id, idempotency_key=task_id,
            orchestration_session_id=session_id, principal_id=principal_id,
        )
        current = self.task_state_store.get(task_id)
        if current is None:
            raise RuntimeError("durable task registration could not be read back")
        # A message UUID is globally idempotent, but its durable task record is
        # also bound to the Runtime Principal/session that first registered it.
        # Check that binding before returning any prior-state result; otherwise
        # a different authenticated session could probe a prior task outcome.
        if (current["orchestration_session_id"] != session_id
                or current["principal_id"] != principal_id
                or current["idempotency_key"] != task_id):
            raise PermissionError("message task is bound to a different Runtime identity")
        if current["state"] == "SUCCEEDED":
            return {"status": "already_succeeded", "task_id": task_id}
        if current["state"] == "RUNNING":
            return {"status": "reconciliation_required", "task_id": task_id}
        if current["state"] != "PENDING":
            return {"status": "not_dispatchable", "task_id": task_id, "state": current["state"]}
        if not self.task_state_store.claim_pending(
            task_id=task_id, idempotency_key=task_id,
            orchestration_session_id=session_id, principal_id=principal_id,
        ):
            latest = self.task_state_store.get(task_id)
            return {"status": "not_claimed", "task_id": task_id, "state": latest["state"] if latest else None}

        try:
            result = self.boot_manager.execute_agent(
                agent=agent, observation=observation, objective=objective,
            )
        except Exception as error:
            # The Agent may have caused an external side effect before raising.
            # Never auto-retry an ambiguous execution.
            self.task_state_store.record(
                task_id=task_id, state="RECONCILIATION_REQUIRED", attempts=1,
                idempotency_key=task_id, error=type(error).__name__,
            )
            raise

        self.task_state_store.record(
            task_id=task_id, state="SUCCEEDED", attempts=1,
            idempotency_key=task_id,
        )
        return {"status": "succeeded", "task_id": task_id, "result": result}
