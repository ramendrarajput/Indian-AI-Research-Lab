"""Read-only Runtime Authority Monitor.

The monitor reports observable evidence only. It never grants, revokes,
resumes, or authorizes execution.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


class AuthorityMonitor:
    """Aggregate existing Runtime security interfaces into a fail-closed snapshot."""

    def __init__(self, context: Any) -> None:
        if context is None:
            raise TypeError("RuntimeContext is required")
        self._context = context

    @staticmethod
    def _component(status: str, **details: Any) -> dict[str, Any]:
        return {"status": status, **details}

    def snapshot(self) -> dict[str, Any]:
        context = self._context
        metadata = getattr(context, "metadata", None)
        session_id = getattr(metadata, "session_id", None)
        principal = getattr(context, "authenticated_principal", None)
        principal_id = getattr(principal, "principal_id", None)

        components: dict[str, dict[str, Any]] = {}

        manager = getattr(context, "security_manager", None)
        if manager is None or not callable(getattr(manager, "health", None)):
            components["security_manager"] = self._component("UNKNOWN", reason="not_bound")
        else:
            try:
                health = manager.health()
                status = {
                    "healthy": "HEALTHY",
                    "emergency_stopped": "EMERGENCY_STOPPED",
                    "unavailable": "UNHEALTHY",
                }.get(health, "UNKNOWN")
                components["security_manager"] = self._component(status, health=health)
            except Exception as exc:
                components["security_manager"] = self._component(
                    "UNKNOWN", reason=type(exc).__name__
                )

        stop_controller = getattr(context, "emergency_stop_controller", None)
        if stop_controller is None or not callable(
            getattr(stop_controller, "status_snapshot", None)
        ):
            components["emergency_stop"] = self._component(
                "UNKNOWN", reason="read_only_status_api_unavailable"
            )
        else:
            try:
                stop = stop_controller.status_snapshot()
                active = (
                    bool(stop.get("global_stop_active"))
                    or bool(stop.get("stopped_orchestrations"))
                    or bool(stop.get("cancelled_orchestrations"))
                )
                durable_configured = bool(stop.get("durable_store_configured"))
                stop_status = (
                    "EMERGENCY_STOPPED" if active
                    else "DEGRADED" if not durable_configured
                    else "HEALTHY"
                )
                components["emergency_stop"] = self._component(
                    stop_status,
                    global_stop_active=bool(stop.get("global_stop_active")),
                    stopped_orchestrations=stop.get("stopped_orchestrations", ()),
                    cancelled_orchestrations=stop.get("cancelled_orchestrations", ()),
                    registered_orchestrations=stop.get("registered_orchestrations", ()),
                    durable_store_configured=durable_configured,
                )
            except Exception as exc:
                components["emergency_stop"] = self._component(
                    "UNKNOWN", reason=type(exc).__name__
                )

        capability = getattr(context, "agent_capability_service", None)
        if capability is None or not callable(getattr(capability, "health_snapshot", None)):
            components["agent_capability_service"] = self._component(
                "UNKNOWN", reason="health_interface_unavailable"
            )
        elif not isinstance(session_id, str) or not session_id.strip() or not isinstance(principal_id, str) or not principal_id.strip():
            components["agent_capability_service"] = self._component(
                "UNKNOWN", reason="runtime_session_or_authenticated_principal_unavailable"
            )
        else:
            try:
                evidence = capability.health_snapshot(
                    expected_session_id=session_id,
                    expected_principal_id=principal_id,
                )
                binding_check = getattr(capability, "is_bound_to_security_manager", None)
                exact_security_binding = (
                    callable(binding_check) and bool(binding_check(manager))
                )
                healthy = (
                    exact_security_binding
                    and evidence.get("session_active") is True
                    and evidence.get("session_matches_runtime") is True
                    and evidence.get("principal_matches_runtime") is True
                    and evidence.get("security_manager_health") == "healthy"
                    and evidence.get("delegation_enabled") is True
                    and evidence.get("delegation_audit_verified") is True
                )
                components["agent_capability_service"] = self._component(
                    "HEALTHY" if healthy else "DEGRADED",
                    session_active=evidence.get("session_active"),
                    session_matches_runtime=evidence.get("session_matches_runtime"),
                    principal_matches_runtime=evidence.get("principal_matches_runtime"),
                    security_manager_health=evidence.get("security_manager_health"),
                    exact_security_manager_binding=exact_security_binding,
                    delegation_enabled=evidence.get("delegation_enabled"),
                    delegation_audit_verified=evidence.get("delegation_audit_verified"),
                )
                audit_reader = getattr(capability, "delegation_audit_snapshot", None)
                if callable(audit_reader):
                    try:
                        audit = audit_reader()
                        components["delegation_audit"] = self._component(
                            "HEALTHY" if audit.get("verified") is True else "UNKNOWN",
                            verified=audit.get("verified"),
                            head_digest=audit.get("head_digest"),
                            event_count=audit.get("event_count"),
                            events=audit.get("events"),
                        )
                    except Exception as exc:
                        components["delegation_audit"] = self._component(
                            "UNHEALTHY", reason=type(exc).__name__
                        )
                else:
                    components["delegation_audit"] = self._component(
                        "UNKNOWN", reason="delegation_audit_reader_unavailable"
                    )
                bindings_reader = getattr(capability, "delegation_bindings_snapshot", None)
                if callable(bindings_reader):
                    try:
                        agent_bindings = bindings_reader()
                        components["agent_authority"] = self._component(
                            "HEALTHY" if all(
                                item.get("delegation_status") == "ACTIVE"
                                for item in agent_bindings
                            ) else "DEGRADED",
                            agent_count=len(agent_bindings),
                            active_count=sum(
                                item.get("delegation_status") == "ACTIVE"
                                for item in agent_bindings
                            ),
                            inactive_or_unverifiable_count=sum(
                                item.get("delegation_status") != "ACTIVE"
                                for item in agent_bindings
                            ),
                            agents=agent_bindings,
                        )
                    except Exception as exc:
                        components["agent_authority"] = self._component(
                            "UNKNOWN", reason=type(exc).__name__
                        )
                else:
                    components["agent_authority"] = self._component(
                        "UNKNOWN", reason="delegation_bindings_snapshot_unavailable"
                    )
            except Exception as exc:
                components["agent_capability_service"] = self._component(
                    "UNHEALTHY", reason=type(exc).__name__
                )

        ledger = getattr(context, "agent_budget_ledger", None)
        budget_binding_check = (
            getattr(stop_controller, "is_bound_to_budget_ledger", None)
            if stop_controller is not None else None
        )
        exact_budget_binding = (
            ledger is not None
            and callable(budget_binding_check)
            and bool(budget_binding_check(ledger))
        )
        if ledger is None or not callable(getattr(ledger, "audit_events", None)):
            components["budget_ledger"] = self._component(
                "UNKNOWN", reason="audit_verification_interface_unavailable"
            )
        else:
            try:
                events = ledger.audit_events()
                agent_budgets = []
                budget_bindings = components.get("agent_authority", {}).get("agents", ())
                for agent in budget_bindings:
                    grant_id = agent.get("budget_grant_id")
                    delegation_status = agent.get("delegation_status")
                    budget_item = {
                        "orchestration_id": agent.get("orchestration_id"),
                        "agent_id": agent.get("agent_id"),
                        "budget_grant_id": grant_id,
                        "delegation_status": delegation_status,
                        "status": "NOT_CONFIGURED" if not grant_id else "UNKNOWN",
                    }
                    # A valid budget record does not restore revoked or
                    # unverifiable delegation authority. Never present budget
                    # capacity as operational when the Agent grant is inactive.
                    if delegation_status != "ACTIVE":
                        budget_item["status"] = "INACTIVE_OR_UNVERIFIABLE"
                    elif grant_id:
                        try:
                            budget = ledger.snapshot(grant_id=grant_id)
                            budget_item.update({
                                "status": "ACTIVE",
                                "limit": budget["limit"],
                                "used": budget["used"],
                                "reserved": budget["reserved"],
                                "remaining": {
                                    key: budget["limit"][key] - budget["used"][key] - budget["reserved"][key]
                                    for key in budget["limit"]
                                },
                            })
                        except Exception:
                            budget_item["status"] = "INACTIVE_OR_UNVERIFIABLE"
                    agent_budgets.append(budget_item)
                bad_budgets = sum(
                    item["status"] == "INACTIVE_OR_UNVERIFIABLE"
                    for item in agent_budgets
                )
                unconfigured_budgets = sum(
                    item["status"] == "NOT_CONFIGURED"
                    for item in agent_budgets
                )
                components["agent_budgets"] = self._component(
                    "DEGRADED" if bad_budgets or unconfigured_budgets else "HEALTHY",
                    agent_count=len(agent_budgets),
                    unverifiable_count=bad_budgets,
                    unconfigured_count=unconfigured_budgets,
                    agents=agent_budgets,
                )
                components["budget_ledger"] = self._component(
                    "HEALTHY" if exact_budget_binding else "DEGRADED",
                    audit_chain_verified=True,
                    audit_event_count=len(events),
                    exact_stop_controller_binding=exact_budget_binding,
                )
            except Exception as exc:
                components["budget_ledger"] = self._component(
                    "UNHEALTHY", audit_chain_verified=False, reason=type(exc).__name__
                )

        gateway = getattr(context, "runtime_execution_gateway", None)
        if gateway is None:
            components["execution_gateway"] = self._component("UNKNOWN", reason="not_bound")
        else:
            try:
                sealed = bool(gateway.is_sealed())
                binding_check = getattr(gateway, "is_bound_to_runtime_dependencies", None)
                if callable(binding_check) and all(
                    item is not None for item in (manager, stop_controller, ledger)
                ):
                    bound = bool(binding_check(
                        security_manager=manager,
                        stop_controller=stop_controller,
                        budget_ledger=ledger,
                    ))
                    status = "HEALTHY" if sealed and bound else "UNHEALTHY"
                    components["execution_gateway"] = self._component(
                        status, sealed=sealed, exact_runtime_bindings=bound
                    )
                else:
                    components["execution_gateway"] = self._component(
                        "UNKNOWN", sealed=sealed, reason="dependency_binding_unverifiable"
                    )
            except Exception as exc:
                components["execution_gateway"] = self._component(
                    "UNKNOWN", reason=type(exc).__name__
                )

        states = [item["status"] for item in components.values()]
        # A confirmed stop is the highest-priority operational signal. Keep
        # component-level UNKNOWN/UNHEALTHY evidence in the snapshot, but do
        # not let it hide the fact that execution is currently stopped.
        if "EMERGENCY_STOPPED" in states:
            overall = "EMERGENCY_STOPPED"
        elif "UNHEALTHY" in states:
            overall = "UNHEALTHY"
        elif "UNKNOWN" in states:
            overall = "UNKNOWN"
        elif "DEGRADED" in states:
            overall = "DEGRADED"
        else:
            overall = "HEALTHY"

        return {
            "schema_version": 1,
            "runtime_session_id": session_id,
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "overall_status": overall,
            "read_only": True,
            "components": components,
        }
