"""Trusted-URI JWKS loader with bounded cache and strict JWK validation.

Network transport is injected by deployment. The fetcher must enforce TLS
certificate validation, redirect restrictions, response-size limits and
connection/read timeouts. This module never trusts a URI from an unverified JWT.
"""
from __future__ import annotations

import base64
import threading
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa


class JWKSProviderError(RuntimeError):
    """Raised when configured JWKS material cannot be safely resolved."""


def _b64uint(value: object) -> int:
    if not isinstance(value, str) or not value:
        raise JWKSProviderError("JWK integer parameter is missing")
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except Exception as exc:
        raise JWKSProviderError("JWK integer parameter is malformed") from exc
    if not raw:
        raise JWKSProviderError("JWK integer parameter is empty")
    return int.from_bytes(raw, "big")


def _b64bytes(value: object) -> bytes:
    if not isinstance(value, str) or not value:
        raise JWKSProviderError("JWK byte parameter is missing")
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except Exception as exc:
        raise JWKSProviderError("JWK byte parameter is malformed") from exc
    if not raw:
        raise JWKSProviderError("JWK byte parameter is empty")
    return raw


class TrustedJWKSProvider:
    """Resolve signing keys from one deployment-pinned HTTPS JWKS URI."""

    def __init__(
        self,
        *,
        jwks_uri: str,
        fetch_json,
        clock,
        cache_ttl_seconds: int = 300,
        max_cache_ttl_seconds: int = 3600,
    ) -> None:
        parsed = urlsplit(jwks_uri) if isinstance(jwks_uri, str) else None
        if (
            parsed is None or parsed.scheme != "https" or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.fragment
        ):
            raise ValueError("jwks_uri must be a trusted HTTPS URL without userinfo or fragment")
        if not callable(fetch_json) or not callable(clock):
            raise TypeError("fetch_json and clock must be callable")
        if (
            isinstance(cache_ttl_seconds, bool) or not isinstance(cache_ttl_seconds, int)
            or cache_ttl_seconds < 1
            or isinstance(max_cache_ttl_seconds, bool)
            or not isinstance(max_cache_ttl_seconds, int)
            or max_cache_ttl_seconds < cache_ttl_seconds
        ):
            raise ValueError("JWKS cache TTL bounds are invalid")
        self._uri = jwks_uri
        self._fetch = fetch_json
        self._clock = clock
        self._ttl = cache_ttl_seconds
        self._max_ttl = max_cache_ttl_seconds
        self._lock = threading.RLock()
        self._keys = {}
        self._expires_at = 0
        self._last_unknown_refresh = -1

    @staticmethod
    def _parse_key(jwk):
        if not isinstance(jwk, dict):
            raise JWKSProviderError("JWKS key entry must be an object")
        if any(name in jwk for name in ("d", "p", "q", "dp", "dq", "qi", "oth")):
            raise JWKSProviderError("JWKS response must not contain private key material")
        if jwk.get("use", "sig") != "sig":
            return None
        key_ops = jwk.get("key_ops")
        if key_ops is not None and (not isinstance(key_ops, list) or "verify" not in key_ops):
            return None
        kid, alg, kty = jwk.get("kid"), jwk.get("alg"), jwk.get("kty")
        if not isinstance(kid, str) or not kid.strip() or not isinstance(alg, str):
            raise JWKSProviderError("JWKS signing key requires kid and alg")
        if alg == "RS256" and kty == "RSA":
            n, e = _b64uint(jwk.get("n")), _b64uint(jwk.get("e"))
            if n.bit_length() < 2048 or e < 3 or e % 2 == 0:
                raise JWKSProviderError("RSA JWK parameters are below safe minimums")
            return kid, rsa.RSAPublicNumbers(e, n).public_key()
        if alg == "ES256" and kty == "EC" and jwk.get("crv") == "P-256":
            x, y = _b64uint(jwk.get("x")), _b64uint(jwk.get("y"))
            return kid, ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()
        if alg == "EdDSA" and kty == "OKP" and jwk.get("crv") == "Ed25519":
            raw = _b64bytes(jwk.get("x"))
            if len(raw) != 32:
                raise JWKSProviderError("Ed25519 JWK public key must be 32 bytes")
            return kid, ed25519.Ed25519PublicKey.from_public_bytes(raw)
        # Ignore non-signing algorithms/key types; reject unsupported signing keys.
        if alg not in {"RS256", "ES256", "EdDSA"}:
            return None
        raise JWKSProviderError("JWKS key type or curve does not match its signing algorithm")

    def _refresh_locked(self, now: int) -> None:
        document = self._fetch(self._uri)
        if not isinstance(document, dict) or not isinstance(document.get("keys"), list):
            raise JWKSProviderError("JWKS response must contain a keys array")
        candidate = {}
        for jwk in document["keys"]:
            parsed = self._parse_key(jwk)
            if parsed is None:
                continue
            kid, key = parsed
            if kid in candidate:
                raise JWKSProviderError("JWKS contains duplicate signing key IDs")
            candidate[kid] = key
        if not candidate:
            raise JWKSProviderError("JWKS contains no supported signing keys")
        self._keys = candidate
        self._expires_at = now + min(self._ttl, self._max_ttl)

    def resolve(self, key_id: str, now: int):
        if not isinstance(key_id, str) or not key_id.strip():
            return None
        if isinstance(now, bool) or not isinstance(now, int):
            raise JWKSProviderError("Trusted clock must return integer timestamps")
        with self._lock:
            if now >= self._expires_at:
                self._refresh_locked(now)
            key = self._keys.get(key_id)
            if key is None:
                # One forced refresh for unknown kid supports rotation without
                # allowing arbitrary repeated network fetches for known keys.
                if self._last_unknown_refresh < 0 or now - self._last_unknown_refresh >= 30:
                    self._refresh_locked(now)
                    self._last_unknown_refresh = now
                key = self._keys.get(key_id)
            return key



class TrustedOIDCDiscovery:
    """Validate pinned OIDC discovery metadata and construct its JWKS provider.

    The discovery URL and allowed host set are deployment configuration. The
    metadata issuer must exactly match the configured issuer. The returned
    JWKS URI must be HTTPS and belong to an explicitly allowed host.
    """

    def __init__(
        self,
        *,
        issuer: str,
        discovery_uri: str,
        allowed_hosts,
        fetch_json,
        clock,
        metadata_ttl_seconds: int = 300,
        jwks_cache_ttl_seconds: int = 300,
        max_jwks_cache_ttl_seconds: int = 3600,
    ) -> None:
        issuer_parts = urlsplit(issuer) if isinstance(issuer, str) else None
        discovery_parts = urlsplit(discovery_uri) if isinstance(discovery_uri, str) else None
        if (
            issuer_parts is None or issuer_parts.scheme != "https"
            or not issuer_parts.hostname or issuer_parts.username is not None
            or issuer_parts.password is not None or issuer_parts.fragment
            or issuer != issuer.rstrip("/")
        ):
            raise ValueError("OIDC issuer must be a normalized HTTPS identifier")
        if (
            discovery_parts is None or discovery_parts.scheme != "https"
            or not discovery_parts.hostname or discovery_parts.username is not None
            or discovery_parts.password is not None or discovery_parts.fragment
        ):
            raise ValueError("OIDC discovery URI must be a trusted HTTPS URL")
        if not callable(fetch_json) or not callable(clock):
            raise TypeError("fetch_json and clock must be callable")
        if (
            isinstance(metadata_ttl_seconds, bool)
            or not isinstance(metadata_ttl_seconds, int) or metadata_ttl_seconds < 1
        ):
            raise ValueError("metadata_ttl_seconds must be a positive integer")
        try:
            host_items = tuple(allowed_hosts)
        except TypeError as exc:
            raise ValueError("allowed_hosts must be an iterable of host names") from exc
        hosts = frozenset(
            item.lower().rstrip(".") for item in host_items
            if isinstance(item, str) and item.strip()
        )
        if not hosts or len(hosts) != len(host_items):
            raise ValueError("allowed_hosts must contain only non-empty host names")
        if discovery_parts.hostname.lower().rstrip(".") not in hosts:
            raise ValueError("Discovery host is not in the deployment allow-list")
        self._issuer = issuer
        self._discovery_uri = discovery_uri
        self._allowed_hosts = hosts
        self._fetch = fetch_json
        self._clock = clock
        self._metadata_ttl = metadata_ttl_seconds
        self._jwks_ttl = jwks_cache_ttl_seconds
        self._jwks_max_ttl = max_jwks_cache_ttl_seconds
        self._lock = threading.RLock()
        self._metadata = None
        self._metadata_expires_at = 0
        self._jwks_provider = None

    def _load_metadata_locked(self, now: int):
        document = self._fetch(self._discovery_uri)
        if not isinstance(document, dict):
            raise JWKSProviderError("OIDC discovery response must be a JSON object")
        if document.get("issuer") != self._issuer:
            raise JWKSProviderError("OIDC discovery issuer does not match configured issuer")
        jwks_uri = document.get("jwks_uri")
        parts = urlsplit(jwks_uri) if isinstance(jwks_uri, str) else None
        if (
            parts is None or parts.scheme != "https" or not parts.hostname
            or parts.username is not None or parts.password is not None
            or parts.fragment or parts.hostname.lower().rstrip(".") not in self._allowed_hosts
        ):
            raise JWKSProviderError("OIDC metadata JWKS URI violates HTTPS host policy")
        algorithms = document.get("id_token_signing_alg_values_supported")
        if algorithms is not None and (
            not isinstance(algorithms, list)
            or not any(item in {"RS256", "ES256", "EdDSA"} for item in algorithms)
        ):
            raise JWKSProviderError("OIDC provider advertises no supported signing algorithm")
        self._metadata = dict(document)
        self._metadata_expires_at = now + self._metadata_ttl
        self._jwks_provider = TrustedJWKSProvider(
            jwks_uri=jwks_uri,
            fetch_json=self._fetch,
            clock=self._clock,
            cache_ttl_seconds=self._jwks_ttl,
            max_cache_ttl_seconds=self._jwks_max_ttl,
        )

    def resolve(self, key_id: str, now: int):
        if isinstance(now, bool) or not isinstance(now, int):
            raise JWKSProviderError("Trusted clock must return integer timestamps")
        with self._lock:
            if self._jwks_provider is None or now >= self._metadata_expires_at:
                self._load_metadata_locked(now)
            provider = self._jwks_provider
        return provider.resolve(key_id, now)

    @property
    def metadata(self):
        """Return a defensive copy of the currently validated metadata."""
        with self._lock:
            return None if self._metadata is None else dict(self._metadata)
