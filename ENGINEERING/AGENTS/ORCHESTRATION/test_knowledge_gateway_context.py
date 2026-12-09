import unittest

from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_context import OrchestrationContext


class KnowledgeGatewayContextTests(unittest.TestCase):
    def test_task_fork_preserves_authorized_facade_identity(self):
        context = OrchestrationContext()
        facade = object()
        context.knowledge_gateway = facade
        child = context.fork_for_task("task-1")
        self.assertIs(child.knowledge_gateway, facade)

    def test_clear_removes_gateway_reference(self):
        context = OrchestrationContext()
        context.knowledge_gateway = object()
        context.clear()
        self.assertIsNone(context.knowledge_gateway)


if __name__ == "__main__":
    unittest.main()
