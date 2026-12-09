"""Provider-neutral trusted identity boundary for BRAHMA bootstrap.

This module defines the integration contract; it does not validate OAuth/OIDC
tokens itself. Concrete authenticators must validate provider trust and are
injected only by trusted deployment bootstrap.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Protocol

try:
    from .security_manager import Principal
except ImportError:  # Direct execution from this directory.
    from security_manager import Principal




@dataclass(frozen=True, slots=True)
class AuthenticatedRuntimeSession:
    """Trusted Principal and its matching signed lease for Runtime bootstrap."""

    principal: Principal
    lease: object
    signature: bytes


class RuntimeLeaseIssuer(Protocol):
    """Trusted control-plane lease issuer."""

    def issue(self, *, session_id: str, principal_id: str,
              lifetime_seconds: int = 900) -> tuple[object, bytes]: ...


class AuthenticationError(RuntimeError):
    """Raised when identity verification or trusted mapping fails."""


@dataclass(frozen=True, slots=True)
class VerifiedIdentity:
    """Claims emitted only by a configured, trusted authenticator."""

    issuer: str
    subject: str
    audience: str
    expires_at: int
    authenticated_at: int

    def __post_init__(self) -> None:
        for name in ("issuer", "subject", "audience"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip() or value != value.strip():
                raise ValueError(f"{name} must be a normalized non-empty string")
        for name in ("expires_at", "authenticated_at"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{name} must be an integer Unix timestamp")
        if self.expires_at <= self.authenticated_at:
            raise ValueError("Identity expiry must follow authentication time")


class IdentityAuthenticator(Protocol):
    """Trusted adapter; must validate proof, issuer, audience, expiry and replay controls."""

    def authenticate(self, assertion: object) -> VerifiedIdentity:
        """Return verified claims or raise AuthenticationError."""


PrincipalIdMapper = Callable[[VerifiedIdentity], str]
PermissionResolver = Callable[[str], frozenset[str]]
AuthenticationAuditSink = Callable[[str, str, bool, str], None]


class TrustedPrincipalBoundary:
    """Map verified identity to a policy-derived Principal, failing closed."""

    def __init__(
        self,
        *,
        authenticator: IdentityAuthenticator,
        map_principal_id: PrincipalIdMapper,
        resolve_permissions: PermissionResolver,
        audit_sink: AuthenticationAuditSink,
        clock: Callable[[], int],
    ) -> None:
        for name, value in (
            ("authenticator", authenticator),
            ("map_principal_id", map_principal_id),
            ("resolve_permissions", resolve_permissions),
            ("audit_sink", audit_sink),
            ("clock", clock),
        ):
            if not callable(value) and name != "authenticator":
                raise TypeError(f"{name} must be callable")
        if not callable(getattr(authenticator, "authenticate", None)):
            raise TypeError("authenticator must implement authenticate(assertion)")
        self._authenticator = authenticator
        self._map_principal_id = map_principal_id
        self._resolve_permissions = resolve_permissions
        self._audit_sink = audit_sink
        self._clock = clock

    def authenticate(self, assertion: object) -> Principal:
        """Authenticate opaque provider input; never trust caller-supplied Principal fields."""
        try:
            identity = self._authenticator.authenticate(assertion)
            if not isinstance(identity, VerifiedIdentity):
                raise AuthenticationError("Authenticator returned an invalid identity type")
            now = self._clock()
            if isinstance(now, bool) or not isinstance(now, int):
                raise AuthenticationError("Trusted clock returned an invalid timestamp")
            if identity.expires_at <= now:
                raise AuthenticationError("Identity assertion has expired")
            principal_id = self._map_principal_id(identity)
            if (not isinstance(principal_id, str) or not principal_id.strip()
                    or principal_id != principal_id.strip()):
                raise AuthenticationError("Trusted Principal mapping returned an invalid ID")
            permissions = self._resolve_permissions(principal_id)
            if not isinstance(permissions, frozenset) or any(
                not isinstance(item, str) or not item.strip() for item in permissions
            ):
                raise AuthenticationError("Trusted permission policy returned invalid permissions")
            principal = Principal(principal_id, permissions, authenticated=True)
            self._audit_sink(principal_id, identity.issuer, True, "authenticated")
            return principal
        except Exception as exc:
            # Do not include assertion, provider response, or exception text in audit.
            try:
                self._audit_sink("unknown", "unknown", False, type(exc).__name__)
            except Exception:
                pass
            if isinstance(exc, AuthenticationError):
                raise
            raise AuthenticationError("Trusted identity verification failed") from exc


    def authenticate_and_issue_lease(
        self,
        assertion: object,
        *,
        session_id: str,
        lease_issuer: RuntimeLeaseIssuer,
        lifetime_seconds: int = 900,
    ) -> AuthenticatedRuntimeSession:
        """Authenticate then issue a lease bound to that exact Principal/session."""
        if (not isinstance(session_id, str) or not session_id.strip()
                or session_id != session_id.strip()):
            raise AuthenticationError("Runtime session ID must be normalized and non-empty")
        if not callable(getattr(lease_issuer, "issue", None)):
            raise TypeError("lease_issuer must implement issue()")
        principal = self.authenticate(assertion)
        try:
            lease, signature = lease_issuer.issue(
                session_id=session_id,
                principal_id=principal.principal_id,
                lifetime_seconds=lifetime_seconds,
            )
            if (getattr(lease, "session_id", None) != session_id
                    or getattr(lease, "principal_id", None) != principal.principal_id
                    or not isinstance(signature, bytes) or not signature):
                raise AuthenticationError("Issued lease does not match authenticated Runtime identity")
            return AuthenticatedRuntimeSession(principal, lease, signature)
        except Exception as exc:
            try:
                self._audit_sink(principal.principal_id, "runtime-lease", False,
                                 type(exc).__name__)
            except Exception:
                pass
            if isinstance(exc, AuthenticationError):
                raise
            raise AuthenticationError("Trusted Runtime lease issuance failed") from exc
