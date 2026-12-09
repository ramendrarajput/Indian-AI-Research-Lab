"""RuntimeBuilder integration contract tests for mandatory TSA freshness gates."""
import unittest
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.CORE.IMPLEMENTATION.runtime_builder import RuntimeBuilder
from ENGINEERING.CORE.IMPLEMENTATION.runtime_checkpoint_freshness import (
    CheckpointTimestampAttestation, RuntimeCheckpointFreshnessVerifier,
    TimestampNonceReplayStore,
)
from ENGINEERING.CORE.IMPLEMENTATION.runtime_tsa_security import (
    TimestampAuthorityKey, TimestampAuthorityKeyRegistry,
)


class RuntimeBuilderCheckpointFreshnessTests(unittest.TestCase):
    def test_runtime_builder_freshness_gate_with_real_root_signed_tsa_registry(self):
        now = 1_800_000_000
        with tempfile.TemporaryDirectory() as directory:
            root = Ed25519PrivateKey.generate()
            tsa = Ed25519PrivateKey.generate()
            raw_public = lambda key: key.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )
            registry = TimestampAuthorityKeyRegistry(
                database=Path(directory) / "tsa-registry.sqlite3",
                root_public_key=raw_public(root),
                clock=lambda: now,
            )
            key_record = TimestampAuthorityKey(
                "trusted-tsa", 1, raw_public(tsa), now - 60, now + 3600,
                "REGISTER", now,
            )
            registry.register(
                record=key_record,
                root_signature=root.sign(key_record.to_audit_record().canonical_bytes()),
            )
            registry.verify_integrity()

            nonce_store = TimestampNonceReplayStore(Path(directory) / "nonce.sqlite3")
            verifier = RuntimeCheckpointFreshnessVerifier(
                authority_id="trusted-tsa",
                authority_public_key=None,
                maximum_age_seconds=300,
                maximum_future_skew_seconds=15,
                nonce_replay_store=nonce_store,
                authority_key_registry=registry,
            )
            checkpoint = Mock()
            checkpoint.canonical_bytes.return_value = b"actual-canonical-checkpoint"
            checkpoint.signature = b"checkpoint-signature"

            def provider(received_checkpoint):
                payload = received_checkpoint.canonical_bytes()
                digest = verifier.checkpoint_digest(payload, received_checkpoint.signature)
                attestation = CheckpointTimestampAttestation(
                    authority_id="trusted-tsa",
                    checkpoint_hash=digest,
                    timestamp=now,
                    nonce="builder-integration-nonce",
                    key_version=1,
                )
                return attestation, tsa.sign(attestation.canonical_bytes())

            session_registry = Mock()
            session_registry.current_time.return_value = now
            RuntimeBuilder._verify_checkpoint_freshness(
                session_registry, checkpoint, verifier, provider,
            )
            with self.assertRaisesRegex(ValueError, "replay"):
                RuntimeBuilder._verify_checkpoint_freshness(
                    session_registry, checkpoint, verifier, provider,
                )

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


    def test_real_builder_builds_runtime_and_registers_session_only_after_freshness(self):
        builder = RuntimeBuilder()
        registry = Mock()
        registry.verify_integrity.return_value = None
        checkpoint = Mock()
        checkpoint.canonical_bytes.return_value = b"canonical-checkpoint"
        checkpoint.signature = b"checkpoint-signature"
        registry.verify_external_audit_checkpoint.return_value = checkpoint
        freshness_verifier = Mock()
        attestation = CheckpointTimestampAttestation(
            authority_id="trusted-tsa",
            checkpoint_hash="a" * 64,
            timestamp=1_800_000_000,
            nonce="full-builder-success",
        )
        provider = lambda received: (attestation, b"tsa-signature")
        tsa_registry = Mock()
        tsa_registry.verify_integrity.return_value = None
        nonce_store = Mock()
        nonce_store.consume.return_value = True

        def bind(context, **kwargs):
            context.session_registry = registry

        with patch.object(builder, "_bind_authority_storage", side_effect=bind):
            runtime = builder.build(
                session_registry=registry,
                session_lease=object(),
                session_signature=b"lease-signature",
                authenticated_principal=object(),
                audit_checkpoint_store=object(),
                audit_checkpoint_verifier=Mock(),
                checkpoint_freshness_verifier=freshness_verifier,
                timestamp_attestation_provider=provider,
                tsa_key_registry=tsa_registry,
                timestamp_nonce_replay_store=nonce_store,
            )

        self.assertIsNotNone(runtime.runtime_kernel)
        freshness_verifier.verify.assert_called_once()
        registry.register.assert_called_once_with(
            unittest.mock.ANY, unittest.mock.ANY
        )

    def test_real_builder_does_not_register_session_when_pre_activation_freshness_fails(self):
        builder = RuntimeBuilder()
        registry = Mock()
        registry.verify_integrity.return_value = None
        checkpoint = Mock()
        checkpoint.canonical_bytes.return_value = b"canonical-checkpoint"
        checkpoint.signature = b"checkpoint-signature"
        registry.verify_external_audit_checkpoint.return_value = checkpoint
        freshness_verifier = Mock()
        freshness_verifier.verify.side_effect = ValueError("TSA freshness rejected")
        attestation = CheckpointTimestampAttestation(
            authority_id="trusted-tsa",
            checkpoint_hash="a" * 64,
            timestamp=1_800_000_000,
            nonce="full-builder-rejected",
        )
        tsa_registry = Mock()
        tsa_registry.verify_integrity.return_value = None

        def bind(context, **kwargs):
            context.session_registry = registry

        with patch.object(builder, "_bind_authority_storage", side_effect=bind):
            with self.assertRaisesRegex(ValueError, "TSA freshness rejected"):
                builder.build(
                    session_registry=registry,
                    session_lease=object(),
                    session_signature=b"lease-signature",
                    authenticated_principal=object(),
                    audit_checkpoint_store=object(),
                    audit_checkpoint_verifier=Mock(),
                    checkpoint_freshness_verifier=freshness_verifier,
                    timestamp_attestation_provider=lambda _: (attestation, b"tsa-signature"),
                    tsa_key_registry=tsa_registry,
                    timestamp_nonce_replay_store=Mock(),
                )

        freshness_verifier.verify.assert_called_once()
        registry.register.assert_not_called()


if __name__ == "__main__":
    unittest.main()
