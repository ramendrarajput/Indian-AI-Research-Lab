"""End-to-end contract test for the protected scientific revalidation pipeline.

This test exercises the queue, execution lease, approval gate, trusted validation
service, authorized history facade, and durable access audit in one workflow.
The authorizer is a deterministic test double; Runtime/SecurityManager wiring is
covered separately by Runtime integration tests.
"""
import tempfile
import unittest
from pathlib import Path

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.dimensional_analysis import quantity
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_revalidation_executor import (
    ScientificRevalidationExecutor,
)
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_revalidation_queue import (
    SQLiteScientificRevalidationQueue,
)
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_revalidation_service import (
    ScientificRevalidationService,
)
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_validation_history import (
    SQLiteScientificValidationHistory,
)
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_validation_history_gateway import (
    AuthorizedScientificValidationHistory,
    SQLiteScientificHistoryAccessAuditStore,
)


class ScientificRevalidationEndToEndTests(unittest.TestCase):
    def test_impact_plan_to_authorized_execution_and_verified_history(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            principal_id = "test:scientific-revalidation"
            approval = "human-approval:test-run"
            decisions = []

            def authorize(**request):
                decisions.append(dict(request))
                if request["action"] == "scientific_validation.revalidation.execute":
                    return request.get("approval_reference") == approval
                return True

            raw_history = SQLiteScientificValidationHistory(root / "history.db")
            audit_store = SQLiteScientificHistoryAccessAuditStore(root / "history-audit.db")
            history = AuthorizedScientificValidationHistory(
                history=raw_history,
                principal_id=principal_id,
                authorizer=authorize,
                audit_sink=audit_store,
            )
            queue = SQLiteScientificRevalidationQueue(
                root / "queue.db",
                authorizer=authorize,
                principal_id=principal_id,
            )

            def load_model(model_id):
                return {
                    "model_id": model_id,
                    "variables": {"distance": quantity("2", "m")},
                    "equations": [{
                        "equation_id": "identity",
                        "lhs": "distance",
                        "rhs": "distance",
                    }],
                }

            service = ScientificRevalidationService(
                model_loader=load_model,
                validation_history=history,
            )
            queued = queue.enqueue_plan(
                {
                    "execution_started": False,
                    "revalidation_plan": [{
                        "model_id": "model-e2e",
                        "priority": 0,
                        "execution_authorized": False,
                    }],
                },
                idempotency_key="e2e-evidence-change-001",
            )
            self.assertEqual(len(queued["jobs"]), 1)

            executor = ScientificRevalidationExecutor(queue=queue, runner=service)
            result = executor.execute_next(approval_reference=approval)
            self.assertEqual(result["status"], "completed", msg=repr(result))
            self.assertEqual(result["result"]["model_id"], "model-e2e")
            self.assertEqual(
                result["result"]["pipeline_status"], "completed"
            )

            integrity = history.verify_chain("model-e2e")
            self.assertTrue(integrity["valid"])
            event = history.get_event(result["result"]["history_event_id"])
            self.assertEqual(event["report_sha256"], result["result"]["report_sha256"])
            self.assertEqual(
                result["job"]["status"], "completed"
            )
            self.assertTrue(any(
                item["action"] == "scientific_validation.revalidation.execute"
                and item.get("approval_reference") == approval
                for item in decisions
            ))
            audit_records = audit_store.list_records(principal_id=principal_id)
            self.assertTrue(any(
                item.action == "scientific_validation.history.append"
                and item.allowed for item in audit_records
            ))

    def test_execution_without_approval_does_not_claim_job(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def authorize(**request):
                if request["action"] == "scientific_validation.revalidation.execute":
                    return False
                return True

            queue = SQLiteScientificRevalidationQueue(
                root / "queue.db",
                authorizer=authorize,
                principal_id="test:denied",
            )
            queue.enqueue_plan(
                {
                    "execution_started": False,
                    "revalidation_plan": [{
                        "model_id": "model-denied",
                        "priority": 0,
                        "execution_authorized": False,
                    }],
                },
                idempotency_key="denied-e2e-001",
            )
            executor = ScientificRevalidationExecutor(
                queue=queue,
                runner=lambda plan: self.fail("runner must not execute"),
            )
            with self.assertRaises(PermissionError):
                executor.execute_next(approval_reference="invalid-approval")
            jobs = queue.list_jobs(status="queued")
            self.assertEqual(len(jobs), 1)
            self.assertEqual(jobs[0]["status"], "queued")


if __name__ == "__main__":
    unittest.main()
