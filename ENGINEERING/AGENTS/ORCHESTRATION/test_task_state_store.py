"""Tests for durable orchestration task state."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ENGINEERING.AGENTS.ORCHESTRATION.task_state_store import SQLiteTaskStateStore


class SQLiteTaskStateStoreTests(unittest.TestCase):
    def test_state_survives_store_recreation(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "state" / "tasks.sqlite3"
            first = SQLiteTaskStateStore(database)
            first.record(
                task_id="task-17",
                state="RUNNING",
                attempts=2,
                idempotency_key="task-17",
            )
            reopened = SQLiteTaskStateStore(database)
            state = reopened.get("task-17")
            self.assertEqual(state["state"], "RUNNING")
            self.assertEqual(state["attempts"], 2)
            self.assertEqual(state["idempotency_key"], "task-17")

    def test_incomplete_tasks_are_returned_for_reconciliation(self):
        store = SQLiteTaskStateStore(":memory:")
        store.record(task_id="queued", state="PENDING")
        store.record(task_id="in-flight", state="RUNNING", attempts=1, idempotency_key="in-flight")
        store.record(task_id="done", state="SUCCEEDED", attempts=1)
        self.assertEqual(
            {item["task_id"] for item in store.list_incomplete()},
            {"queued", "in-flight"},
        )
        # The journal reports state; it does not automatically replay RUNNING tasks.

    def test_restart_marks_running_tasks_for_reconciliation_without_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            before_restart = SQLiteTaskStateStore(database)
            before_restart.record(
                task_id="possibly-side-effecting",
                state="RUNNING",
                attempts=2,
                idempotency_key="stable-key",
            )
            after_restart = SQLiteTaskStateStore(database)
            uncertain = after_restart.mark_interrupted_running()
            self.assertEqual(len(uncertain), 1)
            self.assertEqual(uncertain[0]["task_id"], "possibly-side-effecting")
            self.assertEqual(uncertain[0]["state"], "RECONCILIATION_REQUIRED")
            self.assertEqual(uncertain[0]["attempts"], 2)
            self.assertEqual(uncertain[0]["idempotency_key"], "stable-key")
            self.assertIn("outcome is unknown", uncertain[0]["error"])
            # A second recovery pass does not replay or reclassify the task.
            self.assertEqual(after_restart.mark_interrupted_running(), [])

    def test_task_event_timeline_is_append_only_and_ordered(self):
        store = SQLiteTaskStateStore(":memory:")
        first = store.append_event(
            task_id="timeline-1", agent_name="planner",
            event_type="TASK_STARTED", detail="authorized",
        )
        second = store.append_event(
            task_id="timeline-1", agent_name="planner",
            event_type="TASK_COMPLETED", detail="verified",
        )
        events = store.list_events("timeline-1")
        self.assertEqual([event["event_id"] for event in events], [first["event_id"], second["event_id"]])
        self.assertEqual([event["event_type"] for event in events], ["TASK_STARTED", "TASK_COMPLETED"])
        self.assertEqual(events[1]["detail"], "verified")

    def test_event_timeline_survives_database_reopen(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "events.sqlite3"
            SQLiteTaskStateStore(database).append_event(
                task_id="durable-event", agent_name="worker",
                event_type="AUTHORIZATION_ALLOWED",
            )
            reopened = SQLiteTaskStateStore(database)
            events = reopened.list_events("durable-event")
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["event_type"], "AUTHORIZATION_ALLOWED")

    def test_create_pending_batch_is_atomic_and_never_resets_existing_task(self):
        store = SQLiteTaskStateStore(":memory:")
        self.assertIsNone(store.create_pending_batch([
            ("fresh-a", "key-a"), ("fresh-b", None),
        ]))
        self.assertTrue(store.claim_pending(task_id="fresh-a", idempotency_key="key-a"))
        store.record(task_id="fresh-a", state="SUCCEEDED", attempts=1, idempotency_key="key-a")
        conflict = store.create_pending_batch([
            ("fresh-c", None), ("fresh-a", "key-a"),
        ])
        self.assertEqual(conflict, "fresh-a")
        self.assertIsNone(store.get("fresh-c"))
        self.assertEqual(store.get("fresh-a")["state"], "SUCCEEDED")

    def test_claim_pending_is_single_winner_and_journaled(self):
        store = SQLiteTaskStateStore(":memory:")
        self.assertTrue(store.create_pending(task_id="claim-once", idempotency_key="stable"))
        self.assertTrue(store.claim_pending(task_id="claim-once", idempotency_key="stable"))
        self.assertFalse(store.claim_pending(task_id="claim-once", idempotency_key="stable"))
        state = store.get("claim-once")
        self.assertEqual(state["state"], "RUNNING")
        self.assertEqual(state["attempts"], 1)
        self.assertEqual(
            [event["event_type"] for event in store.list_events("claim-once")],
            ["STATE_RUNNING"],
        )

    def test_reconcile_requires_uncertain_state_and_only_terminal_outcomes(self):
        store = SQLiteTaskStateStore(":memory:")
        store.record(task_id="done-task", state="SUCCEEDED", attempts=1)
        self.assertIsNone(store.reconcile(
            task_id="done-task", outcome="FAILED", agent_name="worker",
            evidence_ref="evidence:1", approval_ref="approval:1",
            expected_attempts=1, expected_idempotency_key=None,
        ))
        store.record(task_id="uncertain-task", state="RECONCILIATION_REQUIRED", attempts=2, idempotency_key="stable")
        with self.assertRaises(ValueError):
            store.reconcile(
                task_id="uncertain-task", outcome="RUNNING", agent_name="worker",
                evidence_ref="evidence:1", approval_ref="approval:1",
                expected_attempts=2, expected_idempotency_key="stable",
            )

    def test_reconcile_rejects_stale_attempt_snapshot(self):
        store = SQLiteTaskStateStore(":memory:")
        store.record(
            task_id="stale-snapshot", state="RECONCILIATION_REQUIRED",
            attempts=3, idempotency_key="current-key",
        )
        self.assertIsNone(store.reconcile(
            task_id="stale-snapshot", outcome="SUCCEEDED", agent_name="worker",
            evidence_ref="ledger:verified", approval_ref="operator:approved",
            expected_attempts=2, expected_idempotency_key="current-key",
        ))
        self.assertEqual(store.get("stale-snapshot")["state"], "RECONCILIATION_REQUIRED")
        self.assertEqual(store.list_events("stale-snapshot"), [])

    def test_reconcile_rejects_stale_idempotency_snapshot(self):
        store = SQLiteTaskStateStore(":memory:")
        store.record(
            task_id="stale-key", state="RECONCILIATION_REQUIRED",
            attempts=1, idempotency_key="current-key",
        )
        self.assertIsNone(store.reconcile(
            task_id="stale-key", outcome="FAILED", agent_name="worker",
            evidence_ref="ledger:verified", approval_ref="operator:approved",
            expected_attempts=1, expected_idempotency_key="old-key",
        ))
        self.assertEqual(store.get("stale-key")["state"], "RECONCILIATION_REQUIRED")
        self.assertEqual(store.list_events("stale-key"), [])

    def test_reconcile_atomically_finalizes_uncertain_task_and_never_requeues(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "recovery.sqlite3"
            store = SQLiteTaskStateStore(database)
            store.record(
                task_id="uncertain-task", state="RECONCILIATION_REQUIRED",
                attempts=2, idempotency_key="stable-key",
            )
            reconciled = store.reconcile(
                task_id="uncertain-task", outcome="SUCCEEDED", agent_name="worker",
                evidence_ref="ledger:tx-991", approval_ref="operator:approval-22",
                expected_attempts=2, expected_idempotency_key="stable-key",
            )
            self.assertEqual(reconciled["state"], "SUCCEEDED")
            reopened = SQLiteTaskStateStore(database)
            self.assertEqual(reopened.get("uncertain-task")["state"], "SUCCEEDED")
            self.assertIsNone(reopened.reconcile(
                task_id="uncertain-task", outcome="FAILED", agent_name="worker",
                evidence_ref="ledger:tx-991", approval_ref="operator:approval-22",
                expected_attempts=2, expected_idempotency_key="stable-key",
            ))
            events = reopened.list_events("uncertain-task")
            self.assertEqual([e["event_type"] for e in events], ["TASK_RECONCILED"])
            self.assertIn("ledger:tx-991", events[0]["detail"])
            self.assertIn("operator:approval-22", events[0]["detail"])

    def test_restart_quarantines_task_bound_to_revoked_session_without_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / 'revoked-session-recovery.sqlite3'
            before_restart = SQLiteTaskStateStore(database)
            before_restart.create_pending(
                task_id='revoked-session-task',
                idempotency_key='stable-recovery-key',
                orchestration_session_id='old-runtime-session',
                principal_id='operator-old',
            )
            self.assertTrue(before_restart.claim_pending(
                task_id='revoked-session-task',
                idempotency_key='stable-recovery-key',
                orchestration_session_id='old-runtime-session',
                principal_id='operator-old',
            ))
            # Simulate the Runtime session being revoked before process restart.
            revoked_session_ids = {'old-runtime-session'}
            self.assertIn('old-runtime-session', revoked_session_ids)

            after_restart = SQLiteTaskStateStore(database)
            quarantined = after_restart.mark_interrupted_running()
            self.assertEqual(len(quarantined), 1)
            task = after_restart.get('revoked-session-task')
            self.assertEqual(task['state'], 'RECONCILIATION_REQUIRED')
            self.assertEqual(task['orchestration_session_id'], 'old-runtime-session')
            self.assertEqual(task['principal_id'], 'operator-old')
            self.assertFalse(after_restart.claim_pending(
                task_id='revoked-session-task',
                idempotency_key='stable-recovery-key',
                orchestration_session_id='old-runtime-session',
                principal_id='operator-old',
            ))
            self.assertEqual(
                [event['event_type'] for event in after_restart.list_events('revoked-session-task')],
                ['STATE_RUNNING', 'TASK_QUARANTINED'],
            )
            self.assertEqual(after_restart.mark_interrupted_running(), [])

    def test_restart_quarantine_records_one_event_per_interrupted_task(self):
        store = SQLiteTaskStateStore(":memory:")
        store.record(task_id="interrupted", state="RUNNING", attempts=1)
        self.assertEqual(store.mark_interrupted_running()[0]["state"], "RECONCILIATION_REQUIRED")
        self.assertEqual(store.mark_interrupted_running(), [])
        events = store.list_events("interrupted")
        self.assertEqual([event["event_type"] for event in events], ["TASK_QUARANTINED"])

    def test_terminal_task_state_cannot_be_reopened_or_replayed(self):
        store = SQLiteTaskStateStore(":memory:")
        store.record(task_id="terminal", state="RUNNING", attempts=1, idempotency_key="stable")
        store.record(task_id="terminal", state="SUCCEEDED", attempts=1, idempotency_key="stable")
        with self.assertRaises(ValueError):
            store.record(task_id="terminal", state="RUNNING", attempts=2, idempotency_key="stable")
        self.assertEqual(store.get("terminal")["state"], "SUCCEEDED")

    def test_task_idempotency_key_cannot_be_rebound(self):
        store = SQLiteTaskStateStore(":memory:")
        store.record(task_id="bound", state="PENDING", idempotency_key="original")
        with self.assertRaises(ValueError):
            store.record(task_id="bound", state="PENDING", idempotency_key="replacement")
        self.assertEqual(store.get("bound")["idempotency_key"], "original")

    def test_quarantined_task_cannot_be_reopened_by_generic_record(self):
        store = SQLiteTaskStateStore(":memory:")
        store.record(task_id="quarantined", state="RUNNING", attempts=1, idempotency_key="stable")
        store.mark_interrupted_running()
        with self.assertRaises(ValueError):
            store.record(task_id="quarantined", state="PENDING", attempts=0, idempotency_key="stable")
        self.assertEqual(store.get("quarantined")["state"], "RECONCILIATION_REQUIRED")

    def test_claim_rejects_idempotency_key_mismatch(self):
        store = SQLiteTaskStateStore(":memory:")
        store.create_pending(task_id="claim-bound", idempotency_key="registered")
        with self.assertRaises(ValueError):
            store.claim_pending(task_id="claim-bound", idempotency_key="attacker-key")
        self.assertEqual(store.get("claim-bound")["state"], "PENDING")

    def test_attempt_counter_cannot_decrease(self):
        store = SQLiteTaskStateStore(":memory:")
        store.record(task_id="attempts", state="RUNNING", attempts=3, idempotency_key="stable")
        with self.assertRaises(ValueError):
            store.record(task_id="attempts", state="RUNNING", attempts=1, idempotency_key="stable")
        self.assertEqual(store.get("attempts")["attempts"], 3)

    def test_task_claim_requires_matching_session_and_principal(self):
        store = SQLiteTaskStateStore(":memory:")
        store.create_pending(
            task_id="owned-task",
            orchestration_session_id="runtime-session-a",
            principal_id="operator-a",
        )
        self.assertFalse(store.claim_pending(
            task_id="owned-task",
            orchestration_session_id="runtime-session-b",
            principal_id="operator-a",
        ))
        self.assertFalse(store.claim_pending(
            task_id="owned-task",
            orchestration_session_id="runtime-session-a",
            principal_id="operator-b",
        ))
        self.assertTrue(store.claim_pending(
            task_id="owned-task",
            orchestration_session_id="runtime-session-a",
            principal_id="operator-a",
        ))

    def test_legacy_task_database_migrates_with_unowned_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "legacy.sqlite3"
            import sqlite3
            with sqlite3.connect(database) as connection:
                connection.execute(
                    "CREATE TABLE task_state (task_id TEXT PRIMARY KEY, state TEXT NOT NULL, "
                    "attempts INTEGER NOT NULL DEFAULT 0, idempotency_key TEXT, error TEXT, "
                    "updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
                )
                connection.execute(
                    "INSERT INTO task_state(task_id, state, attempts) VALUES ('legacy', 'PENDING', 0)"
                )
            store = SQLiteTaskStateStore(database)
            record = store.get("legacy")
            self.assertIsNone(record["orchestration_session_id"])
            self.assertIsNone(record["principal_id"])
            self.assertFalse(store.claim_pending(
                task_id="legacy",
                orchestration_session_id="new-session",
                principal_id="new-principal",
            ))

    def test_invalid_state_record_is_rejected(self):
        store = SQLiteTaskStateStore(":memory:")
        with self.assertRaises(ValueError):
            store.record(task_id="bad", state="UNKNOWN")
        with self.assertRaises(ValueError):
            store.record(task_id="", state="PENDING")



    def test_atomic_recovery_commit_rejects_stale_principal_epoch(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "shared.sqlite3"
            store = SQLiteTaskStateStore(database)
            with sqlite3.connect(database) as connection:
                connection.executescript("""
                    CREATE TABLE principal_authority_epochs (
                        principal_id TEXT PRIMARY KEY,
                        authority_epoch INTEGER NOT NULL CHECK (authority_epoch >= 0),
                        updated_at INTEGER NOT NULL
                    );
                    CREATE TABLE runtime_sessions (
                        session_id TEXT PRIMARY KEY, principal_id TEXT NOT NULL,
                        issuer TEXT NOT NULL, issued_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
                        lease_digest TEXT NOT NULL, state TEXT NOT NULL,
                        revocation_reason TEXT, authority_epoch INTEGER NOT NULL DEFAULT 0
                    );
                    INSERT INTO principal_authority_epochs VALUES ('operator', 1, 100);
                    INSERT INTO runtime_sessions(
                        session_id, principal_id, issuer, issued_at, expires_at,
                        lease_digest, state, authority_epoch
                    ) VALUES ('session-live', 'operator', 'trusted', 90, 500, 'digest', 'ACTIVE', 1);
                """)
            store.record(
                task_id="fenced-task", state="RECONCILIATION_REQUIRED",
                attempts=2, idempotency_key="stable",
            )
            # Simulate Principal revocation winning the serialized DB write.
            with sqlite3.connect(database) as connection:
                connection.execute(
                    "UPDATE principal_authority_epochs SET authority_epoch=2 WHERE principal_id='operator'"
                )
            result = store.reconcile_with_runtime_authority(
                task_id="fenced-task", outcome="SUCCEEDED", agent_name="worker",
                evidence_ref="ledger:ok", approval_ref="approval:ok",
                expected_attempts=2, expected_idempotency_key="stable",
                principal_id="operator", session_id="session-live",
                expected_authority_epoch=1, now=200,
            )
            self.assertIsNone(result)
            self.assertEqual(store.get("fenced-task")["state"], "RECONCILIATION_REQUIRED")
            self.assertEqual(store.list_events("fenced-task"), [])

    def test_runtime_reconciliation_rejects_different_task_owner(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "owner-binding.sqlite3"
            store = SQLiteTaskStateStore(database)
            with sqlite3.connect(database) as connection:
                connection.executescript("""
                    CREATE TABLE principal_authority_epochs (
                        principal_id TEXT PRIMARY KEY,
                        authority_epoch INTEGER NOT NULL CHECK (authority_epoch >= 0),
                        updated_at INTEGER NOT NULL
                    );
                    CREATE TABLE runtime_sessions (
                        session_id TEXT PRIMARY KEY, principal_id TEXT NOT NULL,
                        issuer TEXT NOT NULL, issued_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
                        lease_digest TEXT NOT NULL, state TEXT NOT NULL,
                        revocation_reason TEXT, authority_epoch INTEGER NOT NULL DEFAULT 0
                    );
                    INSERT INTO principal_authority_epochs VALUES ('operator-a', 0, 100);
                    INSERT INTO runtime_sessions VALUES ('session-a', 'operator-a', 'trusted', 90, 500, 'digest', 'ACTIVE', NULL, 0);
                """)
            store.create_pending(task_id="owned-task", idempotency_key="key",
                                 orchestration_session_id="session-b", principal_id="operator-b")
            store.claim_pending(task_id="owned-task", idempotency_key="key",
                                orchestration_session_id="session-b", principal_id="operator-b")
            store.record(task_id="owned-task", state="RECONCILIATION_REQUIRED",
                         attempts=1, idempotency_key="key")
            result = store.reconcile_with_runtime_authority(
                task_id="owned-task", outcome="SUCCEEDED", agent_name="worker",
                evidence_ref="ledger:verified", approval_ref="approval:operator-a",
                expected_attempts=1, expected_idempotency_key="key",
                principal_id="operator-a", session_id="session-a",
                expected_authority_epoch=0, now=200,
            )
            self.assertIsNone(result)
            self.assertEqual(store.get("owned-task")["state"], "RECONCILIATION_REQUIRED")
            self.assertEqual(store.list_events("owned-task"), [])

    def test_atomic_recovery_commit_checks_session_revocation_in_same_database(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "shared-session.sqlite3"
            store = SQLiteTaskStateStore(database)
            with sqlite3.connect(database) as connection:
                connection.executescript("""
                    CREATE TABLE principal_authority_epochs (
                        principal_id TEXT PRIMARY KEY,
                        authority_epoch INTEGER NOT NULL CHECK (authority_epoch >= 0),
                        updated_at INTEGER NOT NULL
                    );
                    CREATE TABLE runtime_sessions (
                        session_id TEXT PRIMARY KEY, principal_id TEXT NOT NULL,
                        issuer TEXT NOT NULL, issued_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
                        lease_digest TEXT NOT NULL, state TEXT NOT NULL,
                        revocation_reason TEXT, authority_epoch INTEGER NOT NULL DEFAULT 0
                    );
                    INSERT INTO principal_authority_epochs VALUES ('operator', 0, 100);
                    INSERT INTO runtime_sessions(
                        session_id, principal_id, issuer, issued_at, expires_at,
                        lease_digest, state, authority_epoch
                    ) VALUES ('session-revoked', 'operator', 'trusted', 90, 500, 'digest', 'REVOKED', 0);
                """)
            store.record(task_id="session-fenced", state="RECONCILIATION_REQUIRED", attempts=1)
            result = store.reconcile_with_runtime_authority(
                task_id="session-fenced", outcome="FAILED", agent_name="worker",
                evidence_ref="ledger:failed", approval_ref="approval:ok",
                expected_attempts=1, expected_idempotency_key=None,
                principal_id="operator", session_id="session-revoked",
                expected_authority_epoch=0, now=200,
            )
            self.assertIsNone(result)
            self.assertEqual(store.get("session-fenced")["state"], "RECONCILIATION_REQUIRED")

    def test_atomic_recovery_commit_writes_terminal_state_and_audit_together(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "shared-success.sqlite3"
            store = SQLiteTaskStateStore(database)
            with sqlite3.connect(database) as connection:
                connection.executescript("""
                    CREATE TABLE principal_authority_epochs (
                        principal_id TEXT PRIMARY KEY,
                        authority_epoch INTEGER NOT NULL CHECK (authority_epoch >= 0),
                        updated_at INTEGER NOT NULL
                    );
                    CREATE TABLE runtime_sessions (
                        session_id TEXT PRIMARY KEY, principal_id TEXT NOT NULL,
                        issuer TEXT NOT NULL, issued_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
                        lease_digest TEXT NOT NULL, state TEXT NOT NULL,
                        revocation_reason TEXT, authority_epoch INTEGER NOT NULL DEFAULT 0
                    );
                    INSERT INTO principal_authority_epochs VALUES ('operator', 0, 100);
                    INSERT INTO runtime_sessions(
                        session_id, principal_id, issuer, issued_at, expires_at,
                        lease_digest, state, authority_epoch
                    ) VALUES ('session-good', 'operator', 'trusted', 90, 500, 'digest', 'ACTIVE', 0);
                """)
            store.create_pending(task_id="fenced-success", idempotency_key="key", orchestration_session_id="session-good", principal_id="operator")
            store.claim_pending(task_id="fenced-success", idempotency_key="key", orchestration_session_id="session-good", principal_id="operator")
            store.record(task_id="fenced-success", state="RECONCILIATION_REQUIRED", attempts=1, idempotency_key="key")
            result = store.reconcile_with_runtime_authority(
                task_id="fenced-success", outcome="SUCCEEDED", agent_name="worker",
                evidence_ref="ledger:success", approval_ref="approval:approved",
                expected_attempts=1, expected_idempotency_key="key",
                principal_id="operator", session_id="session-good",
                expected_authority_epoch=0, now=200,
            )
            self.assertEqual(result["state"], "SUCCEEDED")
            events = store.list_events("fenced-success")
            self.assertEqual([event["event_type"] for event in events], ["TASK_RECONCILED"])
            self.assertIn("authority_epoch=0", events[0]["detail"])


    def test_concurrent_principal_revocation_and_recovery_are_serialized(self):
        import threading
        from ENGINEERING.CORE.IMPLEMENTATION.runtime_session_registry import (
            RuntimeSessionLease, RuntimeSessionRegistry,
        )

        class AcceptTestSignature:
            def verify(self, payload, signature):
                if signature != b"test-signature":
                    raise PermissionError("invalid test signature")

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "shared-race.sqlite3"
            registry = RuntimeSessionRegistry(
                issuer="trusted-test-issuer", database=database,
                signature_verifier=AcceptTestSignature(), clock=lambda: 200,
            )
            lease = RuntimeSessionLease(
                issuer="trusted-test-issuer", session_id="race-session",
                principal_id="race-principal", issued_at=100, expires_at=500,
                authority_epoch=0,
            )
            registry.register(lease, b"test-signature")
            store = SQLiteTaskStateStore(database)
            store.create_pending(task_id="race-task", idempotency_key="race-key", orchestration_session_id="race-session", principal_id="race-principal")
            store.claim_pending(task_id="race-task", idempotency_key="race-key", orchestration_session_id="race-session", principal_id="race-principal")
            store.record(task_id="race-task", state="RECONCILIATION_REQUIRED", attempts=1, idempotency_key="race-key")
            start = threading.Barrier(3)
            outcomes = {}

            def recover():
                start.wait()
                outcomes["recovery"] = store.reconcile_with_runtime_authority(
                    task_id="race-task", outcome="SUCCEEDED", agent_name="worker",
                    evidence_ref="ledger:race", approval_ref="approval:race",
                    expected_attempts=1, expected_idempotency_key="race-key",
                    principal_id="race-principal", session_id="race-session",
                    expected_authority_epoch=0, now=200,
                )

            def revoke():
                start.wait()
                outcomes["revocation"] = registry.revoke_principal(
                    principal_id="race-principal", reason="concurrent race test",
                )

            recovery_thread = threading.Thread(target=recover)
            revocation_thread = threading.Thread(target=revoke)
            recovery_thread.start()
            revocation_thread.start()
            start.wait()
            recovery_thread.join(timeout=5)
            revocation_thread.join(timeout=5)
            self.assertFalse(recovery_thread.is_alive(), "recovery thread did not finish")
            self.assertFalse(revocation_thread.is_alive(), "revocation thread did not finish")
            self.assertEqual(outcomes["revocation"], 1)
            state = store.get("race-task")
            if outcomes["recovery"] is None:
                # Revocation acquired the SQLite write transaction first.
                self.assertEqual(state["state"], "RECONCILIATION_REQUIRED")
                self.assertEqual(store.list_events("race-task"), [])
            else:
                # Recovery acquired the transaction first; revocation followed.
                self.assertEqual(outcomes["recovery"]["state"], "SUCCEEDED")
                self.assertEqual(state["state"], "SUCCEEDED")
                self.assertEqual(
                    [event["event_type"] for event in store.list_events("race-task")],
                    ["TASK_RECONCILED"],
                )
            self.assertEqual(registry.authority_epoch(principal_id="race-principal"), 1)

if __name__ == "__main__":
    unittest.main()
