"""Tests for fail-closed execution boundary adapters."""
import unittest
from types import SimpleNamespace

from ENGINEERING.CORE.IMPLEMENTATION.security_boundary import (
    ExecutionGuard, SecuredEventPublisher, SecuredMemory, SecuredTool
)
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import (
    AuthorizationError, Principal, PolicyRule, SecurityManager
)


class BoundaryTests(unittest.TestCase):
    def setUp(self):
        self.principal = Principal("user:1", frozenset({
            "tool.run", "memory.read", "memory.write", "event.publish"
        }), authenticated=True, credential="trusted")
        self.manager = SecurityManager(
            rules=[
                PolicyRule("user:1", "tool.run", "tool:calculator"),
                PolicyRule("user:1", "memory.read", "memory:private"),
                PolicyRule("user:1", "memory.write", "memory:private"),
                PolicyRule("user:1", "event.publish", "event:agent"),
            ],
            principal_verifier=lambda token: SimpleNamespace(
                subject="user:1", permissions=self.principal.permissions
            ),
        )
        self.manager.initialize()
        self.guard = ExecutionGuard(self.manager)

    def test_secured_tool_checks_before_execution(self):
        class Tool:
            called = False
            def execute(self, value):
                self.called = True
                return value * 2
        tool = Tool()
        secured = SecuredTool(tool, self.guard, action="tool.run", resource="tool:calculator")
        self.assertEqual(secured.execute(3, principal=self.principal), 6)
        self.assertTrue(tool.called)

    def test_secured_tool_denies_before_side_effect(self):
        class Tool:
            called = False
            def execute(self):
                self.called = True
        tool = Tool()
        secured = SecuredTool(tool, self.guard, action="tool.run", resource="tool:danger")
        with self.assertRaises(AuthorizationError):
            secured.execute(principal=self.principal)
        self.assertFalse(tool.called)

    def test_secured_memory_requires_identity_for_reads_and_writes(self):
        class Memory:
            def remember(self, content, **kwargs): return content
            def recall(self, query): return [query]
            def recent(self, count): return [count]
            def clear(self): return True
        memory = SecuredMemory(Memory(), self.guard, namespace="private")
        self.assertEqual(memory.remember("secret", principal=self.principal), "secret")
        self.assertEqual(memory.recall("secret", principal=self.principal), ["secret"])
        with self.assertRaises(AuthorizationError):
            memory.recall("secret", principal=Principal("user:2", authenticated=False))

    def test_event_publisher_binds_principal_metadata(self):
        class Publisher:
            def publish(self, *args, **kwargs): return {"metadata": args[2]}
        publisher = SecuredEventPublisher(Publisher(), self.guard, namespace="agent")
        result = publisher.publish(
            "test", metadata={"principal_id": "forged"},
            principal=self.principal
        )
        self.assertEqual(result["metadata"]["principal_id"], "user:1")


if __name__ == "__main__":
    unittest.main()
