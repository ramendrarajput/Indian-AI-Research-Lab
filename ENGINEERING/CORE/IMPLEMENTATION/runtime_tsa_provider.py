"""Deployment-facing TSA HTTP adapter and remote nonce-store contracts.

The TSA endpoint is an independently operated trust boundary. This module
never creates signing keys and accepts only HTTPS endpoints.
"""
from __future__ import annotations

import base64
import json
import secrets
from typing import Protocol
from urllib.error import URLError, HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from .runtime_checkpoint_freshness import (
    CheckpointTimestampAttestation,
    RuntimeCheckpointFreshnessVerifier,
)


class RemoteTimestampNonceStore(Protocol):
    """Remote durable anti-replay anchor with atomic consume semantics."""

    def consume(self, *, authority_id: str, nonce: str, consumed_at: int) -> None:
        """Atomically record nonce or raise on replay/storage failure."""


class TimestampAttestationProvider(Protocol):
    def __call__(self, checkpoint) -> tuple[CheckpointTimestampAttestation, bytes]:
        """Return a freshly issued attestation and its TSA signature."""


class HttpTimestampAttestationProvider:
    """Request signed checkpoint timestamps from a configured HTTPS TSA.

    Wire request:
      {"schema_version":2,"authority_id":...,"checkpoint_hash":...,"nonce":...}

    Wire response:
      {"schema_version":2,"authority_id":...,"checkpoint_hash":...,
       "timestamp":unix_seconds,"nonce":...,"policy_version":1,"key_version":1,
       "signature":"base64-ed25519-signature"}
    """

    def __init__(self, *, endpoint: str, authority_id: str,
                 timeout_seconds: float = 5.0, maximum_response_bytes: int = 16384,
                 opener=None) -> None:
        parsed = urlsplit(endpoint) if isinstance(endpoint, str) else None
        if (parsed is None or parsed.scheme != "https" or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.fragment):
            raise ValueError("TSA endpoint must be an HTTPS URL without credentials or fragment.")
        if not isinstance(authority_id, str) or not authority_id.strip():
            raise ValueError("A TSA authority ID is required.")
        if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
                or timeout_seconds <= 0):
            raise ValueError("timeout_seconds must be positive.")
        if (isinstance(maximum_response_bytes, bool) or not isinstance(maximum_response_bytes, int)
                or maximum_response_bytes < 256):
            raise ValueError("maximum_response_bytes must be at least 256.")
        self._endpoint = endpoint
        self._authority_id = authority_id
        self._timeout = float(timeout_seconds)
        self._maximum_response_bytes = maximum_response_bytes
        self._opener = opener or urlopen

    def __call__(self, checkpoint) -> tuple[CheckpointTimestampAttestation, bytes]:
        payload = checkpoint.canonical_bytes()
        signature = checkpoint.signature
        digest = RuntimeCheckpointFreshnessVerifier.checkpoint_digest(payload, signature)
        nonce = secrets.token_urlsafe(32)
        request_body = json.dumps({
            "schema_version": 2, "authority_id": self._authority_id,
            "checkpoint_hash": digest, "nonce": nonce,
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")
        request = Request(
            self._endpoint, data=request_body, method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            response = self._opener(request, timeout=self._timeout)
            with response:
                content_type = response.headers.get("Content-Type", "")
                if "application/json" not in content_type.lower():
                    raise ValueError("TSA response must use application/json.")
                body = response.read(self._maximum_response_bytes + 1)
        except (HTTPError, URLError, TimeoutError, OSError) as error:
            raise ConnectionError("Trusted Timestamp Authority request failed.") from error
        if len(body) > self._maximum_response_bytes:
            raise ValueError("TSA response exceeds configured size limit.")
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("TSA returned malformed JSON.") from error
        required = {
            "schema_version", "authority_id", "checkpoint_hash",
            "timestamp", "nonce", "policy_version", "key_version", "signature",
        }
        if not isinstance(data, dict) or set(data) != required:
            raise ValueError("TSA response fields do not match the versioned contract.")
        if data["schema_version"] != 2:
            raise ValueError("Unsupported TSA response schema version.")
        if data["authority_id"] != self._authority_id:
            raise ValueError("TSA response authority does not match configured authority.")
        if data["checkpoint_hash"] != digest or data["nonce"] != nonce:
            raise ValueError("TSA response does not match the outstanding request.")
        if (isinstance(data["timestamp"], bool) or not isinstance(data["timestamp"], int)
                or isinstance(data["policy_version"], bool)
                or not isinstance(data["policy_version"], int)
                or isinstance(data["key_version"], bool) or not isinstance(data["key_version"], int)
                or data["key_version"] < 1):
            raise ValueError("TSA timestamp and policy version must be integers.")
        if not isinstance(data["signature"], str):
            raise ValueError("TSA signature must be base64 text.")
        try:
            signature_bytes = base64.b64decode(data["signature"], validate=True)
        except (ValueError, base64.binascii.Error) as error:
            raise ValueError("TSA signature is not valid base64.") from error
        if len(signature_bytes) != 64:
            raise ValueError("TSA Ed25519 signature must be exactly 64 bytes.")
        attestation = CheckpointTimestampAttestation(
            authority_id=data["authority_id"],
            checkpoint_hash=data["checkpoint_hash"],
            timestamp=data["timestamp"],
            nonce=data["nonce"],
            policy_version=data["policy_version"],
            key_version=data["key_version"],
        )
        attestation.canonical_bytes()
        return attestation, signature_bytes
