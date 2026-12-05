"""Deterministic and idempotent Memory deduplication tests."""
import tempfile
import threading
import unittest
from pathlib import Path

from ENGINEERING.MEMORY.long_term_memory import LongTermMemory
from ENGINEERING.MEMORY.memory_record import MemoryRecord
from ENGINEERING.MEMORY.sqlite_storage import SQLiteMemoryStorage


class MemoryDeduplicationTests(unittest.TestCase):
    def test_sqlite_unique_dedupe_key_and_lookup(self):
        with tempfile.TemporaryDirectory() as directory:
            storage = SQLiteMemoryStorage(Path(directory) / "memory.db")
            first = MemoryRecord(content="first", dedupe_key="task:42")
            storage.save(first)
            found = storage.get_by_dedupe_key("task:42")
            self.assertIsNotNone(found)
            self.assertEqual(found.uid, first.uid)
            duplicate = MemoryRecord(content="second", dedupe_key="task:42")
            with self.assertRaises(Exception):
                storage.save(duplicate)
            # A conflicting dedupe key must not replace/delete the original row.
            rows = storage.load_all()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].uid, first.uid)
            self.assertEqual(rows[0].content, "first")
            storage.close()

    def test_long_term_add_returns_first_record_for_duplicate_key(self):
        with tempfile.TemporaryDirectory() as directory:
            storage = SQLiteMemoryStorage(Path(directory) / "memory.db")
            memory = object.__new__(LongTermMemory)
            memory._records = []
            memory._lock = threading.RLock()
            memory.storage = storage

            first = MemoryRecord(content="verified result", dedupe_key="task:42")
            second = MemoryRecord(content="changed duplicate", dedupe_key="task:42")
            stored_first = memory.add(first)
            stored_second = memory.add(second)

            self.assertIs(stored_first, first)
            self.assertEqual(stored_second.uid, first.uid)
            self.assertEqual(memory.size(), 1)
            self.assertEqual(storage.load_all()[0].content, "verified result")
            storage.close()

    def test_unique_dedupe_constraint_is_shared_across_storage_connections(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "shared.db"
            first_storage = SQLiteMemoryStorage(database)
            second_storage = SQLiteMemoryStorage(database)
            first = MemoryRecord(content="first writer", dedupe_key="shared-task")
            second = MemoryRecord(content="second writer", dedupe_key="shared-task")

            first_storage.save(first)
            with self.assertRaises(Exception):
                second_storage.save(second)

            persisted = first_storage.load_all()
            self.assertEqual(len(persisted), 1)
            self.assertEqual(persisted[0].uid, first.uid)
            self.assertEqual(persisted[0].content, "first writer")
            first_storage.close()
            second_storage.close()

    def test_simultaneous_connections_cannot_persist_duplicate_fingerprint(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "race.db"
            barrier = threading.Barrier(2)
            outcomes = []
            outcome_lock = threading.Lock()

            def write(content):
                # Each thread owns its own SQLite connection, as a separate
                # Runtime process/worker would.
                storage = SQLiteMemoryStorage(database)
                item = MemoryRecord(content=content, dedupe_key="race-key")
                barrier.wait()
                try:
                    storage.save(item)
                    outcome = "stored"
                except Exception as exc:
                    outcome = type(exc).__name__
                finally:
                    storage.close()
                with outcome_lock:
                    outcomes.append(outcome)

            threads = [
                threading.Thread(target=write, args=("writer-a",)),
                threading.Thread(target=write, args=("writer-b",)),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
            self.assertTrue(all(not thread.is_alive() for thread in threads))
            self.assertEqual(outcomes.count("stored"), 1, msg=f"Concurrent outcomes: {outcomes!r}")
            verify = SQLiteMemoryStorage(database)
            self.assertEqual(len(verify.load_all()), 1)
            verify.close()

    def test_records_without_dedupe_key_remain_independent(self):
        with tempfile.TemporaryDirectory() as directory:
            storage = SQLiteMemoryStorage(Path(directory) / "memory.db")
            first = MemoryRecord(content="one")
            second = MemoryRecord(content="one")
            storage.save(first)
            storage.save(second)
            self.assertEqual(len(storage.load_all()), 2)
            storage.close()

    def test_dedupe_key_validation(self):
        with self.assertRaises(ValueError):
            MemoryRecord(content="invalid", dedupe_key=" ")


if __name__ == "__main__":
    unittest.main()
