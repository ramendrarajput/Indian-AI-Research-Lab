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

    def test_invalid_state_record_is_rejected(self):
        store = SQLiteTaskStateStore(":memory:")
        with self.assertRaises(ValueError):
            store.record(task_id="bad", state="UNKNOWN")
        with self.assertRaises(ValueError):
            store.record(task_id="", state="PENDING")


if __name__ == "__main__":
    unittest.main()
