"""Durable cross-process OIDC assertion replay protection using SQLite."""
from __future__ import annotations

import sqlite3
from pathlib import Path


class SQLiteOIDCReplayGuard:
    """Atomically consume (issuer, jti) until expiry in a shared SQLite database.

    Use the same database file for every Runtime instance in the trust domain.
    The database must be on storage with reliable SQLite locking semantics.
    """

    def __init__(self, database_path: str, *, timeout_seconds: float = 10.0) -> None:
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be a non-empty path")
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self._path = str(Path(database_path))
        if self._path == ":memory:":
            raise ValueError("A shared file-backed database is required for cross-process replay protection")
        self._timeout = float(timeout_seconds)
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS oidc_assertion_replay (
                    issuer TEXT NOT NULL,
                    token_id TEXT NOT NULL,
                    expires_at INTEGER NOT NULL,
                    consumed_at INTEGER NOT NULL,
                    PRIMARY KEY (issuer, token_id)
                )
                """
            )

    def _connect(self):
        connection = sqlite3.connect(self._path, timeout=self._timeout, isolation_level=None)
        connection.execute("PRAGMA busy_timeout = %d" % int(self._timeout * 1000))
        return connection

    def consume(self, issuer: str, token_id: str, expires_at: int, now: int) -> bool:
        values = (issuer, token_id)
        if any(not isinstance(value, str) or not value.strip() for value in values):
            raise ValueError("issuer and token_id must be non-empty strings")
        for name, value in (("expires_at", expires_at), ("now", now)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{name} must be an integer timestamp")
        if expires_at <= now:
            return False

        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "DELETE FROM oidc_assertion_replay WHERE expires_at <= ?",
                (now,),
            )
            try:
                connection.execute(
                    """
                    INSERT INTO oidc_assertion_replay
                        (issuer, token_id, expires_at, consumed_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (issuer, token_id, expires_at, now),
                )
            except sqlite3.IntegrityError:
                connection.execute("ROLLBACK")
                return False
            connection.execute("COMMIT")
            return True
        except Exception:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()
