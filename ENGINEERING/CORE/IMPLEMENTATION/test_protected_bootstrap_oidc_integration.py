"""Integration test: OIDC Principal boundary into protected bootstrap contract."""
import base64
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from ENGINEERING.CORE.IMPLEMENTATION.deployment_bootstrap import ProtectedRuntimeBootstrapProvider
from ENGINEERING.CORE.IMPLEMENTATION.boot_manager import BootManager
from ENGINEERING.CORE.IMPLEMENTATION.runtime_context import RuntimeContext
from ENGINEERING.CORE.IMPLEMENTATION.oidc_runtime_auth import create_oidc_authentication_stack

from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import Ed25519SnapshotVerifier
from ENGINEERING.CORE.IMPLEMENTATION.agent_capability import AgentCapabilityAuthority
from ENGINEERING.CORE.IMPLEMENTATION.runtime_session_registry import (
    RuntimeSessionRegistry, RuntimeSessionLeaseIssuer, RuntimeAuditCheckpoint,
)
from ENGINEERING.CORE.IMPLEMENTATION.runtime_checkpoint_freshness import (
    CheckpointTimestampAttestation, RuntimeCheckpointFreshnessVerifier,
    TimestampNonceReplayStore,
)
from ENGINEERING.CORE.IMPLEMENTATION.runtime_tsa_security import (
    TimestampAuthorityKey, TimestampAuthorityKeyRegistry,
)
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import SecurityManager
from cryptography.hazmat.primitives import serialization


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def segment(value):
    return b64(json.dumps(value, separators=(",", ":")).encode())


class LeaseIssuer:
    def issue(self, *, session_id, principal_id, lifetime_seconds=900):
        return SimpleNamespace(session_id=session_id, principal_id=principal_id), b"test-signature"


class ProtectedBootstrapOIDCIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000
        self.private = ed25519.Ed25519PrivateKey.generate()
        public_raw = self.private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.jwks = {"keys": [{
            "kty": "OKP", "crv": "Ed25519", "kid": "bootstrap-key",
            "alg": "EdDSA", "use": "sig", "key_ops": ["verify"], "x": b64(public_raw),
        }]}
        self.metadata = {
            "issuer": "https://issuer.example",
            "jwks_uri": "https://keys.example/jwks",
            "id_token_signing_alg_values_supported": ["EdDSA"],
        }
        self.temp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.temp.name, "replay.sqlite3")
        self.audit = []
        def fetch(uri):
            if uri.endswith("/.well-known/openid-configuration"):
                return self.metadata
            if uri == "https://keys.example/jwks":
                return self.jwks
            raise AssertionError("Unexpected outbound URL: " + uri)
        self.stack = create_oidc_authentication_stack(
            issuer="https://issuer.example",
            audience="brahma-runtime",
            discovery_uri="https://issuer.example/.well-known/openid-configuration",
            allowed_hosts={"issuer.example", "keys.example"},
            replay_database=self.db,
            fetch_json=fetch,
            clock=lambda: self.now,
            nonce_validator=lambda value: value == "expected-nonce",
            map_principal_id=lambda identity: "principal:" + identity.subject,
            resolve_permissions=lambda principal_id: frozenset({"runtime.execute"}),
            audit_sink=lambda *entry: self.audit.append(entry),
            leeway_seconds=0,
        )
        claims = {
            "iss": "https://issuer.example", "sub": "subject-7",
            "aud": "brahma-runtime", "iat": 990, "nbf": 990, "exp": 1100,
            "jti": "assertion-unique", "nonce": "expected-nonce",
        }
        signing = segment({"alg": "EdDSA", "kid": "bootstrap-key", "typ": "JWT"}) + "." + segment(claims)
        self.assertion = signing + "." + b64(self.private.sign(signing.encode("ascii")))

    def tearDown(self):
        self.temp.cleanup()

    def provider(self, assertion=None):
        class Registry:
            def register(self, *args, **kwargs):
                pass
        class SecurityManager:
            def initialize(self):
                pass
            def health(self):
                return "healthy"
            def authorize(self, request):
                return True
        return ProtectedRuntimeBootstrapProvider(
            assertion_supplier=lambda: self.assertion if assertion is None else assertion,
            principal_boundary=self.stack.principal_boundary,
            lease_issuer=LeaseIssuer(),
            session_registry=Registry(),
            capability_authority=AgentCapabilityAuthority(secret=b'p' * 32),
            execution_resource="brahma:runtime:primary",
            security_manager=SecurityManager(),
            session_id_factory=lambda: "session-oidc-test",
        )

    def test_valid_oidc_assertion_builds_matching_protected_bootstrap_contract(self):
        result = self.provider()()
        principal = result["authenticated_principal"]
        lease = result["session_lease"]
        self.assertEqual(principal.principal_id, "principal:subject-7")
        self.assertEqual(principal.permissions, frozenset({"runtime.execute"}))
        self.assertEqual(lease.principal_id, principal.principal_id)
        self.assertEqual(lease.session_id, "session-oidc-test")
        self.assertEqual(result["session_signature"], b"test-signature")

    def test_replayed_assertion_never_returns_second_bootstrap_contract(self):
        provider = self.provider()
        provider()
        with self.assertRaises(Exception):
            provider()

    def test_invalid_assertion_fails_before_bootstrap_contract_is_returned(self):
        provider = self.provider("not-a-jwt")
        with self.assertRaises(Exception):
            provider()

    def test_production_freshness_dependencies_are_forwarded_to_boot_manager_contract(self):
        components = {
            "audit_checkpoint_store": object(),
            "audit_checkpoint_verifier": type("Verifier", (), {"verify": lambda self, payload, signature: None})(),
            "audit_key_registry": object(),
            "checkpoint_freshness_verifier": object(),
            "timestamp_attestation_provider": lambda checkpoint: None,
            "tsa_key_registry": object(),
            "timestamp_nonce_replay_store": object(),
        }
        provider = ProtectedRuntimeBootstrapProvider(
            assertion_supplier=lambda: self.assertion,
            principal_boundary=self.stack.principal_boundary,
            lease_issuer=LeaseIssuer(),
            session_registry=self.provider()._session_registry,
            capability_authority=AgentCapabilityAuthority(secret=b"t" * 32),
            execution_resource="brahma:runtime:primary",
            security_manager=type("Security", (), {
                "initialize": lambda self: None,
                "health": lambda self: "healthy",
                "authorize": lambda self, request: True,
            })(),
            session_id_factory=lambda: "session-freshness",
            require_checkpoint_freshness=True,
            **components,
        )
        result = provider()
        self.assertIs(result["require_checkpoint_freshness"], True)
        for name, component in components.items():
            self.assertIs(result[name], component)

    def test_oidc_provider_contract_constructs_boot_manager_with_freshness_policy(self):
        components = {
            "audit_checkpoint_store": object(),
            "audit_checkpoint_verifier": type("Verifier", (), {"verify": lambda self, payload, signature: None})(),
            "audit_key_registry": object(),
            "checkpoint_freshness_verifier": object(),
            "timestamp_attestation_provider": lambda checkpoint: None,
            "tsa_key_registry": object(),
            "timestamp_nonce_replay_store": object(),
        }
        contract = ProtectedRuntimeBootstrapProvider(
            assertion_supplier=lambda: self.assertion,
            principal_boundary=self.stack.principal_boundary,
            lease_issuer=LeaseIssuer(),
            session_registry=self.provider()._session_registry,
            capability_authority=AgentCapabilityAuthority(secret=b"t" * 32),
            execution_resource="brahma:runtime:primary",
            security_manager=type("Security", (), {
                "initialize": lambda self: None,
                "health": lambda self: "healthy",
                "authorize": lambda self, request: True,
            })(),
            session_id_factory=lambda: "session-provider-to-manager",
            require_checkpoint_freshness=True,
            **components,
        )()
        manager = BootManager(**contract)
        self.assertIs(manager._session_registry, contract["session_registry"])
        self.assertIs(manager._audit_checkpoint_store, components["audit_checkpoint_store"])
        self.assertIs(manager._audit_checkpoint_verifier, components["audit_checkpoint_verifier"])
        self.assertIs(manager._checkpoint_freshness_verifier, components["checkpoint_freshness_verifier"])
        self.assertIs(manager._timestamp_attestation_provider, components["timestamp_attestation_provider"])
        self.assertIs(manager._tsa_key_registry, components["tsa_key_registry"])
        self.assertIs(manager._timestamp_nonce_replay_store, components["timestamp_nonce_replay_store"])
        self.assertTrue(manager._require_checkpoint_freshness)

    def test_production_freshness_mode_rejects_missing_dependencies_at_construction(self):
        with self.assertRaisesRegex(ValueError, "timestamp_nonce_replay_store"):
            ProtectedRuntimeBootstrapProvider(
                assertion_supplier=lambda: self.assertion,
                principal_boundary=self.stack.principal_boundary,
                lease_issuer=LeaseIssuer(),
                session_registry=type("Registry", (), {"register": lambda *args: None})(),
                capability_authority=AgentCapabilityAuthority(secret=b"t" * 32),
                execution_resource="brahma:runtime:primary",
                security_manager=type("Security", (), {
                    "initialize": lambda self: None,
                    "health": lambda self: "healthy",
                    "authorize": lambda self, request: True,
                })(),
                require_checkpoint_freshness=True,
                audit_checkpoint_store=object(),
                audit_checkpoint_verifier=type("Verifier", (), {"verify": lambda self, payload, signature: None})(),
                audit_key_registry=object(),
                checkpoint_freshness_verifier=object(),
                timestamp_attestation_provider=lambda checkpoint: None,
                tsa_key_registry=object(),
            )



    def test_provider_to_boot_manager_to_runtime_builder_forwards_freshness_policy(self):
        components = {
            "audit_checkpoint_store": object(),
            "audit_checkpoint_verifier": type("Verifier", (), {"verify": lambda self, payload, signature: None})(),
            "audit_key_registry": object(),
            "checkpoint_freshness_verifier": object(),
            "timestamp_attestation_provider": lambda checkpoint: None,
            "tsa_key_registry": object(),
            "timestamp_nonce_replay_store": object(),
        }
        contract = ProtectedRuntimeBootstrapProvider(
            assertion_supplier=lambda: self.assertion,
            principal_boundary=self.stack.principal_boundary,
            lease_issuer=LeaseIssuer(),
            session_registry=type("Registry", (), {
                "register": lambda self, *args, **kwargs: None,
                "revoke": lambda self, **kwargs: None,
            })(),
            capability_authority=AgentCapabilityAuthority(secret=b"t" * 32),
            execution_resource="brahma:runtime:primary",
            security_manager=type("Security", (), {
                "initialize": lambda self: None,
                "health": lambda self: "healthy",
                "authorize": lambda self, request: True,
            })(),
            session_id_factory=lambda: "session-full-chain",
            require_checkpoint_freshness=True,
            **components,
        )()
        manager = BootManager(**contract)
        captured = {}

        runtime_context = RuntimeContext()
        runtime_context.metadata.session_id = "session-full-chain"
        runtime_context.session_registry = contract["session_registry"]

        class Builder:
            def build(self, **kwargs):
                captured.update(kwargs)
                return runtime_context

        class Startup:
            def __init__(self, context):
                self.context = context
            def execute(self):
                pass

        with (
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.RuntimeBuilder", Builder),
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.StartupSequence", Startup),
            patch.object(RuntimeContext, "bind_agent_capabilities"),
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.Orchestrator.from_runtime_context"),
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.ShutdownSequence"),
        ):
            manager.boot()

        self.assertIs(captured["session_registry"], contract["session_registry"])
        self.assertIs(captured["audit_checkpoint_store"], components["audit_checkpoint_store"])
        self.assertIs(captured["audit_checkpoint_verifier"], components["audit_checkpoint_verifier"])
        self.assertIs(captured["audit_key_registry"], components["audit_key_registry"])
        self.assertIs(captured["checkpoint_freshness_verifier"], components["checkpoint_freshness_verifier"])
        self.assertIs(captured["timestamp_attestation_provider"], components["timestamp_attestation_provider"])
        self.assertIs(captured["tsa_key_registry"], components["tsa_key_registry"])
        self.assertIs(captured["timestamp_nonce_replay_store"], components["timestamp_nonce_replay_store"])
        self.assertIs(captured["require_checkpoint_freshness"], True)


    def test_real_protected_bootstrap_to_runtime_builder_registers_only_after_tsa_freshness(self):
        with tempfile.TemporaryDirectory() as directory:
            now = 1_800_000_000
            control_private = ed25519.Ed25519PrivateKey.generate()
            control_public = control_private.public_key().public_bytes(
                Encoding.Raw, PublicFormat.Raw,
            )
            registry = RuntimeSessionRegistry(
                issuer="brahma-test-control-plane",
                database=os.path.join(directory, "authority.sqlite3"),
                signature_verifier=Ed25519SnapshotVerifier(control_public),
                clock=lambda: now,
                maximum_lifetime_seconds=900,
            )
            lease_issuer = RuntimeSessionLeaseIssuer(
                issuer="brahma-test-control-plane",
                registry=registry,
                signer=type("Signer", (), {
                    "sign": lambda self, payload: control_private.sign(payload),
                })(),
                clock=lambda: now,
                maximum_lifetime_seconds=900,
            )

            tsa_root = ed25519.Ed25519PrivateKey.generate()
            tsa_private = ed25519.Ed25519PrivateKey.generate()
            raw_public = lambda key: key.public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw,
            )
            tsa_registry = TimestampAuthorityKeyRegistry(
                database=os.path.join(directory, "tsa.sqlite3"),
                root_public_key=raw_public(tsa_root),
                clock=lambda: now,
            )
            tsa_record = TimestampAuthorityKey(
                "trusted-tsa", 1, raw_public(tsa_private), now - 60,
                now + 3600, "REGISTER", now,
            )
            tsa_registry.register(
                record=tsa_record,
                root_signature=tsa_root.sign(tsa_record.to_audit_record().canonical_bytes()),
            )
            tsa_nonce_store = TimestampNonceReplayStore(
                os.path.join(directory, "tsa-nonces.sqlite3"),
            )
            freshness_verifier = RuntimeCheckpointFreshnessVerifier(
                authority_id="trusted-tsa", authority_public_key=None,
                maximum_age_seconds=300, maximum_future_skew_seconds=15,
                nonce_replay_store=tsa_nonce_store,
                authority_key_registry=tsa_registry,
            )

            checkpoint = RuntimeAuditCheckpoint(
                chain_id=0, chain_hash="0" * 64, event_count=0,
                created_at=now, signature=b"checkpoint-signature", signing_key_id="audit-test",
                signing_key_version=1,
            )
            class CheckpointStore:
                def load_latest(self):
                    return checkpoint
            class AuditKeyRegistry:
                def verify_integrity(self):
                    pass
                def verify_checkpoint_signature(self, **kwargs):
                    if kwargs["payload"] != checkpoint.canonical_bytes():
                        raise AssertionError("Unexpected audit checkpoint payload")
            class AuditVerifier:
                def verify(self, payload, signature):
                    raise AssertionError("Key registry should verify checkpoint signature")

            nonce_counter = {"value": 0}
            def timestamp_provider(received):
                nonce_counter["value"] += 1
                digest = freshness_verifier.checkpoint_digest(
                    received.canonical_bytes(), received.signature,
                )
                attestation = CheckpointTimestampAttestation(
                    authority_id="trusted-tsa", checkpoint_hash=digest,
                    timestamp=now, nonce="bootstrap-nonce-" + str(nonce_counter["value"]),
                    key_version=1,
                )
                return attestation, tsa_private.sign(attestation.canonical_bytes())

            components = {
                "audit_checkpoint_store": CheckpointStore(),
                "audit_checkpoint_verifier": AuditVerifier(),
                "audit_key_registry": AuditKeyRegistry(),
                "checkpoint_freshness_verifier": freshness_verifier,
                "timestamp_attestation_provider": timestamp_provider,
                "tsa_key_registry": tsa_registry,
                "timestamp_nonce_replay_store": tsa_nonce_store,
            }
            provider = ProtectedRuntimeBootstrapProvider(
                assertion_supplier=lambda: self.assertion,
                principal_boundary=self.stack.principal_boundary,
                lease_issuer=lease_issuer,
                session_registry=registry,
                capability_authority=AgentCapabilityAuthority(secret=b"l" * 32),
                execution_resource="brahma:runtime:primary",
                security_manager=SecurityManager(),
                session_id_factory=lambda: "session-real-lifecycle",
                require_checkpoint_freshness=True,
                **components,
            )
            manager = BootManager(**provider())
            manager.boot()
            self.assertIs(manager.context.session_registry, registry)
            self.assertEqual(
                manager.context.authenticated_principal.principal_id,
                "principal:subject-7",
            )
            self.assertTrue(manager.context.runtime_kernel.is_running)
            self.assertIsNotNone(manager.context.orchestrator)
            self.assertTrue(registry.is_active(
                session_id="session-real-lifecycle",
                principal_id="principal:subject-7",
            ))
            self.assertEqual(nonce_counter["value"], 2)
            self.assertEqual(
                [event["event_type"] for event in registry.list_events(
                    session_id="session-real-lifecycle",
                )],
                ["SESSION_REGISTERED"],
            )

            manager.shutdown()
            self.assertFalse(manager.context.runtime_kernel.is_running)
            self.assertFalse(registry.is_active(
                session_id="session-real-lifecycle",
                principal_id="principal:subject-7",
            ))
            self.assertEqual(
                [event["event_type"] for event in registry.list_events(
                    session_id="session-real-lifecycle",
                )],
                ["SESSION_REGISTERED", "SESSION_REVOKED"],
            )

    def test_real_bootstrap_does_not_register_session_when_tsa_provider_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            now = 1_800_000_000
            control_private = ed25519.Ed25519PrivateKey.generate()
            control_public = control_private.public_key().public_bytes(
                Encoding.Raw, PublicFormat.Raw,
            )
            registry = RuntimeSessionRegistry(
                issuer="brahma-test-control-plane",
                database=os.path.join(directory, "authority.sqlite3"),
                signature_verifier=Ed25519SnapshotVerifier(control_public),
                clock=lambda: now,
                maximum_lifetime_seconds=900,
            )
            lease_issuer = RuntimeSessionLeaseIssuer(
                issuer="brahma-test-control-plane", registry=registry,
                signer=type("Signer", (), {
                    "sign": lambda self, payload: control_private.sign(payload),
                })(), clock=lambda: now, maximum_lifetime_seconds=900,
            )
            tsa_root = ed25519.Ed25519PrivateKey.generate()
            tsa_private = ed25519.Ed25519PrivateKey.generate()
            raw_public = lambda key: key.public_key().public_bytes(
                Encoding.Raw, PublicFormat.Raw,
            )
            tsa_registry = TimestampAuthorityKeyRegistry(
                database=os.path.join(directory, "tsa.sqlite3"),
                root_public_key=raw_public(tsa_root), clock=lambda: now,
            )
            tsa_record = TimestampAuthorityKey(
                "trusted-tsa", 1, raw_public(tsa_private), now - 60,
                now + 3600, "REGISTER", now,
            )
            tsa_registry.register(
                record=tsa_record,
                root_signature=tsa_root.sign(tsa_record.to_audit_record().canonical_bytes()),
            )
            nonce_store = TimestampNonceReplayStore(os.path.join(directory, "nonces.sqlite3"))
            freshness = RuntimeCheckpointFreshnessVerifier(
                authority_id="trusted-tsa", authority_public_key=None,
                maximum_age_seconds=300, nonce_replay_store=nonce_store,
                authority_key_registry=tsa_registry,
            )
            checkpoint = RuntimeAuditCheckpoint(
                chain_id=0, chain_hash="0" * 64, event_count=0,
                created_at=now, signature=b"checkpoint-signature", signing_key_id="audit-test",
                signing_key_version=1,
            )
            class CheckpointStore:
                def load_latest(self):
                    return checkpoint
            class AuditKeyRegistry:
                def verify_integrity(self):
                    pass
                def verify_checkpoint_signature(self, **kwargs):
                    pass
            class AuditVerifier:
                def verify(self, payload, signature):
                    raise AssertionError("Unexpected fallback verifier")
            components = {
                "audit_checkpoint_store": CheckpointStore(),
                "audit_checkpoint_verifier": AuditVerifier(),
                "audit_key_registry": AuditKeyRegistry(),
                "checkpoint_freshness_verifier": freshness,
                "timestamp_attestation_provider": lambda _checkpoint: (_ for _ in ()).throw(
                    ConnectionError("TSA unavailable")
                ),
                "tsa_key_registry": tsa_registry,
                "timestamp_nonce_replay_store": nonce_store,
            }
            provider = ProtectedRuntimeBootstrapProvider(
                assertion_supplier=lambda: self.assertion,
                principal_boundary=self.stack.principal_boundary,
                lease_issuer=lease_issuer, session_registry=registry,
                capability_authority=AgentCapabilityAuthority(secret=b"l" * 32),
                execution_resource="brahma:runtime:primary",
                security_manager=SecurityManager(),
                session_id_factory=lambda: "session-tsa-failure",
                require_checkpoint_freshness=True, **components,
            )
            manager = BootManager(**provider())
            with self.assertRaisesRegex(ConnectionError, "TSA unavailable"):
                manager.boot()
            self.assertFalse(registry.is_active(
                session_id="session-tsa-failure",
                principal_id="principal:subject-7",
            ))


if __name__ == "__main__":
    unittest.main()
