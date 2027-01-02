"""Focused tests for the unified secure Agent execution boundary."""
import tempfile
import sqlite3
import unittest
from pathlib import Path

from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_context import OrchestrationContext
from ENGINEERING.AGENTS.ORCHESTRATION.emergency_stop_controller import EmergencyStopController, EmergencyStopError
from ENGINEERING.AGENTS.ORCHESTRATION.secure_agent_executor import SecureAgentExecutor, SecureExecutionError
from ENGINEERING.AGENTS.ORCHESTRATION.durable_emergency_stop import SQLiteEmergencyStopStore
from ENGINEERING.CORE.IMPLEMENTATION.agent_budget_ledger import AgentResourceBudget, SQLiteAgentBudgetLedger
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import Principal, PolicyRule, SecurityManager


class SecureAgentExecutorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.ledger = SQLiteAgentBudgetLedger(database=root / "budget.sqlite")
        self.ledger.register_root(
            grant_id="budget:root",
            budget=AgentResourceBudget(100, 100, 100, 100000),
        )
        self.context = OrchestrationContext(orchestration_id="orch:secure-test")
        self.stop_store = SQLiteEmergencyStopStore(database=root / "stop.sqlite")
        self.controller = EmergencyStopController(
            authorize_stop=lambda **_: True,
            authorize_resume=lambda **_: True,
            budget_ledger=self.ledger,
            durable_store=self.stop_store,
        )
        self.controller.register(self.context, budget_grant_id="budget:root")
        self.security = SecurityManager(rules=[
            PolicyRule(principal_id="principal:test", action="tool.calculate", resource="calculator:add")
        ])
        self.security.initialize()
        self.principal = Principal(
            principal_id="principal:test",
            permissions=frozenset({"tool.calculate"}),
            authenticated=True,
        )
        self.executor = SecureAgentExecutor(
            security_manager=self.security,
            stop_controller=self.controller,
            budget_ledger=self.ledger,
            journal_path=root / "execution.sqlite",
        )

    def tearDown(self):
        self.temp.cleanup()

    def execute(self, execution_id, operation, action="tool.calculate"):
        return self.executor.execute(
            execution_id=execution_id,
            context=self.context,
            principal=self.principal,
            action=action,
            resource="calculator:add",
            amount=AgentResourceBudget(1, 1, 0, 0),
            operation=operation,
            request_fingerprint={"left": 2, "right": 3},
        )

    def test_executor_rejects_budget_ledger_not_bound_to_stop_controller(self):
        other_ledger = SQLiteAgentBudgetLedger(
            database=Path(self.temp.name) / "other-budget.sqlite"
        )
        other_ledger.register_root(
            grant_id="budget:other",
            budget=AgentResourceBudget(100, 100, 100, 100000),
        )
        with self.assertRaisesRegex(SecureExecutionError, "exact ledger"):
            SecureAgentExecutor(
                security_manager=self.security,
                stop_controller=self.controller,
                budget_ledger=other_ledger,
                journal_path=Path(self.temp.name) / "mismatched.sqlite",
            )

    def test_authorized_operation_executes_and_is_journaled(self):
        calls = []
        result = self.execute("exec:1", lambda: calls.append("ran") or 5)
        self.assertEqual(result, 5)
        self.assertEqual(calls, ["ran"])
        self.assertEqual(self.executor.execution_status("exec:1"), "completed")

    def test_verified_runtime_attribution_is_persisted_as_distinct_journal_fields(self):
        invocation = {
            "agent_id": "agent:alpha",
            "task_id": "task:42",
            "orchestration_id": self.context.orchestration_id,
            "principal_id": self.principal.principal_id,
            "runtime_session_id": "session:active",
            "delegation_grant_id": "grant:root",
            "delegation_token_digest": "a" * 64,
            "operation_id": "calculator:add",
            "arguments_digest": "b" * 64,
            "capability_resource": "calculator:add",
        }
        self.executor.execute(
            execution_id="exec:attributed", context=self.context,
            principal=self.principal, action="tool.calculate",
            resource="calculator:add", amount=AgentResourceBudget(1, 1, 0, 0),
            operation=lambda: 5,
            request_fingerprint={"runtime_invocation": invocation},
        )
        with sqlite3.connect(Path(self.temp.name) / "execution.sqlite") as db:
            row = db.execute(
                "SELECT agent_id,task_id,runtime_session_id,delegation_grant_id,"
                "delegation_token_digest,operation_id,arguments_digest "
                "FROM secure_execution_journal WHERE execution_id=?",
                ("exec:attributed",),
            ).fetchone()
        self.assertEqual(row, (
            "agent:alpha", "task:42", "session:active", "grant:root",
            "a" * 64, "calculator:add", "b" * 64,
        ))

    def test_runtime_attribution_must_match_execution_principal_and_orchestration(self):
        invocation = {
            "agent_id": "agent:alpha",
            "task_id": "task:42",
            "orchestration_id": self.context.orchestration_id,
            "principal_id": self.principal.principal_id,
            "runtime_session_id": "session:active",
            "delegation_grant_id": None,
            "delegation_token_digest": None,
            "operation_id": "calculator:add",
            "arguments_digest": "b" * 64,
            "capability_resource": "calculator:add",
        }
        calls = []
        for field, value, message in (
            ("principal_id", "principal:attacker", "Principal attribution mismatch"),
            ("orchestration_id", "orch:other", "orchestration attribution mismatch"),
            ("capability_resource", "calculator:delete", "capability resource mismatch"),
            ("operation_id", "calculator:delete", "operation attribution mismatch"),
        ):
            tampered = dict(invocation)
            tampered[field] = value
            with self.subTest(field=field):
                with self.assertRaisesRegex(SecureExecutionError, message):
                    self.executor.execute(
                        execution_id=f"exec:tampered:{field}",
                        context=self.context, principal=self.principal,
                        action="tool.calculate", resource="calculator:add",
                        amount=AgentResourceBudget(1, 1, 0, 0),
                        operation=lambda: calls.append("ran"),
                        request_fingerprint={
                            "operation_id": "calculator:add",
                            "runtime_invocation": tampered,
                        },
                    )
                self.assertIsNone(
                    self.executor.execution_status(f"exec:tampered:{field}")
                )
        self.assertEqual(calls, [])

    def test_legacy_journal_schema_migrates_without_inventing_attribution(self):
        legacy_path = Path(self.temp.name) / "legacy.sqlite"
        with sqlite3.connect(legacy_path) as db:
            db.execute("""CREATE TABLE secure_execution_journal (
                execution_id TEXT PRIMARY KEY, orchestration_id TEXT NOT NULL,
                principal_id TEXT NOT NULL, action TEXT NOT NULL, resource TEXT NOT NULL,
                request_digest TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('started','completed','failed','denied','uncertain')),
                result_digest TEXT, error_code TEXT)""")
            db.execute(
                "INSERT INTO secure_execution_journal VALUES (?,?,?,?,?,?,?,?,?)",
                ("exec:legacy", "orch:legacy", "principal:legacy", "tool.read",
                 "resource:legacy", "digest", "completed", None, None),
            )
        migrated = SecureAgentExecutor(
            security_manager=self.security, stop_controller=self.controller,
            budget_ledger=self.ledger, journal_path=legacy_path,
        )
        with sqlite3.connect(legacy_path) as db:
            columns = {row[1] for row in db.execute(
                "PRAGMA table_info(secure_execution_journal)"
            )}
            row = db.execute(
                "SELECT agent_id,task_id,runtime_session_id,operation_id,arguments_digest "
                "FROM secure_execution_journal WHERE execution_id=?",
                ("exec:legacy",),
            ).fetchone()
        self.assertTrue({
            "agent_id", "task_id", "runtime_session_id",
            "delegation_grant_id", "delegation_token_digest",
            "operation_id", "arguments_digest",
        }.issubset(columns))
        self.assertEqual(row, (None, None, None, None, None))
        self.assertEqual(migrated.execution_status("exec:legacy"), "completed")

    def test_duplicate_execution_id_is_rejected_without_second_side_effect(self):
        calls = []
        self.execute("exec:duplicate", lambda: calls.append("ran"))
        with self.assertRaisesRegex(SecureExecutionError, "replay denied"):
            self.execute("exec:duplicate", lambda: calls.append("ran"))
        self.assertEqual(calls, ["ran"])

    def test_denied_sael_decision_never_invokes_operation(self):
        calls = []
        with self.assertRaises(SecureExecutionError):
            self.execute("exec:denied", lambda: calls.append("ran"), action="tool.delete")
        self.assertEqual(calls, [])
        self.assertEqual(self.executor.execution_status("exec:denied"), "denied")

    def test_noncanonical_fingerprint_is_rejected_before_execution(self):
        calls = []
        with self.assertRaisesRegex(SecureExecutionError, "canonical JSON"):
            self.executor.execute(
                execution_id="exec:opaque-fingerprint",
                context=self.context,
                principal=self.principal,
                action="tool.calculate",
                resource="calculator:add",
                amount=AgentResourceBudget(1, 1, 0, 0),
                operation=lambda: calls.append("ran"),
                request_fingerprint={"opaque": object()},
            )
        self.assertEqual(calls, [])
        self.assertIsNone(self.executor.execution_status("exec:opaque-fingerprint"))

    def test_noncanonical_result_is_marked_uncertain_and_not_replayed(self):
        with self.assertRaisesRegex(SecureExecutionError, "marked uncertain"):
            self.execute("exec:opaque-result", lambda: {"opaque": object()})
        self.assertEqual(self.executor.execution_status("exec:opaque-result"), "uncertain")
        with self.assertRaises(SecureExecutionError):
            self.execute("exec:opaque-result", lambda: 123)

    def test_started_journal_record_from_crashed_process_is_not_replayed(self):
        # Simulate a process crash after the durable claim committed but before
        # the operation outcome could be recorded.
        execution_id = "exec:crash-recovery"
        amount = AgentResourceBudget(1, 1, 0, 0)
        fingerprint = {"left": 2, "right": 3}
        digest = self.executor._digest({
            "orchestration_id": self.context.orchestration_id,
            "principal_id": self.principal.principal_id,
            "action": "tool.calculate",
            "resource": "calculator:add",
            "amount": amount.to_dict(),
            "fingerprint": fingerprint,
        })
        with sqlite3.connect(Path(self.temp.name) / "execution.sqlite") as db:
            db.execute(
                """INSERT INTO secure_execution_journal
                (execution_id,orchestration_id,principal_id,action,resource,
                 request_digest,status)
                VALUES (?,?,?,?,?,?,?)""",
                (execution_id, self.context.orchestration_id,
                 self.principal.principal_id, "tool.calculate",
                 "calculator:add", digest, "started"),
            )
        # A fresh executor instance represents Runtime restart and reopening
        # the same durable journal after the prior process disappeared.
        restarted = SecureAgentExecutor(
            security_manager=self.security,
            stop_controller=self.controller,
            budget_ledger=self.ledger,
            journal_path=Path(self.temp.name) / "execution.sqlite",
        )
        calls = []
        with self.assertRaisesRegex(SecureExecutionError, "replay denied"):
            restarted.execute(
                execution_id=execution_id,
                context=self.context,
                principal=self.principal,
                action="tool.calculate",
                resource="calculator:add",
                amount=amount,
                operation=lambda: calls.append("must-not-run"),
                request_fingerprint=fingerprint,
            )
        self.assertEqual(calls, [])
        self.assertEqual(restarted.execution_status(execution_id), "started")

    def test_secure_execution_reserves_provider_key_before_operation(self):
        calls = []
        kwargs = dict(
            execution_id="exec:provider-idempotency",
            context=self.context,
            principal=self.principal,
            action="tool.calculate",
            resource="calculator:add",
            amount=AgentResourceBudget(1, 1, 0, 0),
            operation=lambda: calls.append("called") or {"ok": True},
            request_fingerprint={"left": 2, "right": 3},
            provider="test-provider",
            idempotency_key="provider-key-001",
        )
        self.assertEqual(self.executor.execute(**kwargs), {"ok": True})
        self.assertEqual(calls, ["called"])
        with self.assertRaises(EmergencyStopError):
            self.executor.execute(**{
                **kwargs,
                "execution_id": "exec:provider-idempotency-duplicate",
                "operation": lambda: calls.append("duplicate"),
            })
        self.assertEqual(calls, ["called"])

    def test_start_journal_and_audit_event_commit_atomically(self):
        with self.executor._connect() as db:
            db.execute("""
                CREATE TRIGGER reject_start_audit
                BEFORE INSERT ON secure_execution_audit_events
                WHEN NEW.event_type = 'STARTED'
                BEGIN SELECT RAISE(ABORT, 'forced audit append failure'); END
            """)
        calls = []
        with self.assertRaises(SecureExecutionError):
            self.execute("exec:atomic-start", lambda: calls.append("ran"))
        self.assertEqual(calls, [])
        self.assertIsNone(self.executor.execution_status("exec:atomic-start"))
        with self.executor._connect() as db:
            count = db.execute(
                "SELECT COUNT(*) FROM secure_execution_audit_events"
            ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_finish_journal_and_audit_event_commit_atomically(self):
        with self.executor._connect() as db:
            db.execute("""
                CREATE TRIGGER reject_completed_audit
                BEFORE INSERT ON secure_execution_audit_events
                WHEN NEW.event_type = 'COMPLETED'
                BEGIN SELECT RAISE(ABORT, 'forced audit append failure'); END
            """)
        calls = []
        with self.assertRaises(sqlite3.IntegrityError):
            self.execute("exec:atomic-finish", lambda: calls.append("ran") or 7)
        self.assertEqual(calls, ["ran"])
        # The operation may have happened, so the durable journal remains
        # started and cannot be replayed when its audit completion failed.
        self.assertEqual(self.executor.execution_status("exec:atomic-finish"), "started")
        with self.executor._connect() as db:
            events = db.execute(
                "SELECT event_type FROM secure_execution_audit_events"
            ).fetchall()
            status = db.execute(
                "SELECT status FROM secure_execution_journal WHERE execution_id=?",
                ("exec:atomic-finish",),
            ).fetchone()[0]
        self.assertEqual([row[0] for row in events], ["STARTED"])
        self.assertEqual(status, "started")

    def test_signed_audit_checkpoint_verifies_and_detects_tampering(self):
        self.execute("exec:checkpoint", lambda: 9)
        key = b"k" * 32
        checkpoint = self.executor.create_audit_checkpoint(key)
        self.assertTrue(self.executor.verify_audit_checkpoint(checkpoint, key))
        self.assertFalse(self.executor.verify_audit_checkpoint(checkpoint, b"x" * 32))
        changed = {**checkpoint, "event_count": checkpoint["event_count"] + 1}
        self.assertFalse(self.executor.verify_audit_checkpoint(changed, key))
        self.assertTrue(self.executor.verify_audit_checkpoint_matches_journal(checkpoint, key))

    def test_checkpoint_must_match_current_journal_head_and_event_count(self):
        self.execute("exec:checkpoint-prefix", lambda: 9)
        key = b"p" * 32
        checkpoint = self.executor.create_audit_checkpoint(key)
        self.assertTrue(self.executor.verify_audit_checkpoint_matches_journal(checkpoint, key))

        self.execute("exec:checkpoint-later-event", lambda: 10)
        # The old signature remains valid, but the checkpoint is now stale.
        self.assertTrue(self.executor.verify_audit_checkpoint(checkpoint, key))
        self.assertFalse(self.executor.verify_audit_checkpoint_matches_journal(checkpoint, key))

        tampered = {**checkpoint, "head_digest": "f" * 64}
        self.assertFalse(self.executor.verify_audit_checkpoint_matches_journal(tampered, key))

    def test_unresolved_execution_query_surfaces_started_and_uncertain_only(self):
        self.execute("exec:checkpoint-completed", lambda: 9)
        with self.assertRaisesRegex(RuntimeError, "lost"):
            self.execute(
                "exec:checkpoint-uncertain",
                lambda: (_ for _ in ()).throw(RuntimeError("lost")),
            )
        with sqlite3.connect(Path(self.temp.name) / "execution.sqlite") as db:
            db.execute(
                "INSERT INTO secure_execution_journal "
                "(execution_id,orchestration_id,principal_id,action,resource,request_digest,status) "
                "VALUES (?,?,?,?,?,?,?)",
                ("exec:checkpoint-started", self.context.orchestration_id,
                 self.principal.principal_id, "tool.calculate", "calculator:add",
                 "digest", "started"),
            )
        unresolved = self.executor.unresolved_executions()
        self.assertEqual(
            {row["execution_id"] for row in unresolved},
            {"exec:checkpoint-started", "exec:checkpoint-uncertain"},
        )

    def test_execution_audit_chain_records_start_and_completion(self):
        self.executor.execute(
            execution_id="audit-chain-exec",
            context=self.context,
            principal=self.principal,
            action="tool.calculate",
            resource="calculator:add",
            amount=AgentResourceBudget(1, 1, 0, 0),
            operation=lambda: {"result": 5},
            request_fingerprint={"left": 2, "right": 3},
        )
        events = self.executor.audit_events()
        self.assertEqual([event["event_type"] for event in events], ["STARTED", "COMPLETED"])
        self.assertEqual(events[0]["execution_id"], "audit-chain-exec")
        self.assertEqual(events[1]["previous_digest"], events[0]["event_digest"])

    def test_execution_audit_records_agent_and_delegation_attribution(self):
        self.executor.execute(
            execution_id="audit-attribution-exec",
            context=self.context,
            principal=self.principal,
            action="tool.calculate",
            resource="calculator:add",
            amount=AgentResourceBudget(1, 1, 0, 0),
            operation=lambda: {"result": 5},
            request_fingerprint={
                "left": 2,
                "right": 3,
                "runtime_invocation": {
                    "agent_id": "agent-a",
                    "task_id": "task-a",
                    "runtime_session_id": "session-a",
                    "delegation_grant_id": "grant-a",
                    "delegation_token_digest": "f" * 64,
                    "operation_id": "operation-a",
                    "arguments_digest": "a" * 64,
                    "orchestration_id": self.context.orchestration_id,
                    "principal_id": self.principal.principal_id,
                    "capability_resource": "calculator:add",
                },
            },
        )
        started = self.executor.audit_events()[0]["event_payload"]
        self.assertEqual(started["agent_id"], "agent-a")
        self.assertEqual(started["task_id"], "task-a")
        self.assertEqual(started["delegation_grant_id"], "grant-a")
        self.assertEqual(started["operation_id"], "operation-a")

    def test_execution_audit_chain_detects_tampering(self):
        self.executor.execute(
            execution_id="audit-tamper-exec",
            context=self.context,
            principal=self.principal,
            action="tool.calculate",
            resource="calculator:add",
            amount=AgentResourceBudget(1, 1, 0, 0),
            operation=lambda: {"result": 5},
            request_fingerprint={"left": 2, "right": 3},
        )
        with self.executor._connect() as db:
            db.execute(
                "DROP TRIGGER secure_execution_audit_no_update"
            )
            db.execute(
                "UPDATE secure_execution_audit_events SET event_payload='{}' WHERE event_id=1"
            )
        with self.assertRaises(SecureExecutionError):
            self.executor.audit_events()

    def test_uncertain_operation_is_not_replayed(self):
        calls = []
        def fail_after_possible_side_effect():
            calls.append("ran")
            raise RuntimeError("provider response lost")
        with self.assertRaisesRegex(RuntimeError, "provider response lost"):
            self.execute("exec:uncertain", fail_after_possible_side_effect)
        self.assertEqual(self.executor.execution_status("exec:uncertain"), "uncertain")
        with self.assertRaises(SecureExecutionError):
            self.execute("exec:uncertain", lambda: calls.append("replayed"))
        self.assertEqual(calls, ["ran"])


if __name__ == "__main__":
    unittest.main()
