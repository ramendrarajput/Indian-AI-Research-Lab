"""RuntimeBuilder integration contract tests for mandatory TSA freshness gates."""
import unittest
from unittest.mock import Mock, patch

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

    def test_verifier_rejection_propagates_without_activation_fallback(self):
        registry = Mock()
        registry.current_time.return_value = 1_800_000_000
        checkpoint = Mock()
        checkpoint.canonical_bytes.return_value = b"checkpoint"
        checkpoint.signature = b"checkpoint-signature"
        attestation = CheckpointTimestampAttestation(
            authority_id="trusted-tsa",
            checkpoint_hash="a" * 64,
            timestamp=1_800_000_000,
            nonce="rejected-attestation",
        )
        verifier = Mock()
        verifier.verify.side_effect = ValueError("timestamp key revoked")
        with self.assertRaisesRegex(ValueError, "timestamp key revoked"):
            RuntimeBuilder._verify_checkpoint_freshness(
                registry, checkpoint, verifier, lambda _: (attestation, b"signature"),
            )
        verifier.verify.assert_called_once()

    def test_empty_attestation_signature_is_rejected_before_verification(self):
        registry = Mock()
        checkpoint = Mock()
        attestation = CheckpointTimestampAttestation(
            authority_id="trusted-tsa",
            checkpoint_hash="a" * 64,
            timestamp=1_800_000_000,
            nonce="empty-signature",
        )
        verifier = Mock()
        with self.assertRaisesRegex(TypeError, "must return"):
            RuntimeBuilder._verify_checkpoint_freshness(
                registry, checkpoint, verifier, lambda _: (attestation, b""),
            )
        verifier.verify.assert_not_called()

    def test_registry_clock_failure_propagates(self):
        registry = Mock()
        registry.current_time.side_effect = RuntimeError("trusted clock unavailable")
        checkpoint = Mock()
        checkpoint.canonical_bytes.return_value = b"checkpoint"
        checkpoint.signature = b"checkpoint-signature"
        attestation = CheckpointTimestampAttestation(
            authority_id="trusted-tsa",
            checkpoint_hash="a" * 64,
            timestamp=1_800_000_000,
            nonce="clock-failure",
        )
        verifier = Mock()
        with self.assertRaisesRegex(RuntimeError, "trusted clock unavailable"):
            RuntimeBuilder._verify_checkpoint_freshness(
                registry, checkpoint, verifier, lambda _: (attestation, b"signature"),
            )
        verifier.verify.assert_not_called()

    def test_freshness_configuration_without_registry_is_rejected(self):
        verifier = Mock()
        provider = Mock()
        with self.assertRaisesRegex(ValueError, "requires a trusted session_registry"):
            RuntimeBuilder().build(
                checkpoint_freshness_verifier=verifier,
                timestamp_attestation_provider=provider,
            )

    def test_production_mode_rejects_missing_freshness_dependencies_before_build(self):
        with self.assertRaisesRegex(ValueError, "Production checkpoint freshness enforcement requires"):
            RuntimeBuilder().build(require_checkpoint_freshness=True)

    def test_legacy_compatibility_mode_remains_explicitly_opt_in_to_freshness(self):
        # Compatibility mode is retained for existing integrations; production
        # deployments must opt in to the mandatory dependency contract.
        context = RuntimeBuilder().build()
        self.assertIsNotNone(context)

    def test_initial_freshness_failure_prevents_session_registration(self):
        builder = RuntimeBuilder()
        registry = Mock()
        context_registry = {}

        def fail_during_bind(context, **kwargs):
            context.session_registry = registry
            context_registry["context"] = context
            raise ValueError("initial freshness rejected")

        with patch.object(builder, "_bind_authority_storage", side_effect=fail_during_bind):
            with self.assertRaisesRegex(ValueError, "initial freshness rejected"):
                builder.build(session_registry=registry)
        registry.register.assert_not_called()

    def test_pre_activation_freshness_failure_prevents_session_registration(self):
        builder = RuntimeBuilder()
        registry = Mock()
        registry.verify_external_audit_checkpoint.return_value = Mock()
        registry.verify_integrity.return_value = None

        def bind_context(context, **kwargs):
            context.session_registry = registry

        patches = [
            patch.object(builder, "_bind_authority_storage", side_effect=bind_context),
            patch.object(builder, "_build_configuration"),
            patch.object(builder, "_build_registries"),
            patch.object(builder, "_build_event_bus"),
            patch.object(builder, "_build_memory"),
            patch.object(builder, "_build_storage"),
            patch.object(builder, "_build_security"),
            patch.object(builder, "_build_observability"),
            patch.object(builder, "_build_lifecycle"),
            patch.object(builder, "_build_runtime_kernel"),
            patch.object(builder, "_verify_checkpoint_freshness", side_effect=ValueError("pre-activation freshness rejected")),
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10]:
            with self.assertRaisesRegex(ValueError, "pre-activation freshness rejected"):
                builder.build(
                    session_registry=registry,
                    audit_checkpoint_store=Mock(),
                    checkpoint_freshness_verifier=Mock(),
                    timestamp_attestation_provider=Mock(),
                )
        registry.register.assert_not_called()


if __name__ == "__main__":
    unittest.main()
