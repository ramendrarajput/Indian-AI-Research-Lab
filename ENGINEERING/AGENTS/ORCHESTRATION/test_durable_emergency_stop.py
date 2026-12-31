"""Tests for durable Emergency Stop state and journal."""
import sqlite3, tempfile, unittest
from pathlib import Path
from ENGINEERING.AGENTS.ORCHESTRATION.durable_emergency_stop import SQLiteEmergencyStopStore, DurableEmergencyStopError

def _admit_from_child_process(database, result_queue):
    store = SQLiteEmergencyStopStore(database=database)
    result_queue.put(store.admit_dispatch(scopes=("*", "worker-child")))


def _admit_provider_key_from_child_process(database, result_queue):
    store = SQLiteEmergencyStopStore(database=database)
    try:
        result = store.admit_dispatch(
            scopes=("*", "worker-child"),
            execution_id="child-process-exec",
            provider="cross-process-provider",
            idempotency_key="cross-process-key",
            payload_digest="e" * 64,
        )
    except DurableEmergencyStopError:
        result = False
    result_queue.put(result)


class DurableEmergencyStopTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)/"stop.sqlite"
        self.store=SQLiteEmergencyStopStore(database=self.path)
    def tearDown(self): self.temp.cleanup()
    def test_stop_survives_store_restart(self):
        self.store.set_state(scope="*",stopped=True,reason="incident")
        reopened=SQLiteEmergencyStopStore(database=self.path)
        self.assertEqual(reopened.active_stops(),{"*":"incident"})
    def test_authorized_resume_clears_persisted_state(self):
        self.store.set_state(scope="orch-1",stopped=True,reason="incident")
        self.store.set_state(scope="orch-1",stopped=False,reason="approved recovery")
        self.assertFalse(self.store.is_stopped(scope="orch-1"))
        self.assertEqual([e["action"] for e in self.store.events()],["STOP","RESUME"])
    def test_journal_tampering_is_detected(self):
        self.store.set_state(scope="*",stopped=True,reason="incident")
        with sqlite3.connect(self.path) as db:
            db.execute("DROP TRIGGER emergency_stop_events_no_update")
            db.execute("UPDATE emergency_stop_events SET reason='forged' WHERE event_id=1")
        with self.assertRaisesRegex(DurableEmergencyStopError,"integrity"):
            self.store.active_stops()
    def test_append_only_trigger_rejects_mutation(self):
        self.store.set_state(scope="*",stopped=True,reason="incident")
        with self.assertRaises(sqlite3.DatabaseError):
            with sqlite3.connect(self.path) as db:
                db.execute("UPDATE emergency_stop_events SET reason='forged' WHERE event_id=1")
    def test_repeated_stop_requeues_completed_budget_revocation(self):
        self.store.set_state(scope="orch", stopped=True, reason="first stop",
                             budget_grant_ids=("root",))
        self.store.mark_budget_revocation_completed(grant_id="root")
        self.assertEqual(self.store.pending_budget_revocations(), ())
        self.store.set_state(scope="orch", stopped=True, reason="second stop",
                             budget_grant_ids=("root",))
        pending = self.store.pending_budget_revocations()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["grant_id"], "root")
        self.assertEqual(pending[0]["status"], "pending")
        self.assertEqual(pending[0]["attempts"], 0)

    def test_dispatch_admission_is_shared_across_store_instances(self):
        other = SQLiteEmergencyStopStore(database=self.path)
        scopes = ("*", "parent", "child")
        self.assertTrue(self.store.admit_dispatch(scopes=scopes))
        other.set_state(scope="parent", stopped=True, reason="remote worker stop")
        self.assertFalse(self.store.admit_dispatch(scopes=scopes))
        self.assertFalse(other.admit_dispatch(scopes=scopes))

    def test_global_stop_is_visible_to_separate_process(self):
        import multiprocessing
        self.store.set_state(scope="*", stopped=True, reason="cross-process incident")
        ctx = multiprocessing.get_context("spawn")
        result_queue = ctx.Queue()
        process = ctx.Process(
            target=_admit_from_child_process,
            args=(str(self.path), result_queue),
        )
        process.start()
        process.join(timeout=10)
        self.assertFalse(process.is_alive(), "child process admission timed out")
        self.assertEqual(process.exitcode, 0)
        self.assertFalse(result_queue.get(timeout=2))

    def test_dispatch_lease_is_durable_and_crash_remains_unresolved(self):
        self.assertTrue(self.store.admit_dispatch(
            scopes=("*", "worker-a"), execution_id="exec-crashed"
        ))
        reopened = SQLiteEmergencyStopStore(database=self.path)
        leases = reopened.unresolved_dispatches()
        self.assertEqual(len(leases), 1)
        self.assertEqual(leases[0]["execution_id"], "exec-crashed")
        self.assertEqual(leases[0]["status"], "active")
        with self.assertRaisesRegex(DurableEmergencyStopError, "replay denied"):
            reopened.admit_dispatch(
                scopes=("*", "worker-a"), execution_id="exec-crashed"
            )

    def test_dispatch_lease_completion_removes_it_from_unresolved_set(self):
        self.store.admit_dispatch(
            scopes=("*", "worker-a"), execution_id="exec-returned"
        )
        self.store.finish_dispatch(
            execution_id="exec-returned", status="returned"
        )
        self.assertEqual(self.store.unresolved_dispatches(), ())

    def test_dispatch_lease_uncertain_state_is_not_auto_replayed(self):
        self.store.admit_dispatch(
            scopes=("*", "worker-a"), execution_id="exec-uncertain"
        )
        self.store.finish_dispatch(
            execution_id="exec-uncertain", status="uncertain"
        )
        self.assertEqual(self.store.unresolved_dispatches(), ())
        with self.assertRaisesRegex(DurableEmergencyStopError, "replay denied"):
            self.store.admit_dispatch(
                scopes=("*", "worker-a"), execution_id="exec-uncertain"
            )

    def test_global_stop_blocks_dispatch_admission_for_every_scope(self):
        other = SQLiteEmergencyStopStore(database=self.path)
        self.store.set_state(scope="*", stopped=True, reason="global incident")
        self.assertFalse(other.admit_dispatch(scopes=("*", "worker-a")))

    def test_invalid_state_input_fails_closed(self):
        with self.assertRaises(DurableEmergencyStopError):
            self.store.set_state(scope="",stopped=True,reason="x")

    def test_concurrent_workers_cannot_reserve_same_provider_key(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        stores = [SQLiteEmergencyStopStore(database=self.path) for _ in range(2)]
        barrier = threading.Barrier(2)
        def attempt(index):
            barrier.wait(timeout=5)
            try:
                return stores[index].admit_dispatch(
                    scopes=("*", "worker"),
                    execution_id=f"concurrent-exec-{index}",
                    provider="concurrent-provider",
                    idempotency_key="same-provider-key",
                    payload_digest="d" * 64,
                )
            except DurableEmergencyStopError:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(attempt, (0, 1)))
        self.assertEqual(sorted(outcomes), [False, True])
        self.assertEqual(len(self.store.unresolved_dispatches()), 1)


    def test_same_provider_key_is_rejected_across_os_processes(self):
        import multiprocessing
        ctx = multiprocessing.get_context("spawn")
        result_queue = ctx.Queue()
        self.assertTrue(self.store.admit_dispatch(
            scopes=("*", "worker-parent"),
            execution_id="parent-process-exec",
            provider="cross-process-provider",
            idempotency_key="cross-process-key",
            payload_digest="e" * 64,
        ))
        process = ctx.Process(
            target=_admit_provider_key_from_child_process,
            args=(str(self.path), result_queue),
        )
        process.start()
        process.join(timeout=10)
        self.assertFalse(process.is_alive(), "child process admission timed out")
        self.assertEqual(process.exitcode, 0)
        self.assertFalse(result_queue.get(timeout=2))
        self.assertEqual(len(self.store.unresolved_dispatches()), 1)

if __name__=="__main__": unittest.main()
