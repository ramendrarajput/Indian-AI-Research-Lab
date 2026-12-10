import tempfile
import unittest
from pathlib import Path

from ENGINEERING.CORE.IMPLEMENTATION.runtime_context import RuntimeContext
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import (
    PolicyRule, Principal, SecurityManager,
)
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.dimensional_analysis import quantity
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_validation_history import (
    SQLiteScientificValidationHistory,
)


class RuntimeScientificRevalidationServiceTests(unittest.TestCase):
    def test_runtime_binds_service_only_after_protected_history(self):
        principal_id = "agent:revalidation"
        principal = Principal(
            principal_id,
            frozenset({
                "scientific_validation.history.append",
                "scientific_validation.history.read",
                "scientific_validation.history.verify",
            }),
            authenticated=True,
        )
        rules = [
            PolicyRule(principal_id, "scientific_validation.history.append", "*"),
            # The service creates a fresh event ID, so the test grants read
            # access to this principal across event resources explicitly.
            PolicyRule(principal_id, "scientific_validation.history.read", "*"),
        ]
        manager = SecurityManager(rules=rules)
        manager.initialize()
        context = RuntimeContext()
        context.security_manager = manager
        context.authenticated_principal = principal

        def loader(model_id):
            return {
                "model_id": model_id,
                "variables": {"x": quantity("2", "m")},
                "equations": [{"equation_id": "eq-1", "lhs": "x", "rhs": "x"}],
            }

        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(RuntimeError):
                context.bind_scientific_revalidation_service(model_loader=loader)
            raw_history = SQLiteScientificValidationHistory(Path(directory) / "history.db")
            history = context.bind_scientific_validation_history_access(
                history=raw_history, principal=principal,
                audit_database=Path(directory) / "access.db",
            )
            service = context.bind_scientific_revalidation_service(
                model_loader=loader,
            )
            self.assertIs(context.resolve("scientific_revalidation_service"), service)
            result = service({
                "model_id": "model-1", "execution_authorized": False,
            })
            self.assertEqual(result["pipeline_status"], "completed")
            self.assertTrue(raw_history.verify_chain("model-1")["valid"])
            self.assertEqual(history.get_event(result["history_event_id"])["model_id"], "model-1")


if __name__ == "__main__":
    unittest.main()
