"""Ed25519 authentication for serialized Agent message envelopes.

Key custody and trusted key registration belong to the deployment control plane.
A valid signature authenticates bytes to a registered key; it does not grant
SAEL permission or prove that payload claims are true.
"""
from __future__ import annotations

import base64
import binascii
import json
from typing import Any, Mapping

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from .agent_message_envelope import AgentMessageEnvelope
from .agent_key_registry import SQLiteAgentKeyRegistry


def _canonical_json(value: dict[str, Any]) -> bytes:
    """Serialize only strict JSON values with deterministic UTF-8 encoding."""
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as error:
        raise ValueError("message is not canonical JSON data") from error


def sign_agent_message(
    envelope: AgentMessageEnvelope, *, key_id: str,
    signing_key: Ed25519PrivateKey,
) -> dict[str, Any]:
    """Return a signed transport record; private key is never serialized."""
    if not isinstance(envelope, AgentMessageEnvelope):
        raise TypeError("envelope must be an AgentMessageEnvelope")
    if type(key_id) is not str or not key_id or key_id != key_id.strip() or len(key_id) > 128:
        raise ValueError("key_id must be a canonical non-empty string")
    if not isinstance(signing_key, Ed25519PrivateKey):
        raise TypeError("signing_key must be an Ed25519PrivateKey")
    body = envelope.to_dict()
    signature = signing_key.sign(_canonical_json(body))
    return {
        "key_id": key_id,
        "envelope": body,
        "signature": base64.b64encode(signature).decode("ascii"),
    }


def verify_agent_message(
    signed_message: dict[str, Any], *,
    trusted_keys: Mapping[str, Ed25519PublicKey],
    expected_recipient: str | None = None,
) -> AgentMessageEnvelope:
    """Verify trusted-key signature before parsing or accepting the envelope."""
    if type(signed_message) is not dict or set(signed_message) != {
        "key_id", "envelope", "signature"
    }:
        raise ValueError("signed message fields do not match the transport schema")
    key_id = signed_message["key_id"]
    if type(key_id) is not str or not key_id or key_id != key_id.strip():
        raise PermissionError("untrusted signing key identity")
    public_key = trusted_keys.get(key_id)
    if not isinstance(public_key, Ed25519PublicKey):
        raise PermissionError("untrusted signing key identity")
    encoded_signature = signed_message["signature"]
    if type(encoded_signature) is not str:
        raise PermissionError("invalid message signature encoding")
    try:
        signature = base64.b64decode(encoded_signature, validate=True)
    except (binascii.Error, ValueError):
        raise PermissionError("invalid message signature encoding") from None
    if len(signature) != 64:
        raise PermissionError("invalid message signature length")
    body = signed_message["envelope"]
    if type(body) is not dict:
        raise ValueError("signed envelope must be an object")
    try:
        public_key.verify(signature, _canonical_json(body))
    except (InvalidSignature, ValueError):
        raise PermissionError("message signature verification failed") from None
    envelope = AgentMessageEnvelope.from_dict(body)
    if expected_recipient is not None and envelope.recipient_agent != expected_recipient:
        raise PermissionError("message recipient does not match receiving Agent")
    return envelope

def verify_and_accept_registered_agent_message(
    signed_message: dict[str, Any], *,
    key_registry: SQLiteAgentKeyRegistry,
    receipt_ledger: Any,
    expected_sender: str,
    expected_recipient: str,
) -> AgentMessageEnvelope:
    """Authenticate sender, bind recipient, then atomically reject message replay."""
    from .agent_message_receipt_ledger import SQLiteMessageReceiptLedger
    if not isinstance(receipt_ledger, SQLiteMessageReceiptLedger):
        raise TypeError("receipt_ledger must be a SQLiteMessageReceiptLedger")
    envelope = verify_registered_agent_message(
        signed_message, key_registry=key_registry,
        expected_sender=expected_sender,
        expected_recipient=expected_recipient,
    )
    # Acceptance is recorded only after cryptographic and identity checks pass.
    receipt_ledger.accept(envelope)
    return envelope


def verify_registered_agent_message(
    signed_message: dict[str, Any], *,
    key_registry: SQLiteAgentKeyRegistry,
    expected_sender: str,
    expected_recipient: str,
) -> AgentMessageEnvelope:
    """Verify a message against the durable key registry and both Agent identities."""
    if not isinstance(key_registry, SQLiteAgentKeyRegistry):
        raise TypeError("key_registry must be a SQLiteAgentKeyRegistry")
    if type(expected_sender) is not str or not expected_sender:
        raise ValueError("expected_sender is required")
    if type(expected_recipient) is not str or not expected_recipient:
        raise ValueError("expected_recipient is required")
    if type(signed_message) is not dict:
        raise ValueError("signed message must be an object")
    key_id = signed_message.get("key_id")
    # Keep key status stable for the complete cryptographic verification.
    # Registry.rotate()/revoke() serialize on the same SQLite write reservation.
    with key_registry.key_use_transaction(
        agent_id=expected_sender, key_id=key_id,
    ) as public_key:
        envelope = verify_agent_message(
            signed_message, trusted_keys={key_id: public_key},
            expected_recipient=expected_recipient,
        )
        if envelope.sender_agent != expected_sender:
            raise PermissionError("message sender does not match registered key owner")
        return envelope
