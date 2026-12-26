"""Fail-closed, process-local emergency stop controller for orchestration."""
from __future__ import annotations
from dataclasses import dataclass
from threading import RLock
from typing import Any, Callable

class EmergencyStopError(PermissionError):
    """Raised when stop state or authorization prevents execution."""

@dataclass(frozen=True, slots=True)
class EmergencyStopEvent:
    orchestration_id: str
    action: str
    reason: str

class EmergencyStopController:
    """Authorized cooperative stop/resume coordination across contexts.

    This is process-local. It does not terminate arbitrary native code or
    external processes, and resume never resets a cancelled token.
    """
    def __init__(self, *, authorize_stop: Callable[..., Any],
                 authorize_resume: Callable[..., Any]):
        if not callable(authorize_stop) or not callable(authorize_resume):
            raise TypeError("trusted stop and resume authorization callbacks are required")
        self._authorize_stop = authorize_stop
        self._authorize_resume = authorize_resume
        self._contexts: dict[str, Any] = {}
        self._stopped: dict[str, str] = {}
        self._global_reason: str | None = None
        self._events: list[EmergencyStopEvent] = []
        self._lock = RLock()

    @staticmethod
    def _authorize(callback: Callable[..., Any], *, action: str,
                   orchestration_id: str, reason: str) -> None:
        decision = callback(action=action, orchestration_id=orchestration_id, reason=reason)
        if getattr(decision, "allowed", decision) is not True:
            raise EmergencyStopError(f"{action} authorization denied")

    def register(self, context: Any) -> None:
        key = getattr(context, "orchestration_id", None)
        token = getattr(context, "cancellation_token", None)
        if not isinstance(key, str) or not key.strip():
            raise EmergencyStopError("context has no canonical orchestration_id")
        if not callable(getattr(token, "cancel", None)):
            raise EmergencyStopError("context has no cooperative cancellation token")
        with self._lock:
            if key in self._contexts and self._contexts[key] is not context:
                raise EmergencyStopError("orchestration identity collision")
            self._contexts[key] = context
            if self._global_reason is not None or key in self._stopped:
                context.request_cancellation()

    def request_stop(self, *, orchestration_id: str, reason: str) -> None:
        if not isinstance(reason, str) or not reason.strip():
            raise EmergencyStopError("stop reason must be non-empty")
        with self._lock:
            if orchestration_id != "*" and orchestration_id not in self._contexts:
                raise EmergencyStopError("unknown orchestration")
        self._authorize(self._authorize_stop, action="emergency_stop",
                        orchestration_id=orchestration_id, reason=reason)
        with self._lock:
            if orchestration_id == "*":
                self._global_reason = reason.strip()
                targets = list(self._contexts.items())
            else:
                self._stopped[orchestration_id] = reason.strip()
                targets = [(orchestration_id, self._contexts[orchestration_id])]
            for key, context in targets:
                context.request_cancellation()
                self._events.append(EmergencyStopEvent(key, "STOP", reason.strip()))

    def assert_running(self, *, orchestration_id: str) -> None:
        with self._lock:
            context = self._contexts.get(orchestration_id)
            if context is None:
                raise EmergencyStopError("orchestration is not registered")
            if self._global_reason is not None or orchestration_id in self._stopped:
                raise EmergencyStopError("emergency stop is active")
            if context.cancellation_requested:
                raise EmergencyStopError("orchestration cancellation is active")

    def resume(self, *, orchestration_id: str, reason: str) -> None:
        if not isinstance(reason, str) or not reason.strip():
            raise EmergencyStopError("resume reason must be non-empty")
        with self._lock:
            active = self._global_reason is not None if orchestration_id == "*" else orchestration_id in self._stopped
            if not active:
                raise EmergencyStopError("no matching emergency stop is active")
        self._authorize(self._authorize_resume, action="emergency_resume",
                        orchestration_id=orchestration_id, reason=reason)
        with self._lock:
            if orchestration_id == "*":
                self._global_reason = None
            else:
                self._stopped.pop(orchestration_id, None)
            self._events.append(EmergencyStopEvent(orchestration_id, "RESUME", reason.strip()))

    def events(self) -> tuple[EmergencyStopEvent, ...]:
        with self._lock:
            return tuple(self._events)
