import tempfile
import unittest
from pathlib import Path

from ENGINEERING.CORE.IMPLEMENTATION.runtime_context import RuntimeContext
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import PolicyRule, Principal, SecurityManager


class RuntimeScientificRevalidationQueueTests(unittest.TestCase):
    def context(self, *, rules):
        context = RuntimeContext()
        principal = Principal(
            "agent:revalidation-planner",
            frozenset({
                "scientific_validation.revalidation.enqueue",
                "scientific_validation.revalidation.queue.read",
            }),
            authenticated=True,
        )
        manager = SecurityManager(rules=rules)
        manager.initialize()
        context.security_manager = manager
        context.authenticated_principal = principal
        return context, principal

    def test_runtime_binds_queue_and_enforces_sael(self):
        principal_id = "agent:revalidation-planner"
        rules = [
            PolicyRule(principal_id, "scientific_validation.revalidation.enqueue", "*"),
            PolicyRule(principal_id, "scientific_validation.revalidation.queue.read", "*"),
        ]
        context, principal = self.context(rules=rules)
        with tempfile.TemporaryDirectory() as directory:
            queue = context.bind_scientific_revalidation_queue(
                database=Path(directory) / "queue.db", principal=principal,
            )
            self.assertIs(context.resolve("scientific_revalidation_queue"), queue)
            result = queue.enqueue_plan({
                "execution_started": False,
                "revalidation_plan": [{
                    "model_id": "model-1", "priority": 0,
                    "execution_authorized": False,
                }],
            }, idempotency_key="impact-1")
            self.assertEqual(result["status"], "queued")
            self.assertEqual(len(queue.list_jobs()), 1)

    def test_runtime_rejects_spoofed_principal(self):
        context, _ = self.context(rules=[])
        spoofed = Principal("agent:spoofed", frozenset(), authenticated=True)
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(PermissionError):
                context.bind_scientific_revalidation_queue(
                    database=Path(directory) / "queue.db", principal=spoofed,
                )

    def test_runtime_rejects_unhealthy_security_manager(self):
        context = RuntimeContext()
        principal = Principal("agent:planner", frozenset(), authenticated=True)
        context.authenticated_principal = principal
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(RuntimeError):
                context.bind_scientific_revalidation_queue(
                    database=Path(directory) / "queue.db", principal=principal,
                )

    def test_runtime_queue_denies_missing_sael_policy(self):
        context, principal = self.context(rules=[])
        with tempfile.TemporaryDirectory() as directory:
            queue = context.bind_scientific_revalidation_queue(
                database=Path(directory) / "queue.db", principal=principal,
            )
            with self.assertRaises(PermissionError):
                queue.enqueue_plan({
                    "execution_started": False,
                    "revalidation_plan": [{
                        "model_id": "model-1", "priority": 0,
                        "execution_authorized": False,
                    }],
                }, idempotency_key="impact-2")


if __name__ == "__main__":
    unittest.main()
