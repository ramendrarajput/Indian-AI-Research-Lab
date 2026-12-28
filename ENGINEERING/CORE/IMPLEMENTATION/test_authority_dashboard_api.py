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


if __name__ == "__main__":
    unittest.main()
