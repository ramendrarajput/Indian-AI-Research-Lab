"""RuntimeBuilder integration contract tests for mandatory TSA freshness gates."""
import unittest
from unittest.mock import Mock

from ENGINEERING.CORE.IMPLEMENTATION.runtime_builder import RuntimeBuilder
from ENGINEERING.CORE.IMPLEMENTATION.runtime_checkpoint_freshness import (
    CheckpointTimestampAttestation,
)


class RuntimeBuilderCheckpointFreshnessTests(unittest.TestCase):
    def test_freshness_gate_requires_both_verifier_and_provider(self):
        registry = Mock()
        checkpoint = Mock()
        with self.assertRaises(PermissionError):
            RuntimeBuilder._verify_checkpoint_freshness(
                registry, checkpoint, None, None,
            )

    def test_provider_must_return_typed_attestation_and_signature(self):
        registry = Mock()
        registry.current_time.return_value = 1_800_000_000
        checkpoint = Mock()
        checkpoint.canonical_bytes.return_value = b"checkpoint"
        checkpoint.signature = b"checkpoint-signature"
        verifier = Mock()
        with self.assertRaisesRegex(TypeError, "must return"):
            RuntimeBuilder._verify_checkpoint_freshness(
                registry, checkpoint, verifier, lambda _checkpoint: (object(), b"sig"),
            )
        verifier.verify.assert_not_called()

    def test_valid_attestation_is_bound_to_checkpoint_and_registry_clock(self):
        registry = Mock()
        registry.current_time.return_value = 1_800_000_000
        checkpoint = Mock()
        checkpoint.canonical_bytes.return_value = b"checkpoint-payload"
        checkpoint.signature = b"checkpoint-signature"
        attestation = CheckpointTimestampAttestation(
            authority_id="trusted-tsa",
            checkpoint_hash="a" * 64,
            timestamp=1_800_000_000,
            nonce="unique-startup-nonce",
        )
        signature = b"tsa-signature"
        verifier = Mock()
        RuntimeBuilder._verify_checkpoint_freshness(
            registry, checkpoint, verifier,
            lambda received: (attestation, signature) if received is checkpoint else None,
        )
        verifier.verify.assert_called_once_with(
            checkpoint_payload=b"checkpoint-payload",
            checkpoint_signature=b"checkpoint-signature",
            attestation=attestation,
            attestation_signature=signature,
            now=1_800_000_000,
        )

    def test_provider_exception_fails_closed(self):
        registry = Mock()
        checkpoint = Mock()
        verifier = Mock()
        def unavailable(_checkpoint):
            raise ConnectionError("TSA unavailable")
        with self.assertRaisesRegex(ConnectionError, "TSA unavailable"):
            RuntimeBuilder._verify_checkpoint_freshness(
                registry, checkpoint, verifier, unavailable,
            )
        verifier.verify.assert_not_called()

    def test_freshness_configuration_without_registry_is_rejected(self):
        verifier = Mock()
        provider = Mock()
        with self.assertRaisesRegex(ValueError, "requires an injected trusted session_registry"):
            RuntimeBuilder().build(
                checkpoint_freshness_verifier=verifier,
                timestamp_attestation_provider=provider,
            )


if __name__ == "__main__":
    unittest.main()
