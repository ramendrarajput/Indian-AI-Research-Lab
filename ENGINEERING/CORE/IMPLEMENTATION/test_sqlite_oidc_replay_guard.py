"""Tests for durable SQLite OIDC replay protection."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ENGINEERING.CORE.IMPLEMENTATION.sqlite_oidc_replay_guard import SQLiteOIDCReplayGuard


class SQLiteOIDCReplayGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / "replay.sqlite3")

    def tearDown(self):
        self.temp.cleanup()

    def test_token_id_is_shared_across_guard_instances(self):
        first = SQLiteOIDCReplayGuard(self.path)
        second = SQLiteOIDCReplayGuard(self.path)
        self.assertTrue(first.consume("issuer", "jti-1", 200, 100))
        self.assertFalse(second.consume("issuer", "jti-1", 200, 100))

    def test_expired_entries_are_cleaned_and_can_be_reused(self):
        guard = SQLiteOIDCReplayGuard(self.path)
        self.assertTrue(guard.consume("issuer", "jti-1", 110, 100))
        self.assertTrue(guard.consume("issuer", "jti-1", 220, 120))

    def test_concurrent_consumption_has_exactly_one_winner(self):
        guards = [SQLiteOIDCReplayGuard(self.path) for _ in range(8)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(
                lambda guard: guard.consume("issuer", "same-jti", 200, 100),
                guards,
            ))
        self.assertEqual(sum(results), 1)

    def test_memory_database_is_rejected(self):
        with self.assertRaises(ValueError):
            SQLiteOIDCReplayGuard(":memory:")

    def test_expired_token_is_not_consumed(self):
        guard = SQLiteOIDCReplayGuard(self.path)
        self.assertFalse(guard.consume("issuer", "old-jti", 99, 100))


if __name__ == "__main__":
    unittest.main()
