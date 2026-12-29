"""Tests for the read-only Runtime Authority Monitor."""
import unittest
from types import SimpleNamespace

from ENGINEERING.CORE.IMPLEMENTATION.authority_monitor import AuthorityMonitor


class AuthorityMonitorTests(unittest.TestCase):
    def setUp(self):
        self.manager = SimpleNamespace(health=lambda: "healthy")
        self.stop = SimpleNamespace(
            is_bound_to_budget_ledger=lambda ledger: ledger is self.ledger,
            status_snapshot=lambda: {
            "global_stop_active": False,
            "stopped_orchestrations": (),
            "registered_orchestrations": ("orch-1",),
            "durable_store_configured": True,
        })
        self.capability = SimpleNamespace(
            is_bound_to_security_manager=lambda manager: manager is self.manager,
            delegation_bindings_snapshot=lambda: ({
                "orchestration_id": "orch-1",
                "agent_id": "agent-alpha",
                "grant_id": "grant-alpha",
                "parent_orchestration_id": None,
                "budget_grant_id": "budget-alpha",
                "delegation_status": "ACTIVE",
                "task_id": "task-alpha",
                "expires_at": 2000000000,
                "depth": 0,
                "action_count": 2,
                "resource_count": 1,
                "can_delegate": False,
            },),
            health_snapshot=lambda **kwargs: {
            "session_active": True,
            "session_matches_runtime": True,
            "principal_matches_runtime": True,
            "security_manager_health": "healthy",
            "delegation_enabled": True,
            "delegation_audit_verified": True,
        },
            delegation_audit_snapshot=lambda: {
                "verified": True,
                "head_digest": "a" * 64,
                "event_count": 1,
                "events": (),
            },
        )
        self.ledger = SimpleNamespace(
            audit_events=lambda: [{"event_id": 1}],
            snapshot=lambda **kwargs: {
                "limit": {"compute_units": 100, "tool_calls": 10},
                "used": {"compute_units": 25, "tool_calls": 2},
                "reserved": {"compute_units": 5, "tool_calls": 1},
            },
        )
        self.gateway = SimpleNamespace(
            is_sealed=lambda: True,
            is_bound_to_runtime_dependencies=lambda **kwargs: True,
        )
        self.context = SimpleNamespace(
            metadata=SimpleNamespace(session_id="runtime-session"),
            authenticated_principal=SimpleNamespace(principal_id="operator-1"),
            security_manager=self.manager,
            emergency_stop_controller=self.stop,
            agent_capability_service=self.capability,
            agent_budget_ledger=self.ledger,
            runtime_execution_gateway=self.gateway,
        )

    def test_healthy_snapshot_uses_existing_bound_services(self):
        result = AuthorityMonitor(self.context).snapshot()
        self.assertEqual(result["overall_status"], "HEALTHY")
        self.assertTrue(result["read_only"])
        self.assertEqual(result["runtime_session_id"], "runtime-session")
        self.assertTrue(
            result["components"]["execution_gateway"]["exact_runtime_bindings"]
        )
        self.assertTrue(
            result["components"]["budget_ledger"]["audit_chain_verified"]
        )
        self.assertEqual(result["components"]["agent_authority"]["agent_count"], 1)
        self.assertEqual(
            result["components"]["agent_budgets"]["agents"][0]["remaining"],
            {"compute_units": 70, "tool_calls": 7},
        )

    def test_missing_service_is_unknown_not_healthy(self):
        self.context.agent_capability_service = None
        result = AuthorityMonitor(self.context).snapshot()
        self.assertEqual(result["overall_status"], "UNKNOWN")
        self.assertEqual(
            result["components"]["agent_capability_service"]["status"],
            "UNKNOWN",
        )

    def test_emergency_stop_is_reported_without_attempting_resume(self):
        resume_calls = []
        self.stop.status_snapshot = lambda: {
            "global_stop_active": True,
            "stopped_orchestrations": ("orch-1",),
            "registered_orchestrations": ("orch-1",),
            "durable_store_configured": True,
        }
        self.stop.resume = lambda **kwargs: resume_calls.append(kwargs)
        result = AuthorityMonitor(self.context).snapshot()
        self.assertEqual(result["overall_status"], "EMERGENCY_STOPPED")
        self.assertEqual(resume_calls, [])

    def test_audit_failure_is_unhealthy(self):
        self.ledger.audit_events = lambda: (_ for _ in ()).throw(OSError("tampered"))
        result = AuthorityMonitor(self.context).snapshot()
        self.assertEqual(result["overall_status"], "UNHEALTHY")
        self.assertFalse(
            result["components"]["budget_ledger"]["audit_chain_verified"]
        )

    def test_capability_security_manager_identity_mismatch_is_degraded(self):
        self.capability.is_bound_to_security_manager = lambda manager: False
        result = AuthorityMonitor(self.context).snapshot()
        self.assertEqual(
            result["components"]["agent_capability_service"]["status"],
            "DEGRADED",
        )
        self.assertFalse(
            result["components"]["agent_capability_service"]["exact_security_manager_binding"]
        )

    def test_budget_ledger_identity_mismatch_is_degraded(self):
        self.stop.is_bound_to_budget_ledger = lambda ledger: False
        result = AuthorityMonitor(self.context).snapshot()
        self.assertEqual(
            result["components"]["budget_ledger"]["status"],
            "DEGRADED",
        )
        self.assertFalse(
            result["components"]["budget_ledger"]["exact_stop_controller_binding"]
        )

    def test_revoked_or_expired_agent_grant_is_degraded(self):
        self.capability.delegation_bindings_snapshot = lambda: ({
            "orchestration_id": "orch-1",
            "agent_id": "agent-alpha",
            "grant_id": "grant-alpha",
            "parent_orchestration_id": None,
            "budget_grant_id": "budget-alpha",
            "delegation_status": "INACTIVE_OR_UNVERIFIABLE",
            "task_id": None,
            "expires_at": None,
            "depth": None,
            "action_count": None,
            "resource_count": None,
            "can_delegate": None,
        },)
        result = AuthorityMonitor(self.context).snapshot()
        self.assertEqual(
            result["components"]["agent_authority"]["status"],
            "DEGRADED",
        )
        self.assertEqual(
            result["components"]["agent_authority"]["inactive_or_unverifiable_count"],
            1,
        )

    def test_unverifiable_agent_budget_is_not_reported_as_active(self):
        self.ledger.snapshot = lambda **kwargs: (_ for _ in ()).throw(
            PermissionError("grant revoked")
        )
        result = AuthorityMonitor(self.context).snapshot()
        self.assertEqual(
            result["components"]["agent_budgets"]["status"],
            "DEGRADED",
        )
        self.assertEqual(
            result["components"]["agent_budgets"]["agents"][0]["status"],
            "INACTIVE_OR_UNVERIFIABLE",
        )

    def test_agent_without_budget_is_reported_as_not_configured_and_degraded(self):
        self.capability.delegation_bindings_snapshot = lambda: ({
            "orchestration_id": "orch-1",
            "agent_id": "agent-alpha",
            "grant_id": "grant-alpha",
            "parent_orchestration_id": None,
            "budget_grant_id": None,
            "delegation_status": "ACTIVE",
            "task_id": "task-alpha",
            "expires_at": 2000000000,
            "depth": 0,
            "action_count": 2,
            "resource_count": 1,
            "can_delegate": False,
        },)
        result = AuthorityMonitor(self.context).snapshot()
        self.assertEqual(
            result["components"]["agent_budgets"]["status"],
            "DEGRADED",
        )
        self.assertEqual(
            result["components"]["agent_budgets"]["unconfigured_count"],
            1,
        )
        self.assertEqual(
            result["components"]["agent_budgets"]["agents"][0]["status"],
            "NOT_CONFIGURED",
        )

    def test_gateway_binding_mismatch_is_unhealthy(self):
        self.gateway.is_bound_to_runtime_dependencies = lambda **kwargs: False
        result = AuthorityMonitor(self.context).snapshot()
        self.assertEqual(result["overall_status"], "UNHEALTHY")

    def test_emergency_stop_remains_top_level_signal_when_other_component_is_unknown(self):
        self.context.agent_capability_service = None
        self.stop.status_snapshot = lambda: {
            "global_stop_active": True,
            "stopped_orchestrations": ("orch-1",),
            "registered_orchestrations": ("orch-1",),
            "durable_store_configured": True,
        }
        result = AuthorityMonitor(self.context).snapshot()
        self.assertEqual(result["overall_status"], "EMERGENCY_STOPPED")
        self.assertEqual(
            result["components"]["agent_capability_service"]["status"],
            "UNKNOWN",
        )

    def test_inactive_delegation_never_exposes_active_budget(self):
        self.capability.delegation_bindings_snapshot = lambda: ({
            "orchestration_id": "orch-1",
            "agent_id": "agent-alpha",
            "grant_id": "grant-alpha",
            "parent_orchestration_id": None,
            "budget_grant_id": "budget-alpha",
            "delegation_status": "INACTIVE_OR_UNVERIFIABLE",
            "task_id": None,
            "expires_at": None,
            "depth": None,
            "action_count": None,
            "resource_count": None,
            "can_delegate": None,
        },)
        result = AuthorityMonitor(self.context).snapshot()
        item = result["components"]["agent_budgets"]["agents"][0]
        self.assertEqual(item["status"], "INACTIVE_OR_UNVERIFIABLE")
        self.assertEqual(item["delegation_status"], "INACTIVE_OR_UNVERIFIABLE")
        self.assertEqual(result["components"]["agent_budgets"]["unverifiable_count"], 1)

    def test_snapshot_v1_contract_is_versioned_timestamped_and_secret_free(self):
        from datetime import datetime

        result = AuthorityMonitor(self.context).snapshot()
        self.assertEqual(result["schema_version"], 1)
        self.assertTrue(result["read_only"])
        parsed = datetime.fromisoformat(result["observed_at"])
        self.assertIsNotNone(parsed.tzinfo)
        self.assertEqual(
            set(result),
            {
                "schema_version",
                "runtime_session_id",
                "observed_at",
                "overall_status",
                "read_only",
                "components",
            },
        )
        forbidden = {
            "token",
            "secret",
            "private_key",
            "signing_key",
            "credential",
            "authorization_header",
        }

        def assert_no_secret_fields(value):
            if isinstance(value, dict):
                for key, nested in value.items():
                    self.assertNotIn(key.lower(), forbidden)
                    assert_no_secret_fields(nested)
            elif isinstance(value, (list, tuple)):
                for nested in value:
                    assert_no_secret_fields(nested)

        assert_no_secret_fields(result)
        self.assertIn(
            result["overall_status"],
            {
                "HEALTHY",
                "DEGRADED",
                "UNHEALTHY",
                "UNKNOWN",
                "EMERGENCY_STOPPED",
            },
        )


if __name__ == "__main__":
    unittest.main()
