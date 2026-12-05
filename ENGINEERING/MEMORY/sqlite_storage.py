"""
PROJECT BRAHMA

SQLite Memory Storage

Persistent storage backend for the Universal Memory Engine.
"""

from __future__ import annotations

import json
import sqlite3

from datetime import datetime
from pathlib import Path

from ENGINEERING.MEMORY.memory_record import MemoryRecord
from ENGINEERING.MEMORY.memory_type import MemoryType
from ENGINEERING.MEMORY.memory_classification import MemoryClassification

from .storage import MemoryStorage


class SQLiteMemoryStorage(MemoryStorage):
    """
    SQLite-backed persistent memory storage.

    Responsibilities
    ----------------
    • Create the memory database.
    • Persist MemoryRecord objects.
    • Load persistent memories.
    • Search persistent memories.
    • Replace existing records using UID.
    • Provide controlled database cleanup.

    The storage layer knows nothing about Working Memory,
    Session Memory, or Runtime lifecycle.

    It only manages persistence.
    """

    # ==========================================================
    # Initialization
    # ==========================================================

    def __init__(
        self,
        database: str | Path = "memory.db",
    ):

        self.database = Path(database)

        self.connection = sqlite3.connect(
            self.database,
            timeout=10.0,
        )

        self.connection.execute("PRAGMA busy_timeout = 10000")
        self.connection.row_factory = sqlite3.Row

        self.cursor = self.connection.cursor()

        self._create_tables()

    # ==========================================================
    # Save / Insert / Replace
    # ==========================================================

    def save(
        self,
        record: MemoryRecord,
    ) -> None:
        """
        Persist a MemoryRecord.

        UID is the primary identity of a memory.

        If the UID already exists, the existing database
        record is replaced.
        """

        if not isinstance(record, MemoryRecord):

            raise TypeError(
                "record must be a MemoryRecord"
            )

        self.cursor.execute(
            """
            INSERT INTO memories(

                uid,
                timestamp,
                category,
                source,
                content,
                importance,
                tags,
                payload,
                metadata,
                classification,
                dedupe_key

            )

            VALUES(

                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?

            )
            ON CONFLICT(uid) DO UPDATE SET
                timestamp=excluded.timestamp,
                category=excluded.category,
                source=excluded.source,
                content=excluded.content,
                importance=excluded.importance,
                tags=excluded.tags,
                payload=excluded.payload,
                metadata=excluded.metadata,
                classification=excluded.classification,
                dedupe_key=excluded.dedupe_key
            """,
            (
                record.uid,
                record.timestamp.isoformat(),
                record.category.value
                if isinstance(record.category, MemoryType)
                else str(record.category),
                record.source,
                record.content,
                record.importance,
                json.dumps(record.tags),
                json.dumps(record.payload),
                json.dumps(record.metadata),
                record.classification.value,
                record.dedupe_key,
            ),
        )

        self.connection.commit()

    def get_by_dedupe_key(self, dedupe_key: str) -> MemoryRecord | None:
        """Return the existing record for a deterministic dedupe key."""
        if not isinstance(dedupe_key, str) or not dedupe_key.strip():
            raise ValueError("dedupe_key must be a non-empty string")
        row = self.cursor.execute(
            "SELECT * FROM memories WHERE dedupe_key = ? LIMIT 1",
            (dedupe_key,),
        ).fetchone()
        return self._row_to_memory(row) if row is not None else None

    # ==========================================================
    # Load All Memories
    # ==========================================================

    def load_all(self) -> list[MemoryRecord]:
        """
        Load all persistent memories.

        Important memories are returned first,
        followed by newer memories.
        """

        rows = self.cursor.execute(
            """
            SELECT *
            FROM memories
            ORDER BY importance DESC, timestamp DESC
            """
        ).fetchall()

        return [
            self._row_to_memory(row)
            for row in rows
        ]

    # ==========================================================
    # Search Memory
    # ==========================================================

    def search(
        self,
        query: str,
    ) -> list[MemoryRecord]:
        """
        Search persistent memories.

        Current search scope:

        • content
        • category
        • source

        Results are ordered by importance and timestamp.
        """

        query = query.strip()

        if not query:

            return []

        pattern = f"%{query}%"

        rows = self.cursor.execute(
            """
            SELECT *
            FROM memories

            WHERE

                content LIKE ?
                OR category LIKE ?
                OR source LIKE ?

            ORDER BY

                importance DESC,
                timestamp DESC
            """,
            (
                pattern,
                pattern,
                pattern,
            ),
        ).fetchall()

        return [
            self._row_to_memory(row)
            for row in rows
        ]

    def delete(self, uid: str) -> bool:
        """Delete one persistent Memory record by its stable UID."""
        if not isinstance(uid, str) or not uid.strip():
            raise ValueError("uid must be a non-empty string")
        self.cursor.execute("DELETE FROM memories WHERE uid = ?", (uid,))
        deleted = self.cursor.rowcount > 0
        self.connection.commit()
        return deleted

    # ==========================================================
    # Delete All Memories
    # ==========================================================

    def clear(self) -> None:
        """
        Permanently delete all persistent memories.

        This operation is intentionally explicit.
        """

        self.cursor.execute(
            """
            DELETE FROM memories
            """
        )

        self.connection.commit()

    # ==========================================================
    # Close Storage
    # ==========================================================

    def close(self) -> None:
        """
        Close the SQLite connection.
        """

        if self.connection:

            self.connection.close()

    # ==========================================================
    # Context Manager
    # ==========================================================

    def __enter__(self):

        return self

    # ----------------------------------------------------------

    def __exit__(
        self,
        exc_type,
        exc_value,
        traceback,
    ):

        self.close()

    # ==========================================================
    # Row → MemoryRecord
    # ==========================================================

    @staticmethod
    def _row_to_memory(
        row: sqlite3.Row,
    ) -> MemoryRecord:
        """
        Convert a SQLite row into MemoryRecord.
        """

        return MemoryRecord(

            uid=row["uid"],

            timestamp=datetime.fromisoformat(
                row["timestamp"]
            ),

            category=MemoryType(
                row["category"]
            ),

            source=row["source"],

            content=row["content"],

            importance=float(
                row["importance"] or 0.0
            ),

            tags=json.loads(
                row["tags"] or "[]"
            ),

            payload=json.loads(
                row["payload"] or "{}"
            ),

            metadata=json.loads(
                row["metadata"] or "{}"
            ),

            classification=MemoryClassification(
                row["classification"] if "classification" in row.keys() and row["classification"] else "INTERNAL"
            ),

            dedupe_key=row["dedupe_key"] if "dedupe_key" in row.keys() else None,

        )

    # ==========================================================
    # Create Database
    # ==========================================================

    def _create_tables(self) -> None:
        """
        Create the persistent memory table if it does not exist.
        """

        self.cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS memories(

                uid TEXT PRIMARY KEY,

                timestamp TEXT,

                category TEXT,

                source TEXT,

                content TEXT,

                importance REAL,

                tags TEXT,

                payload TEXT,

                metadata TEXT,

                classification TEXT NOT NULL DEFAULT 'INTERNAL',

                dedupe_key TEXT UNIQUE

            )
            """
        )

        self.connection.commit()
        # Backward-compatible migration for databases created before
        # classification became a first-class MemoryRecord field.
        columns = {
            row["name"]
            for row in self.cursor.execute("PRAGMA table_info(memories)").fetchall()
        }
        if "classification" not in columns:
            self.cursor.execute(
                "ALTER TABLE memories ADD COLUMN classification TEXT NOT NULL DEFAULT 'INTERNAL'"
            )
            self.connection.commit()
        if "dedupe_key" not in columns:
            self.cursor.execute("ALTER TABLE memories ADD COLUMN dedupe_key TEXT")
            self.connection.commit()
        self.cursor.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_memories_dedupe_key ON memories(dedupe_key) WHERE dedupe_key IS NOT NULL"
        )
        self.connection.commit()
