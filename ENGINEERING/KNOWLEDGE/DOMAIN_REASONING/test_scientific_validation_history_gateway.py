import tempfile
import unittest
from pathlib import Path

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_validation_history import (
    SQLiteScientificValidationHistory,
)
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_validation_history_gateway import (
    AuthorizedScientificValidationHistory,
    SQLiteScientificHistoryAccessAuditStore,
)


class TestScientificValidationHistoryGateway(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.history = SQLiteScientificValidationHistory(Path(self.temp.name) / "history.db")
        self.audit = SQLiteScientificHistoryAccessAuditStore(Path(self.temp.name) / "access.db")
        self.decisions = []

    def gateway(self, allowed=True, audit_sink=None):
        def authorize(**request):
            self.decisions.append(request)
            return allowed
        return AuthorizedScientificValidationHistory(
            history=self.history, principal_id="agent:scientific",
            authorizer=authorize, audit_sink=audit_sink or self.audit,
        )

    def test_allowed_append_read_list_and_verify_are_audited(self):
        facade = self.gateway()
        report = {"model_id": "model-1", "status": "validated_for_supplied_values"}
        facade.append_report(report, event_id="event-1")
        self.assertEqual(facade.get_event("event-1")["report"], report)
        self.assertEqual(len(facade.list_events("model-1")), 1)
        self.assertTrue(facade.verify_chain("model-1")["valid"])
        records = self.audit.list_records(principal_id="agent:scientific")
        self.assertEqual(
            [item.action for item in records],
            ["scientific_validation.history.append",
             "scientific_validation.history.read",
             "scientific_validation.history.read",
             "scientific_validation.history.verify"],
        )
        self.assertTrue(all(item.allowed for item in records))

    def test_denied_read_is_audited_and_does_not_reach_store(self):
        facade = self.gateway(allowed=False)
        with self.assertRaises(PermissionError):
            facade.get_event("missing")
        records = self.audit.list_records()
        self.assertEqual(len(records), 1)
        self.assertFalse(records[0].allowed)
        self.assertEqual(records[0].reason, "authorization_denied")

    def test_audit_sink_failure_fails_closed_before_append(self):
        def broken(_record):
            raise OSError("audit disk unavailable")
        facade = self.gateway(audit_sink=broken)
        with self.assertRaises(PermissionError):
            facade.append_report(
                {"model_id": "model-1", "status": "validated"},
                event_id="event-1",
            )
        self.assertEqual(self.history.list_events("model-1"), [])

    def test_principal_and_resource_are_bound_to_gateway(self):
        facade = self.gateway()
        facade.list_events("model-A")
        self.assertEqual(self.decisions[0]["principal_id"], "agent:scientific")
        self.assertEqual(
            self.decisions[0]["resource"],
            "scientific-validation/model/model-A/history",
        )

    def test_rejects_invalid_event_and_model_identifiers(self):
        facade = self.gateway()
        with self.assertRaises(ValueError):
            facade.get_event("")
        with self.assertRaises(ValueError):
            facade.verify_chain("")


if __name__ == "__main__":
    unittest.main()
