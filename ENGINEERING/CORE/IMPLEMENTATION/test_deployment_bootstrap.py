"""Tests for deployment-owned protected Runtime bootstrap composition."""
import unittest
from types import SimpleNamespace

from ENGINEERING.CORE.IMPLEMENTATION.deployment_bootstrap import ProtectedRuntimeBootstrapProvider


class Boundary:
    def authenticate_and_issue_lease(self, assertion, *, session_id, lease_issuer, lifetime_seconds):
        self.calls = (assertion, session_id, lease_issuer, lifetime_seconds)
        principal = SimpleNamespace(principal_id="principal:verified", authenticated=True)
        lease = SimpleNamespace(session_id=session_id, principal_id=principal.principal_id)
        return SimpleNamespace(principal=principal, lease=lease, signature=b"signed-lease")


class LeaseIssuer:
    def issue(self, **kwargs):
        return object(), b"signature"


class Registry:
    def register(self, *args):
        pass


class CapabilityAuthority:
    def sign(self, payload):
        return b"capability-signature"


class SecurityManager:
    def initialize(self):
        pass

    def health(self):
        return "healthy"

    def authorize(self, request):
        return True


class ProtectedRuntimeBootstrapProviderTests(unittest.TestCase):
    def build(self, **overrides):
        values = dict(
            assertion_supplier=lambda: "opaque-assertion",
            principal_boundary=Boundary(),
            lease_issuer=LeaseIssuer(),
            session_registry=Registry(),
            capability_authority=CapabilityAuthority(),
            execution_resource="brahma:runtime:primary",
            security_manager=SecurityManager(),
            session_id_factory=lambda: "session-fixed",
        )
        values.update(overrides)
        return ProtectedRuntimeBootstrapProvider(**values)

    def test_composes_exact_boot_manager_contract(self):
        provider = self.build()
        result = provider()
        self.assertEqual(
            set(result),
            {
                "session_registry", "session_lease", "session_signature",
                "authenticated_principal", "capability_authority",
                "execution_resource", "security_manager",
            },
        )
        self.assertEqual(result["session_lease"].session_id, "session-fixed")
        self.assertEqual(result["session_signature"], b"signed-lease")

    def test_invalid_generated_session_id_fails_closed(self):
        provider = self.build(session_id_factory=lambda: " session ")
        with self.assertRaises(ValueError):
            provider()

    def test_invalid_authenticated_session_is_rejected(self):
        class InvalidBoundary:
            def authenticate_and_issue_lease(self, *args, **kwargs):
                return SimpleNamespace(
                    principal=SimpleNamespace(principal_id="p", authenticated=False),
                    lease=SimpleNamespace(session_id="session-fixed", principal_id="p"),
                    signature=b"sig",
                )
        provider = self.build(principal_boundary=InvalidBoundary())
        with self.assertRaises(PermissionError):
            provider()

    def test_assertion_supplier_failure_does_not_return_bootstrap_inputs(self):
        def fail():
            raise RuntimeError("provider unavailable")
        provider = self.build(assertion_supplier=fail)
        with self.assertRaisesRegex(RuntimeError, "provider unavailable"):
            provider()


if __name__ == "__main__":
    unittest.main()
