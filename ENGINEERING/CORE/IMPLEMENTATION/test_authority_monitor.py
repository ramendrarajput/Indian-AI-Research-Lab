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
            health_snapshot=lambda **kwargs: {
            "session_active": True,
            "session_matches_runtime": True,
            "principal_matches_runtime": True,
            "security_manager_health": "healthy",
            "delegation_enabled": True,
            "delegation_audit_verified": True,
        })
        self.ledger = SimpleNamespace(audit_events=lambda: [{"event_id": 1}])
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

    def test_gateway_binding_mismatch_is_unhealthy(self):
        self.gateway.is_bound_to_runtime_dependencies = lambda **kwargs: False
        result = AuthorityMonitor(self.context).snapshot()
        self.assertEqual(result["overall_status"], "UNHEALTHY")


if __name__ == "__main__":
    unittest.main()
