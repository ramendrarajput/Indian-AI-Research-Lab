"""Focused tests for the unified secure Agent execution boundary."""
import tempfile
import unittest
from pathlib import Path

from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_context import OrchestrationContext
from ENGINEERING.AGENTS.ORCHESTRATION.emergency_stop_controller import EmergencyStopController
from ENGINEERING.AGENTS.ORCHESTRATION.secure_agent_executor import SecureAgentExecutor, SecureExecutionError
from ENGINEERING.CORE.IMPLEMENTATION.agent_budget_ledger import AgentResourceBudget, SQLiteAgentBudgetLedger
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import Principal, PolicyRule, SecurityManager


class SecureAgentExecutorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.ledger = SQLiteAgentBudgetLedger(database=root / "budget.sqlite")
        self.ledger.register_root(
            grant_id="budget:root",
            budget=AgentResourceBudget(100, 100, 100, 100000),
        )
        self.context = OrchestrationContext(orchestration_id="orch:secure-test")
        self.controller = EmergencyStopController(
            authorize_stop=lambda **_: True,
            authorize_resume=lambda **_: True,
            budget_ledger=self.ledger,
        )
        self.controller.register(self.context, budget_grant_id="budget:root")
        self.security = SecurityManager(rules=[
            PolicyRule(principal_id="principal:test", action="tool.calculate", resource="calculator:add")
        ])
        self.security.initialize()
        self.principal = Principal(
            principal_id="principal:test",
            permissions=frozenset({"tool.calculate"}),
            authenticated=True,
        )
        self.executor = SecureAgentExecutor(
            security_manager=self.security,
            stop_controller=self.controller,
            budget_ledger=self.ledger,
            journal_path=root / "execution.sqlite",
        )

    def tearDown(self):
        self.temp.cleanup()

    def execute(self, execution_id, operation, action="tool.calculate"):
        return self.executor.execute(
            execution_id=execution_id,
            context=self.context,
            principal=self.principal,
            action=action,
            resource="calculator:add",
            amount=AgentResourceBudget(1, 1, 0, 0),
            operation=operation,
            request_fingerprint={"left": 2, "right": 3},
        )

    def test_executor_rejects_budget_ledger_not_bound_to_stop_controller(self):
        other_ledger = SQLiteAgentBudgetLedger(
            database=Path(self.temp.name) / "other-budget.sqlite"
        )
        other_ledger.register_root(
            grant_id="budget:other",
            budget=AgentResourceBudget(100, 100, 100, 100000),
        )
        with self.assertRaisesRegex(SecureExecutionError, "exact ledger"):
            SecureAgentExecutor(
                security_manager=self.security,
                stop_controller=self.controller,
                budget_ledger=other_ledger,
                journal_path=Path(self.temp.name) / "mismatched.sqlite",
            )

    def test_authorized_operation_executes_and_is_journaled(self):
        calls = []
        result = self.execute("exec:1", lambda: calls.append("ran") or 5)
        self.assertEqual(result, 5)
        self.assertEqual(calls, ["ran"])
        self.assertEqual(self.executor.execution_status("exec:1"), "completed")

    def test_duplicate_execution_id_is_rejected_without_second_side_effect(self):
        calls = []
        self.execute("exec:duplicate", lambda: calls.append("ran"))
        with self.assertRaisesRegex(SecureExecutionError, "replay denied"):
            self.execute("exec:duplicate", lambda: calls.append("ran"))
        self.assertEqual(calls, ["ran"])

    def test_denied_sael_decision_never_invokes_operation(self):
        calls = []
        with self.assertRaises(SecureExecutionError):
            self.execute("exec:denied", lambda: calls.append("ran"), action="tool.delete")
        self.assertEqual(calls, [])
        self.assertEqual(self.executor.execution_status("exec:denied"), "denied")

    def test_noncanonical_fingerprint_is_rejected_before_execution(self):
        calls = []
        with self.assertRaisesRegex(SecureExecutionError, "canonical JSON"):
            self.executor.execute(
                execution_id="exec:opaque-fingerprint",
                context=self.context,
                principal=self.principal,
                action="tool.calculate",
                resource="calculator:add",
                amount=AgentResourceBudget(1, 1, 0, 0),
                operation=lambda: calls.append("ran"),
                request_fingerprint={"opaque": object()},
            )
        self.assertEqual(calls, [])
        self.assertIsNone(self.executor.execution_status("exec:opaque-fingerprint"))

    def test_noncanonical_result_is_marked_uncertain_and_not_replayed(self):
        with self.assertRaisesRegex(SecureExecutionError, "marked uncertain"):
            self.execute("exec:opaque-result", lambda: {"opaque": object()})
        self.assertEqual(self.executor.execution_status("exec:opaque-result"), "uncertain")
        with self.assertRaises(SecureExecutionError):
            self.execute("exec:opaque-result", lambda: 123)

    def test_uncertain_operation_is_not_replayed(self):
        calls = []
        def fail_after_possible_side_effect():
            calls.append("ran")
            raise RuntimeError("provider response lost")
        with self.assertRaisesRegex(RuntimeError, "provider response lost"):
            self.execute("exec:uncertain", fail_after_possible_side_effect)
        self.assertEqual(self.executor.execution_status("exec:uncertain"), "uncertain")
        with self.assertRaises(SecureExecutionError):
            self.execute("exec:uncertain", lambda: calls.append("replayed"))
        self.assertEqual(calls, ["ran"])


if __name__ == "__main__":
    unittest.main()
