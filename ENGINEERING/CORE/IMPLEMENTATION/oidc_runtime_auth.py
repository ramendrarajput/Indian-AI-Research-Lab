"""Composition helper connecting trusted OIDC keys to BRAHMA Principal mapping.

All policy and deployment inputs remain explicit. This module does not create
signing keys, grant permissions, or start a Runtime.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .authentication_boundary import TrustedPrincipalBoundary
from .jwks_provider import TrustedOIDCDiscovery
from .oidc_jwt_authenticator import PinnedKeyOIDCAuthenticator, SQLiteOIDCReplayGuard


@dataclass(frozen=True, slots=True)
class OIDCAuthenticationStack:
    """Trusted OIDC components ready for deployment bootstrap composition."""

    authenticator: PinnedKeyOIDCAuthenticator
    replay_guard: SQLiteOIDCReplayGuard
    principal_boundary: TrustedPrincipalBoundary
    key_resolver: TrustedOIDCDiscovery


def create_oidc_authentication_stack(
    *,
    issuer: str,
    audience: str,
    discovery_uri: str,
    allowed_hosts,
    replay_database: str,
    fetch_json: Callable,
    clock: Callable[[], int],
    nonce_validator: Callable[[str], bool],
    map_principal_id: Callable,
    resolve_permissions: Callable,
    audit_sink: Callable,
    leeway_seconds: int = 60,
    metadata_ttl_seconds: int = 300,
    jwks_cache_ttl_seconds: int = 300,
    max_jwks_cache_ttl_seconds: int = 3600,
) -> OIDCAuthenticationStack:
    """Compose OIDC Discovery, JWKS, JWT verification and trusted Principal mapping.

    The same deployment-owned clock and transport are used across layers.
    Permissions are resolved by the trusted policy callback; no token claim
    can grant BRAHMA permissions. The replay database must be durable and
    shared by all workers that accept assertions for the same issuer.
    """
    replay_guard = SQLiteOIDCReplayGuard(replay_database)
    key_resolver = TrustedOIDCDiscovery(
        issuer=issuer,
        discovery_uri=discovery_uri,
        allowed_hosts=allowed_hosts,
        fetch_json=fetch_json,
        clock=clock,
        metadata_ttl_seconds=metadata_ttl_seconds,
        jwks_cache_ttl_seconds=jwks_cache_ttl_seconds,
        max_jwks_cache_ttl_seconds=max_jwks_cache_ttl_seconds,
    )
    authenticator = PinnedKeyOIDCAuthenticator(
        issuer=issuer,
        audience=audience,
        public_keys=key_resolver,
        clock=clock,
        replay_guard=replay_guard,
        nonce_validator=nonce_validator,
        leeway_seconds=leeway_seconds,
    )
    principal_boundary = TrustedPrincipalBoundary(
        authenticator=authenticator,
        map_principal_id=map_principal_id,
        resolve_permissions=resolve_permissions,
        audit_sink=audit_sink,
        clock=clock,
    )
    return OIDCAuthenticationStack(
        authenticator=authenticator,
        replay_guard=replay_guard,
        principal_boundary=principal_boundary,
        key_resolver=key_resolver,
    )
