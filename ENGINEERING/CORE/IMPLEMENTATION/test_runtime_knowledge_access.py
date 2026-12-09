import tempfile
import unittest
from pathlib import Path

from ENGINEERING.CORE.IMPLEMENTATION.runtime_context import RuntimeContext
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import PolicyRule, Principal, SecurityManager
from ENGINEERING.KNOWLEDGE.authorized_knowledge_gateway import KnowledgeAccessAudit, SQLiteKnowledgeAccessAuditStore


class FakeKnowledgeGraph:
    def __init__(self):
        self.calls = []

    def get_concept(self, concept_id):
        self.calls.append(concept_id)
        return {"concept_id": concept_id, "label": "BRAHMA"}

    def evidence_report(self, subject_id):
        self.calls.append(subject_id)
        return {"subject_id": subject_id, "items": []}


class RuntimeKnowledgeAccessTests(unittest.TestCase):
    def make_context(self, principal, rules):
        context = RuntimeContext()
        context.security_manager = SecurityManager(rules=rules)
        context.security_manager.initialize()
        context.authenticated_principal = principal
        return context

    def test_runtime_principal_and_sael_policy_gate_knowledge_read(self):
        principal = Principal("agent:knowledge-reader", frozenset({"knowledge.read"}), authenticated=True)
        rules = [PolicyRule(principal.principal_id, "knowledge.read", "knowledge/concept/brahma-core")]
        context = self.make_context(principal, rules)
        backend = FakeKnowledgeGraph()
        with tempfile.TemporaryDirectory() as directory:
            facade = context.bind_knowledge_access(
                knowledge_graph=backend, principal=principal,
                audit_database=Path(directory) / "knowledge-audit.db",
            )
            self.assertEqual(facade.get_concept("brahma-core", principal_id=principal.principal_id)["label"], "BRAHMA")
            self.assertEqual(context.resolve("knowledge_access_gateway"), facade)
            audit = context.resolve("knowledge_access_audit_store")
            self.assertEqual(len(audit.list_records(principal_id=principal.principal_id)), 1)

    def test_runtime_rejects_spoofed_or_unbound_principal(self):
        principal = Principal("agent:trusted", frozenset({"knowledge.read"}), authenticated=True)
        other = Principal("agent:spoofed", frozenset({"knowledge.read"}), authenticated=True)
        context = self.make_context(principal, [])
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(PermissionError):
                context.bind_knowledge_access(
                    knowledge_graph=FakeKnowledgeGraph(), principal=other,
                    audit_database=Path(directory) / "audit.db",
                )

    def test_sael_denial_does_not_reach_backend_and_is_audited(self):
        principal = Principal("agent:denied", frozenset({"knowledge.read"}), authenticated=True)
        context = self.make_context(principal, [])
        backend = FakeKnowledgeGraph()
        with tempfile.TemporaryDirectory() as directory:
            facade = context.bind_knowledge_access(
                knowledge_graph=backend, principal=principal,
                audit_database=Path(directory) / "audit.db",
            )
            with self.assertRaises(PermissionError):
                facade.get_concept("restricted", principal_id=principal.principal_id)
            self.assertEqual(backend.calls, [])
            records = context.resolve("knowledge_access_audit_store").list_records()
            self.assertEqual(len(records), 1)
            self.assertFalse(records[0].allowed)

    def test_audit_sink_is_durable(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteKnowledgeAccessAuditStore(Path(directory) / "audit.db")
            record = KnowledgeAccessAudit(
                principal_id="agent:test", action="knowledge.read",
                resource="knowledge/concept/x", allowed=True,
                reason="allowed", timestamp=__import__("datetime").datetime.now(__import__("datetime").timezone.utc),
            )
            store(record)
            self.assertEqual(store.list_records()[0].resource, record.resource)


if __name__ == "__main__":
    unittest.main()
