import tempfile
import unittest
from pathlib import Path

from ENGINEERING.CORE.IMPLEMENTATION.runtime_context import RuntimeContext
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import (
    PolicyRule, Principal, SecurityManager,
)
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_revalidation_queue import (
    SQLiteScientificRevalidationQueue,
)


class Approval:
    def verify(self, *, principal_id, action, resource, approval_reference):
        return approval_reference == "approved-ref"


class RuntimeScientificRevalidationExecutorTests(unittest.TestCase):
    def test_runtime_binds_trusted_runner_and_forwards_human_approval(self):
        principal_id = "agent:scientific-executor"
        principal = Principal(
            principal_id,
            frozenset({
                "scientific_validation.revalidation.enqueue",
                "scientific_validation.revalidation.queue.read",
                "scientific_validation.revalidation.execute",
                "scientific_validation.revalidation.complete",
            }),
            authenticated=True,
        )
        rules = [
            PolicyRule(principal_id, "scientific_validation.revalidation.enqueue", "*"),
            PolicyRule(principal_id, "scientific_validation.revalidation.execute", "*"),
            PolicyRule(principal_id, "scientific_validation.revalidation.complete", "*"),
        ]
        manager = SecurityManager(rules=rules, approval_provider=Approval())
        manager.initialize()
        context = RuntimeContext()
        context.security_manager = manager
        context.authenticated_principal = principal
        with tempfile.TemporaryDirectory() as directory:
            queue = context.bind_scientific_revalidation_queue(
                database=Path(directory) / "queue.db", principal=principal,
            )
            queue.enqueue_plan({
                "execution_started": False,
                "revalidation_plan": [{
                    "model_id": "model-1", "priority": 0,
                    "execution_authorized": False,
                }],
            }, idempotency_key="impact-1")
            executor = context.bind_scientific_revalidation_executor(
                queue=queue,
                runner=lambda plan: {"model_id": plan["model_id"], "pipeline_status": "completed"},
            )
            self.assertIs(context.resolve("scientific_revalidation_executor"), executor)
            with self.assertRaises(PermissionError):
                executor.execute_next(approval_reference="wrong-ref")
            result = executor.execute_next(approval_reference="approved-ref")
            self.assertEqual(result["status"], "completed")

    def test_runtime_rejects_unbound_queue(self):
        context = RuntimeContext()
        with self.assertRaises(PermissionError):
            context.bind_scientific_revalidation_executor(
                queue=object(), runner=lambda plan: {},
            )


if __name__ == "__main__":
    unittest.main()
