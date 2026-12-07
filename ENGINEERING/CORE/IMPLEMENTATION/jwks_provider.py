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
                if self._last_unknown_refresh != now:
                    self._refresh_locked(now)
                    self._last_unknown_refresh = now
                key = self._keys.get(key_id)
            return key
