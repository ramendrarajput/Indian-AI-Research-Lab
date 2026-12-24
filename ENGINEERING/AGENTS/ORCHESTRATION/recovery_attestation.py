"""Cryptographic verification primitives for task-recovery evidence and approvals.

Records must be loaded from deployment-controlled registries. References alone
are never treated as evidence or approval. Ed25519 public keys are supplied by
trusted issuer/operator key registries; private keys remain outside the Runtime.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Mapping


def _canonical(value: Mapping[str, object]) -> bytes:
    try:
        return json.dumps(dict(value), sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("Recovery attestation must contain canonical JSON values.") from exc


def _verify_ed25519(public_key: bytes, signature: bytes, payload: bytes) -> None:
    if not isinstance(public_key, bytes) or len(public_key) != 32:
        raise ValueError("Ed25519 public key must contain 32 raw bytes.")
    if not isinstance(signature, bytes) or len(signature) != 64:
        raise PermissionError("Recovery attestation signature is malformed.")
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise RuntimeError("Recovery attestation verification requires cryptography.") from exc
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(signature, payload)
    except InvalidSignature:
        raise PermissionError("Recovery attestation signature verification failed.") from None


@dataclass(frozen=True, slots=True)
class VerifiedRecoveryAuthorization:
    task_id: str
    attempt: int
    idempotency_key: str
    outcome: str
    evidence_ref: str
    approval_ref: str
    evidence_digest: str
    approval_principal_id: str


class RecoveryAttestationVerifier:
    """Verify signed evidence and task/attempt-bound operator approval."""

    def __init__(self, *, evidence_issuer_keys: Mapping[str, bytes],
                 operator_keys: Mapping[str, bytes],
                 revoked_evidence_key_ids: frozenset[str] = frozenset(),
                 revoked_operator_key_ids: frozenset[str] = frozenset()) -> None:
        self._evidence_keys = dict(evidence_issuer_keys)
        self._operator_keys = dict(operator_keys)
        self._revoked_evidence_key_ids = frozenset(revoked_evidence_key_ids)
        self._revoked_operator_key_ids = frozenset(revoked_operator_key_ids)

    def verify_with_revocation_state(self, *, revoked_key_ids: frozenset[str],
                                     **verification_arguments) -> VerifiedRecoveryAuthorization:
        """Verify against a revocation set read inside the caller's DB transaction."""
        if not isinstance(revoked_key_ids, (set, frozenset)):
            raise TypeError("revoked_key_ids must be a set or frozenset.")
        verifier = RecoveryAttestationVerifier(
            evidence_issuer_keys=self._evidence_keys,
            operator_keys=self._operator_keys,
            revoked_evidence_key_ids=self._revoked_evidence_key_ids | frozenset(revoked_key_ids),
            revoked_operator_key_ids=self._revoked_operator_key_ids | frozenset(revoked_key_ids),
        )
        return verifier.verify(**verification_arguments)

    def verify_with_revocation_controller(self, *, revocation_controller,
                                          **verification_arguments) -> VerifiedRecoveryAuthorization:
        """Verify attestations while holding the shared durable revocation lock.

        The controller must use a trusted, deployment-managed checkpoint DB.
        Snapshot acceptance is serialized with this verification, so a key
        cannot be used concurrently with a revocation being committed.
        """
        transaction = getattr(revocation_controller, "key_use_transaction", None)
        if not callable(transaction):
            raise TypeError("revocation_controller must provide key_use_transaction().")
        with transaction() as revoked_key_ids:
            if not isinstance(revoked_key_ids, (set, frozenset)):
                raise TypeError("revocation controller returned an invalid key set.")
            verifier = RecoveryAttestationVerifier(
                evidence_issuer_keys=self._evidence_keys,
                operator_keys=self._operator_keys,
                revoked_evidence_key_ids=self._revoked_evidence_key_ids | frozenset(revoked_key_ids),
                revoked_operator_key_ids=self._revoked_operator_key_ids | frozenset(revoked_key_ids),
            )
            return verifier.verify(**verification_arguments)

    def verify(self, *, task_id: str, attempt: int, idempotency_key: str,
               outcome: str, evidence_ref: str, evidence_record: Mapping[str, object],
               evidence_bytes: bytes, approval_ref: str,
               approval_record: Mapping[str, object], now: int,
               minimum_approvals: int = 1) -> VerifiedRecoveryAuthorization:
        if (not isinstance(task_id, str) or not task_id
                or isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1
                or not isinstance(idempotency_key, str) or not idempotency_key
                or outcome not in {"SUCCEEDED", "FAILED"}
                or not isinstance(evidence_ref, str) or not evidence_ref
                or not isinstance(approval_ref, str) or not approval_ref
                or not isinstance(evidence_bytes, bytes)
                or isinstance(now, bool) or not isinstance(now, int)
                or isinstance(minimum_approvals, bool) or not isinstance(minimum_approvals, int)
                or minimum_approvals < 1):
            raise ValueError("Invalid recovery authorization request.")
        evidence = dict(evidence_record)
        evidence_signature = evidence.pop("signature", None)
        evidence_key_id = evidence.get("issuer_key_id")
        if evidence.get("evidence_ref") != evidence_ref:
            raise PermissionError("Evidence reference does not match the trusted record.")
        if evidence.get("task_id") != task_id or evidence.get("attempt") != attempt:
            raise PermissionError("Evidence is not bound to this task attempt.")
        if evidence.get("outcome") != outcome:
            raise PermissionError("Evidence outcome does not match requested reconciliation.")
        digest = hashlib.sha256(evidence_bytes).hexdigest()
        if evidence.get("content_sha256") != digest:
            raise PermissionError("Evidence content digest mismatch.")
        if evidence_key_id in self._revoked_evidence_key_ids:
            raise PermissionError("Evidence issuer key has been revoked.")
        evidence_key = self._evidence_keys.get(evidence_key_id)
        if evidence_key is None:
            raise PermissionError("Evidence issuer key is not trusted.")
        _verify_ed25519(evidence_key, evidence_signature, _canonical(evidence))

        approval = dict(approval_record)
        signatures = approval.pop("signatures", None)
        if approval.get("approval_ref") != approval_ref:
            raise PermissionError("Approval reference does not match the trusted record.")
        expected = {
            "task_id": task_id, "attempt": attempt,
            "idempotency_key": idempotency_key, "outcome": outcome,
            "evidence_ref": evidence_ref, "evidence_digest": digest,
        }
        for key, value in expected.items():
            if approval.get(key) != value:
                raise PermissionError(f"Approval is not bound to {key}.")
        expires_at = approval.get("expires_at")
        issued_at = approval.get("issued_at")
        if (isinstance(issued_at, bool) or not isinstance(issued_at, int)
                or isinstance(expires_at, bool) or not isinstance(expires_at, int)
                or issued_at > now or expires_at <= now):
            raise PermissionError("Approval is expired or not yet valid.")
        if not isinstance(signatures, list):
            raise PermissionError("Approval signatures are missing.")
        signed_payload = _canonical(approval)
        accepted_principals: set[str] = set()
        accepted_key_fingerprints: set[str] = set()
        for item in signatures:
            if not isinstance(item, Mapping):
                continue
            principal_id = item.get("principal_id")
            key_id = item.get("key_id")
            signature = item.get("signature")
            if not isinstance(principal_id, str) or not principal_id or principal_id in accepted_principals:
                continue
            if key_id in self._revoked_operator_key_ids:
                continue
            public_key = self._operator_keys.get(key_id)
            if public_key is None:
                continue
            key_fingerprint = hashlib.sha256(public_key).hexdigest()
            if key_fingerprint in accepted_key_fingerprints:
                continue
            try:
                _verify_ed25519(public_key, signature, signed_payload)
            except (PermissionError, ValueError):
                continue
            accepted_principals.add(principal_id)
            accepted_key_fingerprints.add(key_fingerprint)
        if len(accepted_principals) < minimum_approvals:
            raise PermissionError("Insufficient distinct trusted operator approvals.")
        return VerifiedRecoveryAuthorization(
            task_id=task_id, attempt=attempt, idempotency_key=idempotency_key,
            outcome=outcome, evidence_ref=evidence_ref, approval_ref=approval_ref,
            evidence_digest=digest, approval_principal_id=",".join(sorted(accepted_principals)),
        )
