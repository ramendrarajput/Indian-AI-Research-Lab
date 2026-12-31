"""Authenticated provider evidence contracts for safe dispatch recovery."""
from __future__ import annotations
from dataclasses import dataclass
import hashlib
import hmac
import json
from typing import Mapping

class ProviderEvidenceError(ValueError):
    """Provider evidence is missing, malformed, or fails authentication."""

@dataclass(frozen=True)
class VerifiedProviderEvidence:
    execution_id: str
    provider: str
    key_id: str
    idempotency_key: str
    provider_request_id: str
    outcome: str
    evidence_ref: str
    payload_digest: str

class HMACProviderEvidenceAdapter:
    """Verify provider-signed evidence using a per-provider shared secret.

    Signature is HMAC-SHA256 over canonical JSON of six required fields.
    This verifies authenticity/integrity only when the secret is securely
    provisioned and rotated; it does not fetch provider data itself.
    """
    _FIELDS = ("execution_id", "provider", "key_id", "idempotency_key",
               "provider_request_id", "outcome", "evidence_ref")
    _OUTCOMES = {"completed", "not_executed", "unknown"}

    def __init__(
        self, *, provider: str, secret: bytes | None = None,
        keys: Mapping[str, bytes] | None = None, active_key_id: str = "default",
    ):
        if not isinstance(provider, str) or not provider.strip():
            raise ProviderEvidenceError("provider identity is required")
        keyring = dict(keys or {})
        if secret is not None:
            if keyring:
                raise ProviderEvidenceError("provide either secret or keys, not both")
            keyring = {"default": secret}
        if not keyring or any(
            not isinstance(k, str) or not k.strip()
            or not isinstance(v, bytes) or len(v) < 32
            for k, v in keyring.items()
        ):
            raise ProviderEvidenceError("keyring requires named secrets of at least 32 bytes")
        if active_key_id not in keyring:
            raise ProviderEvidenceError("active key ID is not present in keyring")
        self._provider = provider.strip()
        self._keys = keyring
        self._active_key_id = active_key_id

    @classmethod
    def canonical_payload(cls, payload: Mapping[str, str]) -> bytes:
        if not isinstance(payload, Mapping):
            raise ProviderEvidenceError("provider evidence payload must be a mapping")
        data = {field: payload.get(field) for field in cls._FIELDS}
        if any(not isinstance(v, str) or not v.strip() for v in data.values()):
            raise ProviderEvidenceError("provider evidence fields must be non-empty strings")
        if data["outcome"] not in cls._OUTCOMES:
            raise ProviderEvidenceError("provider outcome is invalid")
        return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()

    def sign_for_testing(self, payload: Mapping[str, str]) -> str:
        key_id = payload.get("key_id", self._active_key_id)
        if key_id not in self._keys:
            raise ProviderEvidenceError("unknown signing key ID")
        signed = dict(payload)
        signed["key_id"] = key_id
        return hmac.new(self._keys[key_id], self.canonical_payload(signed), hashlib.sha256).hexdigest()

    def verify(self, *, payload: Mapping[str, str], signature: str,
               expected_execution_id: str, expected_idempotency_key: str) -> VerifiedProviderEvidence:
        canonical = self.canonical_payload(payload)
        if payload.get("provider") != self._provider:
            raise ProviderEvidenceError("provider identity mismatch")
        if payload.get("execution_id") != expected_execution_id:
            raise ProviderEvidenceError("execution identity mismatch")
        if payload.get("idempotency_key") != expected_idempotency_key:
            raise ProviderEvidenceError("idempotency key mismatch")
        if not isinstance(signature, str) or not signature.strip():
            raise ProviderEvidenceError("provider signature is required")
        key_id = payload.get("key_id")
        secret = self._keys.get(key_id)
        if secret is None:
            raise ProviderEvidenceError("provider evidence key ID is not trusted")
        expected = hmac.new(secret, canonical, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature.strip().lower()):
            raise ProviderEvidenceError("provider evidence signature verification failed")
        data = json.loads(canonical.decode())
        return VerifiedProviderEvidence(**data, payload_digest=hashlib.sha256(canonical).hexdigest())
