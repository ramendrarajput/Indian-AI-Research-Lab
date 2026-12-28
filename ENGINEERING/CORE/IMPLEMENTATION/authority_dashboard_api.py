"""Framework-neutral, read-only API for Authority Dashboard consumers.

This facade is deliberately not an HTTP server. Transport adapters must
authenticate callers and supply a policy-backed read authorization callback.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Mapping

from ENGINEERING.CORE.IMPLEMENTATION.authority_monitor import AuthorityMonitor


class AuthorityDashboardReadAPI:
    """Expose versioned authority evidence without control-plane operations."""

    def __init__(
        self,
        monitor: AuthorityMonitor,
        authorize_read: Callable[[Any], bool],
    ) -> None:
        if monitor is None:
            raise TypeError("AuthorityMonitor is required")
        if not callable(authorize_read):
            raise TypeError("authorize_read callback is required")
        self._monitor = monitor
        self._authorize_read = authorize_read

    def _read_snapshot(self, operator: Any) -> dict[str, Any]:
        try:
            permitted = self._authorize_read(operator)
        except Exception as exc:
            raise PermissionError("Authority dashboard read authorization failed") from exc
        if permitted is not True:
            raise PermissionError("Operator is not authorized to read authority status")
        snapshot = self._monitor.snapshot()
        if not isinstance(snapshot, Mapping):
            raise TypeError("AuthorityMonitor returned an invalid snapshot")
        if snapshot.get("schema_version") != 1 or snapshot.get("read_only") is not True:
            raise ValueError("Unsupported or unsafe Authority Monitor snapshot")
        # Return a detached JSON-compatible copy; callers cannot mutate any
        # object retained by the monitor or another dashboard response.
        return json.loads(json.dumps(snapshot, allow_nan=False))

    def get_snapshot(self, *, operator: Any) -> dict[str, Any]:
        """Return the complete version-1 snapshot after read authorization."""
        return self._read_snapshot(operator)

    def get_agent_report(self, *, operator: Any, agent_id: str) -> dict[str, Any]:
        """Return evidence for one Agent, preserving UNKNOWN and missing states."""
        if not isinstance(agent_id, str) or not agent_id.strip():
            raise ValueError("agent_id must be a non-empty string")
        snapshot = self._read_snapshot(operator)
        authority = snapshot["components"].get("agent_authority", {})
        budgets = snapshot["components"].get("agent_budgets", {})
        authority_matches = [
            item for item in authority.get("agents", [])
            if item.get("agent_id") == agent_id
        ]
        budget_matches = [
            item for item in budgets.get("agents", [])
            if item.get("agent_id") == agent_id
        ]
        if not authority_matches and not budget_matches:
            agent_status = "UNKNOWN"
        elif any(item.get("delegation_status") != "ACTIVE" for item in authority_matches):
            agent_status = "DEGRADED"
        elif any(item.get("status") != "ACTIVE" for item in budget_matches):
            agent_status = "DEGRADED"
        else:
            agent_status = "HEALTHY"
        return {
            "schema_version": snapshot["schema_version"],
            "runtime_session_id": snapshot["runtime_session_id"],
            "observed_at": snapshot["observed_at"],
            "overall_status": snapshot["overall_status"],
            "agent_id": agent_id,
            "agent_status": agent_status,
            "authority_records": authority_matches,
            "budget_records": budget_matches,
            "read_only": True,
        }

    def export_json(self, *, operator: Any, indent: int = 2) -> str:
        """Export the authorized snapshot as strict JSON."""
        if not isinstance(indent, int) or isinstance(indent, bool) or not 0 <= indent <= 8:
            raise ValueError("indent must be an integer between 0 and 8")
        return json.dumps(
            self._read_snapshot(operator),
            ensure_ascii=False,
            allow_nan=False,
            indent=indent,
            sort_keys=True,
        )
