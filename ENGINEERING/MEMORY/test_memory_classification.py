"""Tests for validated MemoryRecord classification and SQLite migration."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from ENGINEERING.MEMORY.memory_classification import MemoryClassification
from ENGINEERING.MEMORY.memory_record import MemoryRecord
from ENGINEERING.MEMORY.sqlite_storage import SQLiteMemoryStorage


class MemoryClassificationTests(unittest.TestCase):
    def test_memory_record_defaults_to_internal(self):
        record = MemoryRecord(content="safe default")
        self.assertIs(record.classification, MemoryClassification.INTERNAL)

    def test_memory_record_accepts_valid_string_classification(self):
        record = MemoryRecord(content="secret", classification="RESTRICTED")
        self.assertIs(record.classification, MemoryClassification.RESTRICTED)

    def test_memory_record_rejects_unknown_classification(self):
        with self.assertRaises(ValueError):
            MemoryRecord(content="invalid", classification="TOP_SECRET")

    def test_sqlite_round_trip_preserves_classification(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "memory.db"
            storage = SQLiteMemoryStorage(db)
            record = MemoryRecord(
                content="restricted record",
                classification=MemoryClassification.RESTRICTED,
            )
            storage.save(record)
            loaded = storage.load_all()
            self.assertEqual(len(loaded), 1)
            self.assertIs(loaded[0].classification, MemoryClassification.RESTRICTED)
            storage.close()

    def test_existing_database_migrates_to_internal_default(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "legacy.db"
            with sqlite3.connect(db) as connection:
                connection.execute(
                    """
                    CREATE TABLE memories (
                        uid TEXT PRIMARY KEY, timestamp TEXT, category TEXT,
                        source TEXT, content TEXT, importance REAL, tags TEXT,
                        payload TEXT, metadata TEXT
                    )
                    """
                )
                connection.execute(
                    "INSERT INTO memories VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        "legacy-1", "2026-01-01T00:00:00", "general",
                        "legacy", "old record", 0.1, "[]", "{}", "{}",
                    ),
                )
                connection.commit()

            storage = SQLiteMemoryStorage(db)
            loaded = storage.load_all()
            self.assertEqual(len(loaded), 1)
            self.assertIs(loaded[0].classification, MemoryClassification.INTERNAL)
            storage.close()


if __name__ == "__main__":
    unittest.main()
