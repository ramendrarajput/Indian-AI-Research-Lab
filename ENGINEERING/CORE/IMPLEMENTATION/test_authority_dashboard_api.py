"""Tests for the read-only Authority Dashboard API facade."""
import json
import unittest
from types import SimpleNamespace

from ENGINEERING.CORE.IMPLEMENTATION.authority_dashboard_api import (
    AuthorityDashboardReadAPI,
)


class AuthorityDashboardReadAPITests(unittest.TestCase):
    def setUp(self):
        self.snapshot = {
            "schema_version": 1,
            "runtime_session_id": "runtime-1",
            "observed_at": "2026-12-29T00:00:00+00:00",
            "overall_status": "HEALTHY",
            "read_only": True,
            "components": {
                "agent_authority": {
                    "status": "HEALTHY",
                    "agents": [{
                        "agent_id": "agent-a",
                        "orchestration_id": "orch-a",
                        "delegation_status": "ACTIVE",
                        "grant_id": "grant-a",
                    }],
                },
                "agent_budgets": {
                    "status": "HEALTHY",
                    "agents": [{
                        "agent_id": "agent-a",
                        "status": "ACTIVE",
                        "remaining": {"tool_calls": 4},
                    }],
                },
            },
        }
        self.monitor = SimpleNamespace(snapshot=lambda: self.snapshot)
        self.api = AuthorityDashboardReadAPI(
            self.monitor, authorize_read=lambda operator: operator == "operator"
        )

    def test_snapshot_requires_authorization_and_returns_detached_copy(self):
        result = self.api.get_snapshot(operator="operator")
        result["components"]["agent_authority"]["agents"].clear()
        self.assertEqual(len(self.snapshot["components"]["agent_authority"]["agents"]), 1)
        with self.assertRaises(PermissionError):
            self.api.get_snapshot(operator="intruder")

    def test_agent_report_returns_only_matching_agent(self):
        result = self.api.get_agent_report(operator="operator", agent_id="agent-a")
        self.assertEqual(result["agent_status"], "HEALTHY")
        self.assertEqual(len(result["authority_records"]), 1)
        self.assertEqual(len(result["budget_records"]), 1)
        self.assertTrue(result["read_only"])

    def test_unknown_agent_is_not_reported_healthy(self):
        result = self.api.get_agent_report(operator="operator", agent_id="missing")
        self.assertEqual(result["agent_status"], "UNKNOWN")
        self.assertEqual(result["authority_records"], [])

    def test_inactive_delegation_degrades_agent_report(self):
        self.snapshot["components"]["agent_authority"]["agents"][0]["delegation_status"] = "REVOKED"
        result = self.api.get_agent_report(operator="operator", agent_id="agent-a")
        self.assertEqual(result["agent_status"], "DEGRADED")

    def test_export_is_strict_json_and_authorized(self):
        payload = self.api.export_json(operator="operator")
        self.assertEqual(json.loads(payload)["schema_version"], 1)
        with self.assertRaises(PermissionError):
            self.api.export_json(operator="intruder")

    def test_rejects_unsupported_or_non_read_only_snapshot(self):
        self.snapshot["schema_version"] = 2
        with self.assertRaises(ValueError):
            self.api.get_snapshot(operator="operator")

    def test_rejects_blank_agent_id_and_invalid_indent(self):
        with self.assertRaises(ValueError):
            self.api.get_agent_report(operator="operator", agent_id=" ")
        with self.assertRaises(ValueError):
            self.api.export_json(operator="operator", indent=99)

    def test_budget_record_without_authority_record_is_degraded(self):
        self.snapshot["components"]["agent_authority"]["agents"] = []
        result = self.api.get_agent_report(operator="operator", agent_id="agent-a")
        self.assertEqual(result["agent_status"], "DEGRADED")
        self.assertEqual(result["authority_records"], [])
        self.assertEqual(len(result["budget_records"]), 1)

    def test_authority_record_without_budget_record_is_degraded(self):
        self.snapshot["components"]["agent_budgets"]["agents"] = []
        result = self.api.get_agent_report(operator="operator", agent_id="agent-a")
        self.assertEqual(result["agent_status"], "DEGRADED")
        self.assertEqual(len(result["authority_records"]), 1)
        self.assertEqual(result["budget_records"], [])

    def test_duplicate_authority_records_are_ambiguous_and_degraded(self):
        duplicate = dict(self.snapshot["components"]["agent_authority"]["agents"][0])
        self.snapshot["components"]["agent_authority"]["agents"].append(duplicate)
        result = self.api.get_agent_report(operator="operator", agent_id="agent-a")
        self.assertEqual(result["agent_status"], "DEGRADED")

    def test_authorization_callback_exception_denies_read(self):
        def broken_authorizer(operator):
            raise RuntimeError("policy backend unavailable")
        api = AuthorityDashboardReadAPI(self.monitor, authorize_read=broken_authorizer)
        with self.assertRaises(PermissionError):
            api.get_snapshot(operator="operator")

    def test_delegation_tree_builds_parent_child_hierarchy(self):
        self.snapshot["components"]["agent_authority"]["agents"] = [
            {
                "orchestration_id": "root",
                "agent_id": "agent-root",
                "grant_id": "grant-root",
                "parent_orchestration_id": None,
                "delegation_status": "ACTIVE",
                "depth": 0,
                "expires_at": 2000000000,
            },
            {
                "orchestration_id": "child",
                "agent_id": "agent-child",
                "grant_id": "grant-child",
                "parent_orchestration_id": "root",
                "delegation_status": "ACTIVE",
                "depth": 1,
                "expires_at": 2000000000,
            },
        ]
        result = self.api.get_delegation_tree(operator="operator")
        self.assertEqual(result["tree_status"], "HEALTHY")
        self.assertEqual(result["roots"][0]["orchestration_id"], "root")
        self.assertEqual(result["roots"][0]["children"][0]["orchestration_id"], "child")

    def test_delegation_tree_reports_orphaned_parent(self):
        self.snapshot["components"]["agent_authority"]["agents"] = [{
            "orchestration_id": "child",
            "agent_id": "agent-child",
            "grant_id": "grant-child",
            "parent_orchestration_id": "missing-parent",
            "delegation_status": "ACTIVE",
        }]
        result = self.api.get_delegation_tree(operator="operator")
        self.assertEqual(result["tree_status"], "DEGRADED")
        self.assertEqual(result["orphaned_or_ambiguous_orchestrations"], ["child"])
        self.assertEqual(result["roots"], [])

    def test_delegation_tree_detects_cycle(self):
        self.snapshot["components"]["agent_authority"]["agents"] = [
            {"orchestration_id": "a", "agent_id": "agent-a", "parent_orchestration_id": "b"},
            {"orchestration_id": "b", "agent_id": "agent-b", "parent_orchestration_id": "a"},
        ]
        result = self.api.get_delegation_tree(operator="operator")
        self.assertEqual(result["tree_status"], "DEGRADED")
        self.assertEqual(result["cycle_orchestration_ids"], ["a", "b"])

    def test_delegation_tree_requires_read_authorization(self):
        with self.assertRaises(PermissionError):
            self.api.get_delegation_tree(operator="intruder")

    def test_revocation_impact_includes_descendant_orchestrations_and_budgets(self):
        self.snapshot["components"]["agent_authority"]["agents"] = [
            {
                "orchestration_id": "root", "agent_id": "agent-root",
                "grant_id": "grant-root", "parent_orchestration_id": None,
                "budget_grant_id": "budget-root", "delegation_status": "ACTIVE",
            },
            {
                "orchestration_id": "child", "agent_id": "agent-child",
                "grant_id": "grant-child", "parent_orchestration_id": "root",
                "budget_grant_id": "budget-child", "delegation_status": "ACTIVE",
            },
            {
                "orchestration_id": "grandchild", "agent_id": "agent-grandchild",
                "grant_id": "grant-grandchild", "parent_orchestration_id": "child",
                "budget_grant_id": "budget-grandchild", "delegation_status": "ACTIVE",
            },
        ]
        result = self.api.get_revocation_impact(operator="operator", grant_id="grant-root")
        self.assertEqual(result["impact_status"], "HEALTHY")
        self.assertEqual(result["affected_count"], 3)
        self.assertEqual(result["affected_agent_ids"], ["agent-child", "agent-grandchild", "agent-root"])
        self.assertEqual(result["affected_budget_grant_ids"], [
            "budget-child", "budget-grandchild", "budget-root"
        ])
        self.assertFalse(result["mutation_performed"])

    def test_revocation_impact_of_unknown_grant_is_unknown(self):
        result = self.api.get_revocation_impact(operator="operator", grant_id="missing")
        self.assertEqual(result["target_grant_status"], "UNKNOWN")
        self.assertEqual(result["impact_status"], "DEGRADED")
        self.assertEqual(result["affected_count"], 0)

    def test_revocation_impact_requires_authorization(self):
        with self.assertRaises(PermissionError):
            self.api.get_revocation_impact(operator="intruder", grant_id="grant-a")

    def test_revocation_impact_rejects_blank_grant_id(self):
        with self.assertRaises(ValueError):
            self.api.get_revocation_impact(operator="operator", grant_id=" ")

    def test_audit_timeline_returns_verified_events_newest_first(self):
        self.snapshot["components"]["delegation_audit"] = {
            "status": "HEALTHY",
            "verified": True,
            "head_digest": "f" * 64,
            "event_count": 2,
            "events": [
                {
                    "event_id": 1, "event_type": "GRANT_REGISTERED",
                    "grant_id": "grant-a", "parent_grant_id": None,
                    "occurred_at": "2026-12-28T10:00:00+00:00",
                    "previous_digest": "0" * 64, "event_digest": "a" * 64,
                },
                {
                    "event_id": 2, "event_type": "GRANT_REVOKED",
                    "grant_id": "grant-a", "parent_grant_id": None,
                    "occurred_at": "2026-12-28T11:00:00+00:00",
                    "previous_digest": "a" * 64, "event_digest": "f" * 64,
                },
            ],
        }
        result = self.api.get_audit_timeline(operator="operator", grant_id="grant-a")
        self.assertEqual(result["audit_status"], "VERIFIED")
        self.assertEqual([item["event_id"] for item in result["events"]], [2, 1])
        self.assertTrue(result["read_only"])

    def test_audit_timeline_fails_closed_when_integrity_is_unverified(self):
        self.snapshot["components"]["delegation_audit"] = {
            "status": "UNHEALTHY", "verified": False,
            "reason": "PermissionError",
        }
        result = self.api.get_audit_timeline(operator="operator")
        self.assertEqual(result["audit_status"], "UNKNOWN")
        self.assertEqual(result["events"], [])
        self.assertIsNone(result["head_digest"])

    def test_audit_timeline_filters_grant_and_limits_results(self):
        self.snapshot["components"]["delegation_audit"] = {
            "status": "HEALTHY", "verified": True,
            "head_digest": "f" * 64, "event_count": 3,
            "events": [
                {"event_id": 1, "event_type": "GRANT_REGISTERED", "grant_id": "g1", "parent_grant_id": None},
                {"event_id": 2, "event_type": "GRANT_REGISTERED", "grant_id": "g2", "parent_grant_id": "g1"},
                {"event_id": 3, "event_type": "GRANT_REVOKED", "grant_id": "g3", "parent_grant_id": "g2"},
            ],
        }
        result = self.api.get_audit_timeline(operator="operator", grant_id="g1", limit=1)
        self.assertEqual(result["returned_count"], 1)
        self.assertEqual(result["events"][0]["event_id"], 2)

    def test_audit_timeline_rejects_invalid_filter_and_limit(self):
        with self.assertRaises(ValueError):
            self.api.get_audit_timeline(operator="operator", grant_id=" ")
        with self.assertRaises(ValueError):
            self.api.get_audit_timeline(operator="operator", limit=0)


if __name__ == "__main__":
    unittest.main()
