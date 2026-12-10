"""Bind signed scientific-revalidation anchors to Runtime TSA attestations.

This adapter composes the existing HttpTimestampAttestationProvider and
RuntimeCheckpointFreshnessVerifier. It does not create a second TSA, key
registry, or nonce store. The injected verifier must use the trusted
TimestampAuthorityKeyRegistry and a durable remote nonce replay store in
production (enforced by RuntimeBuilder configuration).
"""
from __future__ import annotations

import base64
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from ENGINEERING.CORE.IMPLEMENTATION.runtime_checkpoint_freshness import (
    CheckpointTimestampAttestation,
    RuntimeCheckpointFreshnessVerifier,
)
from ENGINEERING.CORE.IMPLEMENTATION.runtime_tsa_provider import (
    TimestampAttestationProvider,
)


@dataclass(frozen=True)
class _SignedAnchorEnvelope:
    """Minimal checkpoint-shaped input accepted by the existing TSA provider."""
    payload: bytes
    signature: bytes

    def canonical_bytes(self) -> bytes:
        return self.payload


class TsaBoundExternalAnchorAdapter:
    """Wrap external anchor writer/reader callbacks with trusted TSA freshness.

    The writer obtains a TSA timestamp over the exact canonical signed-anchor
    payload and stores its attestation alongside the original record. The
    reader verifies timestamp signature, checkpoint binding, freshness, and
    nonce uniqueness before exposing the record to the queue's Ed25519 verifier.
    """

    def __init__(
        self,
        *,
        anchor_writer: Callable[[Mapping[str, Any]], Any],
        anchor_reader: Callable[[str], Any],
        timestamp_provider: TimestampAttestationProvider,
        freshness_verifier: RuntimeCheckpointFreshnessVerifier,
        clock: Callable[[], int] | None = None,
    ) -> None:
        for name, callback in (
            ("anchor_writer", anchor_writer),
            ("anchor_reader", anchor_reader),
            ("timestamp_provider", timestamp_provider),
            ("freshness_verifier", freshness_verifier),
        ):
            if not callable(callback) and name != "freshness_verifier":
                raise TypeError(f"{name} must be callable")
        if not callable(getattr(freshness_verifier, "verify", None)):
            raise TypeError("freshness_verifier must implement verify()")
        self._writer = anchor_writer
        self._reader = anchor_reader
        self._provider = timestamp_provider
        self._verifier = freshness_verifier
        self._clock = clock or (lambda: int(time.time()))

    @staticmethod
    def _signed_payload(record: Mapping[str, Any]) -> tuple[bytes, bytes]:
        import json
        import hashlib

        signature_text = record.get("signature")
        if record.get("signature_algorithm") != "Ed25519" or not isinstance(signature_text, str):
            raise ValueError("A signed Ed25519 anchor record is required for TSA binding")
        try:
            signature = base64.b64decode(signature_text, validate=True)
        except (ValueError, TypeError) as error:
            raise ValueError("Anchor signature encoding is invalid") from error
        unsigned = {
            key: value for key, value in record.items()
            if key not in {"signature_algorithm", "key_id", "signature", "tsa_attestation"}
        }
        digest = unsigned.get("record_sha256")
        digest_payload = {key: value for key, value in unsigned.items() if key != "record_sha256"}
        canonical_digest = hashlib.sha256(json.dumps(
            digest_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        ).encode("utf-8")).hexdigest()
        if digest != canonical_digest:
            raise ValueError("Anchor record digest is invalid before TSA timestamping")
        # The publisher signature is over the canonical unsigned record.
        # TSA imprint is SHA-256(canonical_unsigned || signature), matching
        # RuntimeCheckpointFreshnessVerifier.checkpoint_digest().
        payload = json.dumps(
            unsigned, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        ).encode("utf-8")
        return payload, signature

    def write(self, signed_record: Mapping[str, Any]) -> Any:
        if not isinstance(signed_record, Mapping):
            raise TypeError("signed_record must be a mapping")
        payload, signature = self._signed_payload(signed_record)
        attestation, tsa_signature = self._provider(_SignedAnchorEnvelope(payload, signature))
        if not isinstance(attestation, CheckpointTimestampAttestation):
            raise TypeError("timestamp provider returned an invalid attestation")
        attestation.canonical_bytes()
        stored = dict(signed_record)
        stored["tsa_attestation"] = {
            "authority_id": attestation.authority_id,
            "checkpoint_hash": attestation.checkpoint_hash,
            "timestamp": attestation.timestamp,
            "nonce": attestation.nonce,
            "policy_version": attestation.policy_version,
            "key_version": attestation.key_version,
            "signature": base64.b64encode(tsa_signature).decode("ascii"),
        }
        return self._writer(stored)

    def read(self, anchor_key: str) -> Any:
        import json

        record = self._reader(anchor_key)
        if not isinstance(record, Mapping):
            return record
        record = dict(record)
        raw = record.get("tsa_attestation")
        if not isinstance(raw, Mapping):
            raise ValueError("External anchor is missing its TSA attestation")
        required = {
            "authority_id", "checkpoint_hash", "timestamp", "nonce",
            "policy_version", "key_version", "signature",
        }
        if set(raw) != required:
            raise ValueError("TSA attestation fields do not match the contract")
        try:
            tsa_signature = base64.b64decode(raw["signature"], validate=True)
        except (ValueError, TypeError) as error:
            raise ValueError("TSA signature encoding is invalid") from error
        attestation = CheckpointTimestampAttestation(
            authority_id=raw["authority_id"],
            checkpoint_hash=raw["checkpoint_hash"],
            timestamp=raw["timestamp"],
            nonce=raw["nonce"],
            policy_version=raw["policy_version"],
            key_version=raw["key_version"],
        )
        payload, checkpoint_signature = self._signed_payload(record)
        now = self._clock()
        self._verifier.verify(
            checkpoint_payload=payload,
            checkpoint_signature=checkpoint_signature,
            attestation=attestation,
            attestation_signature=tsa_signature,
            now=now,
        )
        # The queue's signed-anchor verifier consumes only the original record.
        record.pop("tsa_attestation", None)
        return record
