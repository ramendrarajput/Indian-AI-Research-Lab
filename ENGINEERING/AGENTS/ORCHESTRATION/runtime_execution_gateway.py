"""Runtime-owned operation registry; Agents select capabilities, never callables."""
from __future__ import annotations

import json
from threading import RLock
from typing import Any, Callable, Mapping

from ENGINEERING.CORE.IMPLEMENTATION.agent_budget_ledger import AgentResourceBudget
from ENGINEERING.AGENTS.ORCHESTRATION.secure_agent_executor import (
    SecureAgentExecutor, SecureExecutionError,
)


class RuntimeExecutionGateway:
    """Expose only bootstrap-registered operations through SecureAgentExecutor.

    Construct and register handlers during trusted Runtime bootstrap. Do not
    expose register_operation or the underlying executor to Agent code.
    """
    def __init__(self, *, secure_executor: SecureAgentExecutor) -> None:
        if not isinstance(secure_executor, SecureAgentExecutor):
            raise TypeError("trusted SecureAgentExecutor required")
        self.__executor = secure_executor
        self.__operations: dict[str, tuple[str, str, AgentResourceBudget, Callable[..., Any]]] = {}
        self.__lock = RLock()
        self.__sealed = False
        # Bound once by RuntimeContext after trusted AgentCapabilityService creation.
        self.__agent_capability_service = None

    def is_sealed(self) -> bool:
        """Expose registry state without exposing its handlers."""
        with self.__lock:
            return self.__sealed

    def is_bound_to_security_manager(self, security_manager: Any) -> bool:
        """Verify the gateway's executor uses the exact Runtime Kernel manager."""
        return self.__executor.is_bound_to_security_manager(security_manager)

    def is_bound_to_runtime_dependencies(
        self, *, security_manager: Any, stop_controller: Any, budget_ledger: Any,
    ) -> bool:
        """Verify exact Runtime dependency identity without exposing private handles."""
        return self.__executor.is_bound_to_runtime_dependencies(
            security_manager=security_manager,
            stop_controller=stop_controller,
            budget_ledger=budget_ledger,
        )

    def bind_agent_capability_service(
        self, *, service: Any, principal: Any,
        session_registry: Any, session_id: str,
    ) -> None:
        """Bind the exact Runtime capability service once, after Runtime startup."""
        from ENGINEERING.CORE.IMPLEMENTATION.agent_capability_service import (
            AgentCapabilityService,
        )

        if not isinstance(service, AgentCapabilityService):
            raise TypeError("Runtime AgentCapabilityService is required")
        if not self.__executor.is_bound_to_security_manager(service._security_manager):
            raise PermissionError("Capability service uses a different Kernel SecurityManager")
        service.assert_runtime_binding(
            principal=principal,
            security_manager=service._security_manager,
            session_registry=session_registry,
            session_id=session_id,
        )
        with self.__lock:
            if not self.__sealed:
                raise SecureExecutionError("Runtime operation registry must be sealed before identity binding")
            if self.__agent_capability_service is not None:
                raise SecureExecutionError("Runtime AgentCapabilityService is already bound")
            self.__agent_capability_service = service

    def is_bound_to_agent_capability_service(self, service: Any) -> bool:
        """Return whether this gateway holds the exact Runtime-bound verifier."""
        with self.__lock:
            return service is not None and self.__agent_capability_service is service

    def register_operation(
        self, *, operation_id: str, action: str, resource: str,
        budget: AgentResourceBudget, handler: Callable[..., Any],
    ) -> None:
        """Register a fixed trusted handler before the gateway is sealed."""
        if any(not isinstance(v, str) or not v.strip() for v in (operation_id, action, resource)):
            raise ValueError("operation_id, action and resource must be non-empty")
        if not isinstance(budget, AgentResourceBudget) or not callable(handler):
            raise TypeError("trusted handler and AgentResourceBudget required")
        with self.__lock:
            if self.__sealed:
                raise SecureExecutionError("operation registry is sealed")
            if operation_id in self.__operations:
                raise SecureExecutionError("operation ID is already registered")
            self.__operations[operation_id] = (action, resource, budget, handler)

    def seal(self) -> None:
        """Make the bootstrap operation catalog immutable for this Runtime."""
        with self.__lock:
            if not self.__operations:
                raise SecureExecutionError("cannot seal an empty operation registry")
            self.__sealed = True

    def execution_status(self, execution_id: str) -> str | None:
        """Read durable execution state without exposing the SecureAgentExecutor."""
        if not isinstance(execution_id, str) or not execution_id.strip():
            raise ValueError("execution_id must be non-empty")
        return self.__executor.execution_status(execution_id)

    @staticmethod
    def _arguments_digest(arguments: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(arguments, Mapping):
            raise TypeError("operation arguments must be a mapping")
        try:
            # Reject opaque objects: repr()/str() is not a safe replay fingerprint.
            return json.loads(json.dumps(
                dict(arguments), sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ))
        except (TypeError, ValueError) as exc:
            raise SecureExecutionError("operation arguments must be canonical JSON values") from exc

    def invoke_for_agent(
        self, *, operation_id: str, execution_id: str, context: Any,
        principal: Any, arguments: Mapping[str, Any], agent: Any,
        capability_token: str, task_id: str,
        delegation_token: str | None = None,
        approval_reference: str | None = None,
    ) -> Any:
        """Issue and consume a one-use envelope for a registered Agent operation.

        Tool IDs map to immutable bootstrap-registered operation IDs; Agent
        input never supplies a handler, action, resource, or budget.
        """
        if not isinstance(operation_id, str) or not operation_id.strip():
            raise ValueError("operation_id must be non-empty")
        with self.__lock:
            if not self.__sealed:
                raise SecureExecutionError("Runtime operation registry is not sealed")
            spec = self.__operations.get(operation_id)
            capability_service = self.__agent_capability_service
        if spec is None:
            raise SecureExecutionError("operation is not registered")
        if capability_service is None:
            raise SecureExecutionError("Runtime Agent identity verifier is not bound")
        resource = spec[1]
        envelope = capability_service.issue_execution_envelope(
            agent=agent,
            capability_token=capability_token,
            task_id=task_id,
            delegation_token=delegation_token,
            orchestration_id=getattr(context, "orchestration_id", None),
            operation_id=operation_id,
            arguments=arguments,
            capability_resource=resource,
        )
        return self.execute(
            operation_id=operation_id,
            execution_id=execution_id,
            context=context,
            principal=principal,
            arguments=arguments,
            approval_reference=approval_reference,
            invocation_envelope=envelope,
            agent=agent,
        )

    def execute(
        self, *, operation_id: str, execution_id: str, context: Any,
        principal: Any, arguments: Mapping[str, Any],
        approval_reference: str | None = None,
        invocation_envelope: Any = None, agent: Any = None,
    ) -> Any:
        """Execute a registered capability only with a consumed Runtime invocation envelope."""
        if not isinstance(operation_id, str) or not operation_id.strip():
            raise ValueError("operation_id must be non-empty")
        with self.__lock:
            if not self.__sealed:
                raise SecureExecutionError("Runtime operation registry is not sealed")
            spec = self.__operations.get(operation_id)
        if spec is None:
            raise SecureExecutionError("operation is not registered")
        action, resource, budget, handler = spec
        safe_arguments = self._arguments_digest(arguments)
        with self.__lock:
            capability_service = self.__agent_capability_service
        if capability_service is None:
            raise SecureExecutionError("Runtime Agent identity verifier is not bound")
        try:
            invocation = capability_service.consume_execution_envelope(
                invocation_envelope, agent=agent,
                orchestration_id=getattr(context, "orchestration_id", None),
                operation_id=operation_id, arguments=safe_arguments,
            )
        except Exception as exc:
            raise SecureExecutionError("Runtime invocation envelope verification failed") from exc
        if getattr(principal, "principal_id", None) != invocation["principal_id"]:
            raise SecureExecutionError("Runtime invocation Principal mismatch")
        return self.__executor.execute(
            execution_id=execution_id,
            context=context,
            principal=principal,
            action=action,
            resource=resource,
            amount=budget,
            operation=lambda: handler(**safe_arguments),
            approval_reference=approval_reference,
            request_fingerprint={"operation_id": operation_id, "arguments": safe_arguments, "runtime_invocation": invocation},
        )
