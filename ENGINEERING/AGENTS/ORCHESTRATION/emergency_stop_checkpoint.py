"""Signed external checkpoints for the durable Emergency Stop journal."""
from __future__ import annotations

from dataclasses import replace

from ENGINEERING.CORE.IMPLEMENTATION.runtime_session_registry import RuntimeAuditCheckpoint


def create_emergency_stop_checkpoint(
    *, store, signing_key, signing_key_id: str, signing_key_version: int,
    created_at: int, sequence_number: int = 1,
    previous_checkpoint_hash: str = "0" * 64,
) -> RuntimeAuditCheckpoint:
    """Sign a commitment to the current verified Emergency Stop journal prefix.

    The signing key must be deployment-owned and kept outside the SQLite store.
    Persist the returned checkpoint in an independently protected checkpoint
    store; keeping it only beside the journal does not prevent rollback.
    """
    if not callable(getattr(signing_key, "sign", None)):
        raise TypeError("signing_key must implement sign(payload).")
    events = store.events()  # also verifies the local hash chain
    chain_hash = events[-1]["digest"] if events else "0" * 64
    unsigned = RuntimeAuditCheckpoint(
        chain_id=0, chain_hash=chain_hash, event_count=len(events),
        created_at=created_at, signature=b"",
        sequence_number=sequence_number,
        previous_checkpoint_hash=previous_checkpoint_hash,
        signing_key_id=signing_key_id,
        signing_key_version=signing_key_version,
    )
    return replace(unsigned, signature=signing_key.sign(unsigned.canonical_bytes()))


def verify_emergency_stop_checkpoint(*, checkpoint: RuntimeAuditCheckpoint,
                                     key_registry) -> None:
    """Verify checkpoint authenticity and registered key lifecycle."""
    if not isinstance(checkpoint, RuntimeAuditCheckpoint):
        raise TypeError("checkpoint must be a RuntimeAuditCheckpoint.")
    if not callable(getattr(key_registry, "verify_checkpoint_signature", None)):
        raise TypeError("key_registry must verify checkpoint signatures.")
    key_registry.verify_checkpoint_signature(
        key_id=checkpoint.signing_key_id,
        version=checkpoint.signing_key_version,
        signed_at=checkpoint.created_at,
        payload=checkpoint.canonical_bytes(),
        signature=checkpoint.signature,
    )
