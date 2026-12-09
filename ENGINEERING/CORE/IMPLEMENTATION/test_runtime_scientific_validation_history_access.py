import tempfile
import unittest
from pathlib import Path

from ENGINEERING.CORE.IMPLEMENTATION.runtime_context import RuntimeContext
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import PolicyRule, Principal, SecurityManager
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_validation_history import SQLiteScientificValidationHistory


class RuntimeScientificValidationHistoryAccessTests(unittest.TestCase):
    def build_context(self, *, rules):
        context = RuntimeContext()
        principal = Principal(
            "agent:scientific-history",
            frozenset({
                "scientific_validation.history.append",
                "scientific_validation.history.read",
                "scientific_validation.history.verify",
            }),
            authenticated=True,
        )
        manager = SecurityManager(rules=rules)
        manager.initialize()
        context.security_manager = manager
        context.authenticated_principal = principal
        return context, principal

    def test_runtime_binds_trusted_principal_and_durable_audit(self):
        principal_id = "agent:scientific-history"
        rules = [
            PolicyRule(principal_id, "scientific_validation.history.append",
                       "scientific-validation/model/model-1/event/*"),
            PolicyRule(principal_id, "scientific_validation.history.read",
                       "scientific-validation/model/model-1/history"),
            PolicyRule(principal_id, "scientific_validation.history.read",
                       "scientific-validation/event/event-1"),
            PolicyRule(principal_id, "scientific_validation.history.verify",
                       "scientific-validation/model/model-1/integrity"),
        ]
        context, principal = self.build_context(rules=rules)
        with tempfile.TemporaryDirectory() as directory:
            history = SQLiteScientificValidationHistory(Path(directory) / "history.db")
            facade = context.bind_scientific_validation_history_access(
                history=history, principal=principal,
                audit_database=Path(directory) / "access.db",
            )
            report = {"model_id": "model-1", "status": "validated_for_supplied_values"}
            facade.append_report(report, event_id="event-1")
            self.assertEqual(facade.get_event("event-1")["report"], report)
            self.assertEqual(len(facade.list_events("model-1")), 1)
            self.assertTrue(facade.verify_chain("model-1")["valid"])
            self.assertIs(context.resolve("scientific_validation_history_gateway"), facade)
            audit = context.resolve("scientific_validation_history_access_audit_store")
            self.assertEqual(len(audit.list_records(principal_id=principal_id)), 4)

    def test_runtime_rejects_spoofed_principal(self):
        context, principal = self.build_context(rules=[])
        spoofed = Principal("agent:spoofed", frozenset(), authenticated=True)
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(PermissionError):
                context.bind_scientific_validation_history_access(
                    history=SQLiteScientificValidationHistory(Path(directory) / "history.db"),
                    principal=spoofed,
                    audit_database=Path(directory) / "access.db",
                )

    def test_runtime_denies_without_policy_and_records_denial(self):
        context, principal = self.build_context(rules=[])
        with tempfile.TemporaryDirectory() as directory:
            history = SQLiteScientificValidationHistory(Path(directory) / "history.db")
            facade = context.bind_scientific_validation_history_access(
                history=history, principal=principal,
                audit_database=Path(directory) / "access.db",
            )
            with self.assertRaises(PermissionError):
                facade.list_events("model-1")
            audit = context.resolve("scientific_validation_history_access_audit_store")
            records = audit.list_records()
            self.assertEqual(len(records), 1)
            self.assertFalse(records[0].allowed)

    def test_runtime_requires_healthy_security_manager(self):
        context = RuntimeContext()
        principal = Principal("agent:test", frozenset(), authenticated=True)
        context.authenticated_principal = principal
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(RuntimeError):
                context.bind_scientific_validation_history_access(
                    history=SQLiteScientificValidationHistory(Path(directory) / "history.db"),
                    principal=principal,
                    audit_database=Path(directory) / "access.db",
                )


if __name__ == "__main__":
    unittest.main()
