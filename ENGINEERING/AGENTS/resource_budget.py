"""Daily free-tier usage budget and privacy-preserving request accounting.

This ledger tracks request units, not provider currency or exact token billing.
It reserves quota atomically before model execution; failed attempts are not
refunded, preventing repeated failure loops from bypassing the free allowance.
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4


FREE_DAILY_UNITS = int(os.getenv("BRAHMA_AGENT_FREE_DAILY_UNITS", "5"))
WORKFLOW_UNITS = {"single": 0, "multi_agent": 3}


class BudgetExceeded(PermissionError):
    def __init__(self, remaining: int, required: int, reset_at: str) -> None:
        self.remaining = remaining
        self.required = required
        self.reset_at = reset_at
        super().__init__(
            "Free daily allowance is exhausted or insufficient. Add your own Google AI Studio API key to continue, or try again after the daily reset."
        )


class UsageLedger:
    def __init__(self, path: str | Path | None = None, daily_units: int | None = None) -> None:
        self.path = str(path or os.getenv("BRAHMA_AGENT_AUDIT_DB", "./brahma_agent_audit.sqlite3"))
        self.daily_units = FREE_DAILY_UNITS if daily_units is None else max(0, int(daily_units))
        self._lock = threading.RLock()
        Path(self.path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS agent_usage (
                    usage_id TEXT PRIMARY KEY,
                    principal_hash TEXT NOT NULL,
                    day_utc TEXT NOT NULL,
                    workflow TEXT NOT NULL,
                    units INTEGER NOT NULL,
                    provider TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_agent_usage_principal_day ON agent_usage(principal_hash, day_utc)")
            db.commit()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def principal_hash(principal_id: str) -> str:
        return hashlib.sha256(principal_id.encode("utf-8")).hexdigest()

    @staticmethod
    def _day_and_reset(now: float | None = None) -> tuple[str, str]:
        current = datetime.fromtimestamp(now or time.time(), timezone.utc)
        day = current.strftime("%Y-%m-%d")
        reset = current.replace(hour=0, minute=0, second=0, microsecond=0)
        from datetime import timedelta
        reset += timedelta(days=1)
        return day, reset.isoformat()

    def status(self, principal_id: str) -> dict[str, Any]:
        day, reset_at = self._day_and_reset()
        digest = self.principal_hash(principal_id)
        with self._lock, self._connect() as db:
            row = db.execute(
                "SELECT COALESCE(SUM(units), 0) AS used FROM agent_usage WHERE principal_hash=? AND day_utc=? AND provider='free'",
                (digest, day),
            ).fetchone()
            used = int(row["used"])
        return {
            "plan": "free_daily_allowance",
            "daily_units": self.daily_units,
            "used_units": used,
            "remaining_units": max(0, self.daily_units - used),
            "unit_costs": dict(WORKFLOW_UNITS),
            "reset_at": reset_at,
            "byok_available": True,
            "billing_note": "Only multi-agent orchestration consumes the daily free allowance (3 units per run; 5 units/day by default). Single-specialist runs are not daily-unit limited. Provider quotas, rate limits and billing still apply.",
        }

    def reserve(self, principal_id: str, workflow: str, *, byok: bool = False) -> dict[str, Any]:
        if workflow not in WORKFLOW_UNITS:
            raise ValueError("Unsupported workflow.")
        units = WORKFLOW_UNITS[workflow]
        day, reset_at = self._day_and_reset()
        digest = self.principal_hash(principal_id)
        provider = "byok" if byok else "free"
        now = time.time()
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT COALESCE(SUM(units), 0) AS used FROM agent_usage WHERE principal_hash=? AND day_utc=? AND provider='free'",
                (digest, day),
            ).fetchone()
            used = int(row["used"])
            remaining = max(0, self.daily_units - used)
            if not byok and units > remaining:
                db.rollback()
                raise BudgetExceeded(remaining, units, reset_at)
            usage_id = str(uuid4())
            db.execute(
                """INSERT INTO agent_usage
                   (usage_id, principal_hash, day_utc, workflow, units, provider, status, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'reserved', ?)""",
                (usage_id, digest, day, workflow, units, provider, now),
            )
            db.commit()
        return {
            "usage_id": usage_id,
            "provider": provider,
            "reserved_units": units,
            "remaining_units": max(0, remaining - (units if not byok else 0)),
            "reset_at": reset_at,
        }
