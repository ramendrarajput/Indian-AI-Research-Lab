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
        elif len(authority_matches) != 1 or len(budget_matches) != 1:
            # A healthy per-Agent view requires exactly one independently
            # verified authority record and one budget record. Partial or
            # ambiguous observations must never be promoted to HEALTHY.
            agent_status = "DEGRADED"
        elif authority_matches[0].get("delegation_status") != "ACTIVE":
            agent_status = "DEGRADED"
        elif budget_matches[0].get("status") != "ACTIVE":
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


    def get_delegation_tree(self, *, operator: Any) -> dict[str, Any]:
        """Return a deterministic, read-only forest from observed orchestration bindings.

        Missing parents, duplicate orchestration IDs, and cycles are reported
        explicitly; the method never repairs or mutates the underlying graph.
        """
        snapshot = self._read_snapshot(operator)
        authority = snapshot["components"].get("agent_authority", {})
        raw_agents = authority.get("agents", [])
        if not isinstance(raw_agents, list):
            raise ValueError("Agent authority records must be a list")

        by_id: dict[str, dict[str, Any]] = {}
        duplicates: set[str] = set()
        for item in raw_agents:
            if not isinstance(item, Mapping):
                raise ValueError("Agent authority record must be an object")
            orchestration_id = item.get("orchestration_id")
            if not isinstance(orchestration_id, str) or not orchestration_id.strip():
                continue
            if orchestration_id in by_id:
                duplicates.add(orchestration_id)
            else:
                by_id[orchestration_id] = dict(item)

        parent_of = {
            key: value.get("parent_orchestration_id")
            for key, value in by_id.items()
        }
        cycles: set[str] = set()
        for start in by_id:
            order: list[str] = []
            positions: dict[str, int] = {}
            current: Any = start
            while isinstance(current, str) and current in by_id:
                if current in positions:
                    cycles.update(order[positions[current]:])
                    break
                if current in order:
                    break
                positions[current] = len(order)
                order.append(current)
                current = parent_of.get(current)

        nodes = {
            key: {
                "orchestration_id": key,
                "agent_id": item.get("agent_id"),
                "grant_id": item.get("grant_id"),
                "delegation_status": item.get("delegation_status", "UNKNOWN"),
                "parent_orchestration_id": parent_of.get(key),
                "depth": item.get("depth"),
                "expires_at": item.get("expires_at"),
                "children": [],
            }
            for key, item in by_id.items()
        }
        roots: list[dict[str, Any]] = []
        orphan_ids: list[str] = []
        for key, node in nodes.items():
            parent_id = node["parent_orchestration_id"]
            if key in cycles or key in duplicates:
                continue
            if parent_id is None:
                roots.append(node)
            elif parent_id not in nodes:
                node["tree_status"] = "ORPHANED"
                orphan_ids.append(key)
            elif parent_id in cycles or parent_id in duplicates:
                node["tree_status"] = "PARENT_AMBIGUOUS"
                orphan_ids.append(key)
            else:
                nodes[parent_id]["children"].append(node)

        for node in nodes.values():
            node["children"].sort(key=lambda child: child["orchestration_id"])
        roots.sort(key=lambda node: node["orchestration_id"])
        status = "HEALTHY"
        if duplicates or cycles or orphan_ids:
            status = "DEGRADED"
        if not raw_agents and authority.get("status") == "UNKNOWN":
            status = "UNKNOWN"
        return {
            "schema_version": snapshot["schema_version"],
            "runtime_session_id": snapshot["runtime_session_id"],
            "observed_at": snapshot["observed_at"],
            "overall_status": snapshot["overall_status"],
            "tree_status": status,
            "roots": roots,
            "orphaned_or_ambiguous_orchestrations": sorted(orphan_ids),
            "duplicate_orchestration_ids": sorted(duplicates),
            "cycle_orchestration_ids": sorted(cycles),
            "read_only": True,
        }


    def get_revocation_impact(self, *, operator: Any, grant_id: str) -> dict[str, Any]:
        """Estimate affected observed descendants without performing revocation.

        This is a projection of the current snapshot, not a registry mutation
        or guarantee about future execution state.
        """
        if not isinstance(grant_id, str) or not grant_id.strip():
            raise ValueError("grant_id must be a non-empty string")
        snapshot = self._read_snapshot(operator)
        authority = snapshot["components"].get("agent_authority", {})
        raw_agents = authority.get("agents", [])
        if not isinstance(raw_agents, list):
            raise ValueError("Agent authority records must be a list")
        records = [dict(item) for item in raw_agents if isinstance(item, Mapping)]
        target_records = [item for item in records if item.get("grant_id") == grant_id]
        if not target_records:
            target_status = "UNKNOWN"
            affected = []
            graph_status = "UNKNOWN" if authority.get("status") == "UNKNOWN" else "DEGRADED"
        else:
            target_status = (
                "ACTIVE" if all(item.get("delegation_status") == "ACTIVE"
                                for item in target_records)
                else "INACTIVE_OR_UNVERIFIABLE"
            )
            by_orchestration: dict[str, dict[str, Any]] = {}
            duplicate_ids: set[str] = set()
            for item in records:
                oid = item.get("orchestration_id")
                if not isinstance(oid, str) or not oid.strip():
                    continue
                if oid in by_orchestration:
                    duplicate_ids.add(oid)
                else:
                    by_orchestration[oid] = item
            target_oids = {
                item.get("orchestration_id") for item in target_records
                if isinstance(item.get("orchestration_id"), str)
            }
            children: dict[str, list[str]] = {}
            for oid, item in by_orchestration.items():
                parent = item.get("parent_orchestration_id")
                if isinstance(parent, str):
                    children.setdefault(parent, []).append(oid)
            affected_oids: set[str] = set(target_oids)
            pending = list(target_oids)
            while pending:
                parent = pending.pop()
                for child in children.get(parent, []):
                    if child not in affected_oids:
                        affected_oids.add(child)
                        pending.append(child)
            affected = [
                by_orchestration[oid] for oid in sorted(affected_oids)
                if oid in by_orchestration
            ]
            graph_status = "DEGRADED" if duplicate_ids else "HEALTHY"
            # A descendant with a missing parent or ambiguous duplicate identity
            # makes the observed impact incomplete.
            if any(
                item.get("parent_orchestration_id") is not None
                and item.get("parent_orchestration_id") not in by_orchestration
                for item in affected
            ):
                graph_status = "DEGRADED"
            if any(item.get("orchestration_id") in duplicate_ids for item in affected):
                graph_status = "DEGRADED"

        budget_ids = sorted({
            item.get("budget_grant_id") for item in affected
            if isinstance(item.get("budget_grant_id"), str)
            and item.get("budget_grant_id").strip()
        })
        return {
            "schema_version": snapshot["schema_version"],
            "runtime_session_id": snapshot["runtime_session_id"],
            "observed_at": snapshot["observed_at"],
            "overall_status": snapshot["overall_status"],
            "requested_grant_id": grant_id,
            "target_grant_status": target_status,
            "impact_status": graph_status,
            "affected_orchestration_ids": sorted({
                item["orchestration_id"] for item in affected
                if isinstance(item.get("orchestration_id"), str)
            }),
            "affected_agent_ids": sorted({
                item["agent_id"] for item in affected
                if isinstance(item.get("agent_id"), str)
            }),
            "affected_budget_grant_ids": budget_ids,
            "affected_count": len(affected),
            "mutation_performed": False,
            "read_only": True,
        }


    def get_audit_timeline(
        self, *, operator: Any, grant_id: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Return verified delegation audit events, newest first, read-only."""
        if grant_id is not None and (
            not isinstance(grant_id, str) or not grant_id.strip()
        ):
            raise ValueError("grant_id must be a non-empty string when supplied")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 500:
            raise ValueError("limit must be an integer between 1 and 500")
        snapshot = self._read_snapshot(operator)
        audit = snapshot["components"].get("delegation_audit", {})
        if audit.get("verified") is not True:
            return {
                "schema_version": snapshot["schema_version"],
                "runtime_session_id": snapshot["runtime_session_id"],
                "observed_at": snapshot["observed_at"],
                "audit_status": "UNKNOWN",
                "reason": audit.get("reason", "audit_integrity_not_verified"),
                "head_digest": None,
                "event_count": None,
                "events": [],
                "read_only": True,
            }
        events = audit.get("events", [])
        if not isinstance(events, (list, tuple)):
            raise ValueError("verified audit events must be a sequence")
        selected = [
            dict(item) for item in events
            if isinstance(item, Mapping)
            and (grant_id is None or item.get("grant_id") == grant_id
                 or item.get("parent_grant_id") == grant_id)
        ]
        selected.sort(key=lambda item: item.get("event_id", -1), reverse=True)
        return {
            "schema_version": snapshot["schema_version"],
            "runtime_session_id": snapshot["runtime_session_id"],
            "observed_at": snapshot["observed_at"],
            "audit_status": "VERIFIED",
            "head_digest": audit.get("head_digest"),
            "event_count": audit.get("event_count"),
            "returned_count": min(len(selected), limit),
            "events": selected[:limit],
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
