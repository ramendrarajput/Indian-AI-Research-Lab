import tempfile
import unittest
from pathlib import Path

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.dimensional_analysis import quantity
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_revalidation_service import (
    ScientificRevalidationService,
)
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_validation_history import (
    SQLiteScientificValidationHistory,
)


class TestScientificRevalidationService(unittest.TestCase):
    def model(self, model_id):
        return {
            "model_id": model_id,
            "variables": {"distance": quantity("2", "m")},
            "equations": [{"equation_id": "identity", "lhs": "distance", "rhs": "distance"}],
        }

    def test_validates_and_persists_report(self):
        with tempfile.TemporaryDirectory() as directory:
            history = SQLiteScientificValidationHistory(Path(directory) / "history.db")
            service = ScientificRevalidationService(
                model_loader=self.model,
                validation_history=history,
            )
            result = service({
                "model_id": "model-1",
                "execution_authorized": False,
            })
            self.assertEqual(result["model_id"], "model-1")
            self.assertEqual(result["pipeline_status"], "completed")
            self.assertEqual(result["validation_status"], "validated_for_supplied_values")
            self.assertTrue(history.verify_chain("model-1")["valid"])
            event = history.get_event(result["history_event_id"])
            self.assertEqual(event["report_sha256"], result["report_sha256"])

    def test_rejects_authority_in_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            history = SQLiteScientificValidationHistory(Path(directory) / "history.db")
            service = ScientificRevalidationService(
                model_loader=self.model, validation_history=history,
            )
            with self.assertRaises(PermissionError):
                service({"model_id": "model-1", "execution_authorized": True})

    def test_rejects_model_identity_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            history = SQLiteScientificValidationHistory(Path(directory) / "history.db")
            service = ScientificRevalidationService(
                model_loader=lambda model_id: self.model("different-model"),
                validation_history=history,
            )
            with self.assertRaises(ValueError):
                service({"model_id": "model-1", "execution_authorized": False})

    def test_fails_if_history_does_not_persist(self):
        class BrokenHistory:
            def append_report(self, report, *, event_id):
                raise OSError("disk failure")

        service = ScientificRevalidationService(
            model_loader=self.model, validation_history=BrokenHistory(),
        )
        with self.assertRaises(RuntimeError):
            service({"model_id": "model-1", "execution_authorized": False})


if __name__ == "__main__":
    unittest.main()
