"""PostgreSQL transaction boundary for one-time Learning approvals."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from typing import Any, Callable
from uuid import uuid4


@dataclass(frozen=True, slots=True)
class LearningAuthorization:
    allowed: bool
    reason: str
    event_id: str | None = None
    idempotent_replay: bool = False


class PostgreSQLLearningApprovalLedger:
    """Atomically consume an approval and persist event plus audit outbox.

    This does not issue approvals, authenticate reviewers, evaluate policy,
    deliver outbox events, or apply LearningResult. Trusted upstream controls
    must establish those facts before this method is called.
    """
    ACTION = "agent.learning.promote.knowledge"

    def __init__(self, *, connection_factory: Callable[[], Any]) -> None:
        if not callable(connection_factory):
            raise TypeError("connection_factory must be callable")
        self._connect = connection_factory

    @staticmethod
    def _valid_digest(value: str) -> bool:
        return (isinstance(value, str) and len(value) == 64
                and all(c in "0123456789abcdef" for c in value))

    @staticmethod
    def _canonical(payload: dict[str, Any]) -> tuple[dict[str, Any], str]:
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False)
        return json.loads(raw), hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def revoke(self, *, approval_reference: str, revoked_by: str,
              now: datetime | None = None) -> bool:
        """Revoke an unused approval, serialized against consumption.

        Authentication and authorization of the revoker are the caller's
        responsibility. Both revoke and consume lock the same approval row.
        Returns False if the approval is absent or no longer ISSUED.
        """
        if (not isinstance(approval_reference, str) or not approval_reference.strip()
                or not isinstance(revoked_by, str) or not revoked_by.strip()):
            return False
        instant = now or datetime.now(timezone.utc)
        if instant.tzinfo is None:
            return False
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(
                """SELECT status FROM brahma_learning_approvals
                   WHERE approval_reference=%s FOR UPDATE""",
                (approval_reference,),
            )
            row = cur.fetchone()
            if row is None or row[0] != "ISSUED":
                conn.rollback()
                return False
            cur.execute(
                """UPDATE brahma_learning_approvals
                   SET status='REVOKED', revoked_at=%s, revoked_by=%s
                   WHERE approval_reference=%s AND status='ISSUED'""",
                (instant, revoked_by, approval_reference),
            )
            if cur.rowcount != 1:
                conn.rollback()
                return False
            conn.commit()
            return True
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def authorize_and_consume(
        self, *, approval_reference: str, idempotency_key: str,
        principal_id: str, reviewer_id: str, proposal_id: str,
        proposal_digest: str, action: str, resource: str,
        policy_version: str, now: datetime | None = None,
    ) -> LearningAuthorization:
        required = (approval_reference, idempotency_key, principal_id,
                    reviewer_id, proposal_id, action, resource, policy_version)
        if any(not isinstance(v, str) or not v.strip() for v in required):
            return LearningAuthorization(False, "invalid_request")
        if not self._valid_digest(proposal_digest) or action != self.ACTION:
            return LearningAuthorization(False, "invalid_proposal_or_action")
        instant = now or datetime.now(timezone.utc)
        if instant.tzinfo is None:
            return LearningAuthorization(False, "timezone_aware_time_required")

        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(
                """SELECT event_id, approval_reference, proposal_id, proposal_digest,
                          principal_id, reviewer_id, action, resource, policy_version
                   FROM brahma_learning_authorization_events WHERE idempotency_key=%s""",
                (idempotency_key,),
            )
            prior = cur.fetchone()
            if prior is not None:
                expected = (approval_reference, proposal_id, proposal_digest,
                            principal_id, reviewer_id, action, resource, policy_version)
                if tuple(prior[i] for i in range(1, 9)) == expected:
                    conn.commit()
                    return LearningAuthorization(True, "already_committed", str(prior[0]), True)
                conn.rollback()
                return LearningAuthorization(False, "idempotency_key_conflict")

            cur.execute(
                """SELECT approval_reference, proposal_id, proposal_digest, proposer_id,
                          reviewer_id, action, resource, policy_version, issued_at,
                          expires_at, status
                   FROM brahma_learning_approvals
                   WHERE approval_reference=%s FOR UPDATE""",
                (approval_reference,),
            )
            row = cur.fetchone()
            if row is None:
                conn.rollback()
                return LearningAuthorization(False, "approval_not_found")
            (ref, approved_id, approved_digest, proposer, approved_reviewer,
             approved_action, approved_resource, approved_policy,
             issued_at, expires_at, status) = row
            if status == "CONSUMED":
                # A same-key concurrent retry may have checked the event table
                # before the first caller committed, then waited on this row lock.
                cur.execute(
                    """SELECT event_id, proposal_id, proposal_digest, principal_id,
                              reviewer_id, action, resource, policy_version
                       FROM brahma_learning_authorization_events
                       WHERE approval_reference=%s AND idempotency_key=%s""",
                    (approval_reference, idempotency_key),
                )
                committed = cur.fetchone()
                expected = (proposal_id, proposal_digest, principal_id, reviewer_id,
                            action, resource, policy_version)
                if committed is not None and tuple(committed[i] for i in range(1, 8)) == expected:
                    conn.commit()
                    return LearningAuthorization(True, "already_committed",
                                                 str(committed[0]), True)
                conn.rollback()
                return LearningAuthorization(False, "approval_not_issuable")
            if status != "ISSUED":
                conn.rollback()
                return LearningAuthorization(False, "approval_not_issuable")
            if instant < issued_at or instant >= expires_at:
                conn.rollback()
                return LearningAuthorization(False, "approval_expired_or_not_yet_valid")
            # Self-approval means the reviewer is also the proposal author.
            # The requesting principal may legitimately be the proposing agent;
            # the independent reviewer identity is the separation-of-duties check.
            if proposer == reviewer_id:
                conn.rollback()
                return LearningAuthorization(False, "self_approval_forbidden")
            binding = (ref == approval_reference and approved_id == proposal_id
                       and approved_digest == proposal_digest
                       and approved_reviewer == reviewer_id
                       and approved_action == action and approved_resource == resource
                       and approved_policy == policy_version)
            if not binding:
                conn.rollback()
                return LearningAuthorization(False, "approval_binding_mismatch")

            event_id = str(uuid4())
            payload, digest = self._canonical({
                "event_id": event_id, "approval_reference": approval_reference,
                "idempotency_key": idempotency_key, "proposal_id": proposal_id,
                "proposal_digest": proposal_digest, "principal_id": principal_id,
                "reviewer_id": reviewer_id, "action": action, "resource": resource,
                "policy_version": policy_version, "decision": "ALLOW",
                "occurred_at": instant.isoformat(),
            })
            cur.execute(
                """INSERT INTO brahma_learning_authorization_events
                   (event_id,approval_reference,idempotency_key,proposal_id,proposal_digest,
                    principal_id,reviewer_id,action,resource,policy_version,decision,
                    occurred_at,canonical_payload,payload_digest)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'ALLOW',%s,%s::jsonb,%s)""",
                (event_id, approval_reference, idempotency_key, proposal_id,
                 proposal_digest, principal_id, reviewer_id, action, resource,
                 policy_version, instant, json.dumps(payload), digest),
            )
            cur.execute(
                """INSERT INTO brahma_learning_audit_outbox
                   (event_id,canonical_payload,payload_digest) VALUES (%s,%s::jsonb,%s)""",
                (event_id, json.dumps(payload), digest),
            )
            cur.execute(
                """UPDATE brahma_learning_approvals
                   SET status='CONSUMED',consumed_event_id=%s,consumed_idempotency_key=%s
                   WHERE approval_reference=%s AND status='ISSUED'""",
                (event_id, idempotency_key, approval_reference),
            )
            if cur.rowcount != 1:
                raise RuntimeError("approval state changed during consumption")
            conn.commit()
            return LearningAuthorization(True, "committed", event_id)
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
