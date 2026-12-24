"""Authenticated bridge between durable delivery and replay receipt stores.

This component accepts inbound transport records only. It does not execute Agent
tasks or grant SAEL authority; the receiving coordinator must authorize execution
separately after this boundary succeeds.
"""
from __future__ import annotations

from typing import Any, Callable

from .agent_delivery_store import SQLiteAgentDeliveryStore
from .agent_key_registry import SQLiteAgentKeyRegistry
from .agent_message_auth import verify_registered_agent_message
from .agent_message_envelope import AgentMessageEnvelope
from .agent_message_receipt_ledger import (
    MessageIdentityConflict,
    MessageReplayError,
    SQLiteMessageReceiptLedger,
    _canonical_digest,
)


class AgentMessageTransport:
    """Queue signed messages and authenticate/record them on recipient claim."""

    def __init__(
        self, *, delivery_store: SQLiteAgentDeliveryStore,
        key_registry: SQLiteAgentKeyRegistry,
        receipt_ledger: SQLiteMessageReceiptLedger,
    ) -> None:
        if not isinstance(delivery_store, SQLiteAgentDeliveryStore):
            raise TypeError("delivery_store must be a SQLiteAgentDeliveryStore")
        if not isinstance(key_registry, SQLiteAgentKeyRegistry):
            raise TypeError("key_registry must be a SQLiteAgentKeyRegistry")
        if not isinstance(receipt_ledger, SQLiteMessageReceiptLedger):
            raise TypeError("receipt_ledger must be a SQLiteMessageReceiptLedger")
        self.delivery_store = delivery_store
        self.key_registry = key_registry
        self.receipt_ledger = receipt_ledger

    def enqueue_signed(
        self, *, signed_message: dict[str, Any], recipient_agent: str,
        max_attempts: int = 5,
    ) -> bool:
        if type(signed_message) is not dict:
            raise TypeError("signed_message must be an object")
        if set(signed_message) != {"key_id", "envelope", "signature"}:
            raise ValueError("signed message fields do not match transport schema")
        body = signed_message.get("envelope")
        if type(body) is not dict:
            raise ValueError("signed envelope must be an object")
        if body.get("recipient_agent") != recipient_agent:
            raise PermissionError("signed recipient does not match delivery recipient")
        envelope = AgentMessageEnvelope.from_dict(body)
        # Preserve the exact signed record; signature verification is performed
        # by the recipient when it claims the message.
        return self.delivery_store.enqueue(
            message_id=envelope.message_id,
            recipient_agent=recipient_agent,
            body=signed_message,
            max_attempts=max_attempts,
        )

    def receive_next(
        self, *, recipient_agent: str, lease_seconds: int = 30,
        on_authenticated: Callable[[AgentMessageEnvelope], Any] | None = None,
    ) -> AgentMessageEnvelope | None:
        """Claim, authenticate, deduplicate, then acknowledge one delivery.

        If a crash occurs after receipt commit but before queue acknowledgement,
        a retry verifies again and confirms that the durable receipt represents
        the same canonical envelope before acknowledging it.
        """
        claim = self.delivery_store.claim(
            recipient_agent=recipient_agent, lease_seconds=lease_seconds,
        )
        if claim is None:
            return None
        message_id = claim["message_id"]
        token = claim["lease_token"]
        try:
            signed = claim["body"]
            if type(signed) is not dict or type(signed.get("envelope")) is not dict:
                raise ValueError("queued signed message is malformed")
            sender = signed["envelope"].get("sender_agent")
            envelope = verify_registered_agent_message(
                signed, key_registry=self.key_registry,
                expected_sender=sender, expected_recipient=recipient_agent,
            )
            if envelope.message_id != message_id:
                raise PermissionError("delivery message ID does not match signed envelope")
            try:
                self.receipt_ledger.accept(envelope)
            except MessageReplayError:
                receipt = self.receipt_ledger.get_receipt(envelope.message_id)
                if receipt is None:
                    raise
                if receipt["payload_digest"] != _canonical_digest(envelope):
                    raise MessageIdentityConflict(
                        "replayed message ID has different authenticated content"
                    ) from None
                # A matching receipt means a prior attempt committed before a
                # crash; completing the queue acknowledgement is safe.
        except Exception as error:
            try:
                self.delivery_store.reject(
                    message_id=message_id, lease_token=token,
                    reason=f"authentication/acceptance failed: {type(error).__name__}",
                )
            except Exception:
                # A stale lease is not ours to transition. The queue's lease
                # recovery path will make the message claimable after expiry.
                pass
            raise

        # Invoke the trusted consumer only after cryptographic authentication
        # and durable replay acceptance, but before delivery acknowledgement.
        # If execution fails or the process crashes, the lease expires and the
        # same authenticated receipt can be safely retried by the consumer.
        if on_authenticated is not None:
            if not callable(on_authenticated):
                raise TypeError("on_authenticated must be callable")
            on_authenticated(envelope)

        # Keep acknowledgement outside the rejection handler. If the durable
        # receipt committed but queue acknowledgement failed, leave the lease
        # to expire; the next claimant will verify the same receipt and finish
        # acknowledgement without treating a transient storage fault as a
        # permanently invalid message.
        self.delivery_store.acknowledge(
            message_id=message_id, lease_token=token,
        )
        return envelope
