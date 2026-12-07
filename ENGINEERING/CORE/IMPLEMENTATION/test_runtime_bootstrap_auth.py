"""Runtime bootstrap must bind trusted Principal and signed lease identity."""
import tempfile
import unittest
from pathlib import Path

from ENGINEERING.CORE.IMPLEMENTATION.runtime_builder import RuntimeBuilder
from ENGINEERING.CORE.IMPLEMENTATION.runtime_session_registry import RuntimeSessionLease
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import Principal


class RegistryStub:
    def __init__(self, database):
        self.database = str(database)
        self.registered = None

    def assert_active(self, *args, **kwargs):
        return None

    def session_authority_epoch(self, *args, **kwargs):
        return 0

    def current_time(self):
        return 100

    def register(self, lease, signature):
        self.registered = (lease, signature)


class RuntimeBootstrapAuthenticationTests(unittest.TestCase):
    def test_builder_binds_authenticated_principal_matching_signed_lease(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "authority.sqlite3"
            registry = RegistryStub(database)
            principal = Principal("principal:trusted", frozenset({"task.reconcile"}), True)
            lease = RuntimeSessionLease(
                issuer="control-plane", session_id="session-1",
                principal_id=principal.principal_id, issued_at=90, expires_at=200,
                authority_epoch=0, contract_version=2,
            )
            context = RuntimeBuilder().build(
                session_registry=registry, authority_database=database,
                session_lease=lease, session_signature=b"signature",
                authenticated_principal=principal, session_id="session-1",
            )
            self.assertIs(context.authenticated_principal, principal)
            self.assertIs(context.session_registry, registry)
            self.assertIsNotNone(context.task_state_store)
            self.assertEqual(registry.registered, (lease, b"signature"))

    def test_builder_rejects_principal_lease_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "authority.sqlite3"
            registry = RegistryStub(database)
            principal = Principal("principal:one", frozenset(), True)
            lease = RuntimeSessionLease(
                issuer="control-plane", session_id="session-1",
                principal_id="principal:two", issued_at=90, expires_at=200,
                authority_epoch=0, contract_version=2,
            )
            with self.assertRaisesRegex(PermissionError, "must match"):
                RuntimeBuilder().build(
                    session_registry=registry, authority_database=database,
                    session_lease=lease, session_signature=b"signature",
                    authenticated_principal=principal, session_id="session-1",
                )


if __name__ == "__main__":
    unittest.main()
