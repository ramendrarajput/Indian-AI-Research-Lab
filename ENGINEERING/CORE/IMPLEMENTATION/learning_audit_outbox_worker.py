"""Leased, retryable delivery worker for the Learning audit outbox.

Delivery is at-least-once. The downstream audit sink MUST deduplicate on
event_id; exactly-once delivery across PostgreSQL and a remote sink cannot be
claimed without a distributed transaction.
"""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import hashlib
from typing import Any, Callable
from uuid import uuid4


@dataclass(frozen=True, slots=True)
class OutboxDelivery:
    event_id: str
    delivered: bool
    reason: str


class LearningAuditOutboxWorker:
    def __init__(
        self, *, connection_factory: Callable[[], Any],
        publisher: Callable[[str, dict[str, Any], str], None],
        lease_seconds: int = 60, max_attempts: int = 12,
        base_retry_seconds: int = 5, max_retry_seconds: int = 3600,
    ) -> None:
        if not callable(connection_factory) or not callable(publisher):
            raise TypeError("connection_factory and publisher must be callable")
        if lease_seconds < 1 or max_attempts < 1 or base_retry_seconds < 1:
            raise ValueError("lease, attempts, and retry delay must be positive")
        if max_retry_seconds < base_retry_seconds:
            raise ValueError("max_retry_seconds must be >= base_retry_seconds")
        self._connect, self._publish = connection_factory, publisher
        self._lease_seconds, self._max_attempts = lease_seconds, max_attempts
        self._base_retry_seconds, self._max_retry_seconds = base_retry_seconds, max_retry_seconds

    def _claim(self, now: datetime) -> tuple[str, dict[str, Any], str, str] | None:
        token = str(uuid4())
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(
                """WITH candidate AS (
                     SELECT event_id FROM brahma_learning_audit_outbox
                     WHERE delivery_status IN ('PENDING','FAILED')
                       AND attempts < %s AND next_attempt_at <= %s
                       AND (lease_expires_at IS NULL OR lease_expires_at <= %s)
                     ORDER BY next_attempt_at, event_id
                     FOR UPDATE SKIP LOCKED LIMIT 1
                   )
                   UPDATE brahma_learning_audit_outbox AS o
                   SET lease_token=%s, lease_expires_at=%s,
                       attempts=o.attempts+1, last_attempt_at=%s
                   FROM candidate c WHERE o.event_id=c.event_id
                   RETURNING o.event_id, o.canonical_payload, o.payload_digest""",
                (self._max_attempts, now, now, token,
                 now + timedelta(seconds=self._lease_seconds), now),
            )
            row = cur.fetchone()
            conn.commit()
            if row is None:
                return None
            payload = row[1]
            if isinstance(payload, str):
                payload = json.loads(payload)
            return str(row[0]), payload, str(row[2]), token
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _mark_delivered(self, event_id: str, token: str, now: datetime) -> bool:
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(
                """UPDATE brahma_learning_audit_outbox
                   SET delivery_status='DELIVERED', delivered_at=%s,
                       lease_token=NULL, lease_expires_at=NULL, last_error=NULL
                   WHERE event_id=%s AND lease_token=%s
                     AND delivery_status <> 'DELIVERED'""",
                (now, event_id, token),
            )
            ok = cur.rowcount == 1
            conn.commit()
            return ok
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _mark_failed(self, event_id: str, token: str, error: str, now: datetime) -> None:
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(
                """UPDATE brahma_learning_audit_outbox
                   SET delivery_status=CASE WHEN attempts >= %s THEN 'DEAD' ELSE 'FAILED' END,
                       last_error=%s,
                       next_attempt_at=%s, lease_token=NULL, lease_expires_at=NULL
                   WHERE event_id=%s AND lease_token=%s
                     AND delivery_status <> 'DELIVERED'""",
                (self._max_attempts, error[:2000],
                 now + timedelta(seconds=self._retry_delay_for_event(event_id)),
                 event_id, token),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _retry_delay_for_event(self, event_id: str) -> int:
        # Stable bounded delay; the DB attempt count is authoritative for
        # claiming. A deterministic base delay avoids introducing hidden RNG.
        return min(self._base_retry_seconds, self._max_retry_seconds)

    def run_once(self, *, now: datetime | None = None) -> OutboxDelivery | None:
        instant = now or datetime.now(timezone.utc)
        if instant.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        claimed = self._claim(instant)
        if claimed is None:
            return None
        event_id, payload, digest, token = claimed
        try:
            canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                   ensure_ascii=False, allow_nan=False)
            actual_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            if actual_digest != digest:
                raise ValueError("outbox payload digest mismatch")
            # Publisher contract: idempotently persist/accept event_id.
            self._publish(event_id, payload, digest)
        except Exception as exc:
            self._mark_failed(event_id, token, f"{type(exc).__name__}: {exc}", instant)
            return OutboxDelivery(event_id, False, "delivery_failed_retry_scheduled")
        if not self._mark_delivered(event_id, token, instant):
            # Lease may have expired and been reclaimed. The publisher must
            # deduplicate event_id; a later worker can safely confirm delivery.
            return OutboxDelivery(event_id, False, "lease_lost_after_publish")
        return OutboxDelivery(event_id, True, "delivered")
