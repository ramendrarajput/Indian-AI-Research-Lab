import tempfile
import unittest
from pathlib import Path

from ENGINEERING.AGENTS.resource_budget import BudgetExceeded, UsageLedger


class UsageLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ledger = UsageLedger(Path(self.temp.name) / "usage.sqlite3", daily_units=5)

    def tearDown(self):
        self.temp.cleanup()

    def test_single_specialist_requests_are_unlimited_and_do_not_consume_units(self):
        for _ in range(20):
            result = self.ledger.reserve("browser-principal", "single")
            self.assertEqual(result["reserved_units"], 0)
        status = self.ledger.status("browser-principal")
        self.assertEqual(status["used_units"], 0)
        self.assertEqual(status["remaining_units"], 5)

    def test_multi_agent_workflow_costs_three_units(self):
        result = self.ledger.reserve("browser-principal", "multi_agent")
        self.assertEqual(result["reserved_units"], 3)
        self.assertEqual(self.ledger.status("browser-principal")["remaining_units"], 2)

    def test_free_budget_rejects_request_without_enough_units(self):
        self.ledger.reserve("browser-principal", "multi_agent")
        self.ledger.reserve("browser-principal", "multi_agent")
        with self.assertRaises(BudgetExceeded) as caught:
            self.ledger.reserve("browser-principal", "multi_agent")
        self.assertEqual(caught.exception.remaining, 0)
        self.assertEqual(self.ledger.status("browser-principal")["used_units"], 6)

    def test_byok_does_not_consume_free_allowance(self):
        self.ledger.reserve("browser-principal", "multi_agent", byok=True)
        self.assertEqual(self.ledger.status("browser-principal")["used_units"], 0)
        self.ledger.reserve("browser-principal", "single")
        self.assertEqual(self.ledger.status("browser-principal")["remaining_units"], 5)

    def test_usage_is_isolated_by_principal(self):
        self.ledger.reserve("first-user", "multi_agent")
        self.assertEqual(self.ledger.status("second-user")["used_units"], 0)

    def test_unknown_workflow_is_rejected(self):
        with self.assertRaises(ValueError):
            self.ledger.reserve("browser-principal", "unbounded")


if __name__ == "__main__":
    unittest.main()
