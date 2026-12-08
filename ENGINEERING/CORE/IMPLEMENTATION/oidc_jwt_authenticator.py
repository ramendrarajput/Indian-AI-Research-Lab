"""Pinned-key JWT assertion verifier for deployment-configured OIDC identity.

This verifier deliberately does not fetch JWKS or perform discovery. Public keys,
issuer, audience, nonce validation and replay storage are supplied by trusted
deployment configuration. Only RS256, ES256 and EdDSA are accepted.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from typing import Callable, Mapping

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa

try:
    from .authentication_boundary import AuthenticationError, VerifiedIdentity
except ImportError:
    from authentication_boundary import AuthenticationError, VerifiedIdentity


_B64URL = re.compile(r"^[A-Za-z0-9_-]+$")


def _decode_segment(segment: str) -> bytes:
    if not isinstance(segment, str) or not segment or not _B64URL.fullmatch(segment):
        raise AuthenticationError("JWT contains an invalid base64url segment")
    try:
        return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    except Exception as exc:
        raise AuthenticationError("JWT contains invalid base64url data") from exc


class OIDCReplayGuard:
    """Thread-safe process-local jti replay guard; use a shared durable store in production."""
    def __init__(self) -> None:
        import threading
        self._lock = threading.Lock()
        self._seen: dict[tuple[str, str], int] = {}

    def consume(self, issuer: str, token_id: str, expires_at: int, now: int) -> bool:
        with self._lock:
            for key, expiry in tuple(self._seen.items()):
                if expiry <= now:
                    self._seen.pop(key, None)
            key = (issuer, token_id)
            if key in self._seen:
                return False
            self._seen[key] = expires_at
            return True


class PinnedKeyOIDCAuthenticator:
    """Validate compact signed JWTs against explicitly pinned issuer keys."""

    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        public_keys: Mapping[str, object],
        clock: Callable[[], int],
        replay_guard,
        nonce_validator: Callable[[str], bool],
        leeway_seconds: int = 60,
    ) -> None:
        if not isinstance(issuer, str) or not issuer.strip() or issuer != issuer.strip():
            raise ValueError("issuer must be normalized and non-empty")
        if not isinstance(audience, str) or not audience.strip() or audience != audience.strip():
            raise ValueError("audience must be normalized and non-empty")
        is_static_key_map = isinstance(public_keys, Mapping)
        is_trusted_resolver = callable(getattr(public_keys, "resolve", None))
        if not is_static_key_map and not is_trusted_resolver:
            raise TypeError(
                "public_keys must be a non-empty key mapping or expose resolve(key_id, now)"
            )
        if is_static_key_map:
            if not public_keys:
                raise ValueError("At least one pinned public key is required")
            if any(not isinstance(k, str) or not k.strip() for k in public_keys):
                raise ValueError("Pinned key IDs must be non-empty strings")
        if not callable(clock) or not callable(nonce_validator):
            raise TypeError("clock and nonce_validator must be callable")
        if not callable(getattr(replay_guard, "consume", None)):
            raise TypeError("replay_guard must implement consume(issuer, jti, exp, now)")
        if isinstance(leeway_seconds, bool) or not isinstance(leeway_seconds, int) or not 0 <= leeway_seconds <= 300:
            raise ValueError("leeway_seconds must be between 0 and 300")
        self._issuer, self._audience = issuer, audience
        self._keys = public_keys  # May be a deployment-managed rotating key set with get(kid, now).
        self._clock, self._replay_guard = clock, replay_guard
        self._nonce_validator = nonce_validator
        self._leeway = leeway_seconds

    @staticmethod
    def _verify_signature(key, algorithm: str, signing_input: bytes, signature: bytes) -> None:
        try:
            if algorithm == "RS256" and isinstance(key, rsa.RSAPublicKey):
                key.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
            elif algorithm == "ES256" and isinstance(key, ec.EllipticCurvePublicKey):
                if len(signature) != 64:
                    raise ValueError("Invalid ES256 signature length")
                from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
                der_signature = encode_dss_signature(
                    int.from_bytes(signature[:32], "big"),
                    int.from_bytes(signature[32:], "big"),
                )
                key.verify(der_signature, signing_input, ec.ECDSA(hashes.SHA256()))
            elif algorithm == "EdDSA" and isinstance(key, ed25519.Ed25519PublicKey):
                key.verify(signature, signing_input)
            else:
                raise AuthenticationError("JWT algorithm does not match the configured key type")
        except AuthenticationError:
            raise
        except Exception as exc:
            raise AuthenticationError("JWT signature verification failed") from exc

    def authenticate(self, assertion: object) -> VerifiedIdentity:
        if not isinstance(assertion, str):
            raise AuthenticationError("OIDC assertion must be a compact JWT string")
        parts = assertion.split(".")
        if len(parts) != 3:
            raise AuthenticationError("OIDC assertion is not a compact signed JWT")
        header = json.loads(_decode_segment(parts[0]))
        claims = json.loads(_decode_segment(parts[1]))
        if not isinstance(header, dict) or not isinstance(claims, dict):
            raise AuthenticationError("JWT header and claims must be JSON objects")
        if set(header) - {"alg", "kid", "typ"}:
            raise AuthenticationError("JWT contains unsupported header parameters")
        algorithm, key_id = header.get("alg"), header.get("kid")
        if algorithm not in {"RS256", "ES256", "EdDSA"} or not isinstance(key_id, str):
            raise AuthenticationError("JWT algorithm or key identifier is unsupported")
        now = self._clock()
        if isinstance(now, bool) or not isinstance(now, int):
            raise AuthenticationError("Trusted clock returned an invalid timestamp")
        resolver = getattr(self._keys, "resolve", None)
        key = resolver(key_id, now) if callable(resolver) else self._keys.get(key_id)
        if key is None:
            raise AuthenticationError("JWT key identifier is not trusted")
        self._verify_signature(key, algorithm, (parts[0] + "." + parts[1]).encode("ascii"), _decode_segment(parts[2]))

        now = self._clock()
        if isinstance(now, bool) or not isinstance(now, int):
            raise AuthenticationError("Trusted clock returned an invalid timestamp")
        issuer = claims.get("iss")
        subject = claims.get("sub")
        audience = claims.get("aud")
        exp, issued_at = claims.get("exp"), claims.get("iat")
        not_before = claims.get("nbf", issued_at)
        token_id, nonce = claims.get("jti"), claims.get("nonce")
        if issuer != self._issuer or not isinstance(subject, str) or not subject.strip():
            raise AuthenticationError("JWT issuer or subject is invalid")
        audiences = [audience] if isinstance(audience, str) else audience
        if not isinstance(audiences, list) or self._audience not in audiences:
            raise AuthenticationError("JWT audience does not match this Runtime")
        for name, value in (("exp", exp), ("iat", issued_at), ("nbf", not_before)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise AuthenticationError(f"JWT {name} claim is invalid")
        if exp <= now - self._leeway or issued_at > now + self._leeway or not_before > now + self._leeway:
            raise AuthenticationError("JWT is expired or not yet valid")
        if not isinstance(token_id, str) or not token_id.strip():
            raise AuthenticationError("JWT jti claim is required for replay protection")
        if not isinstance(nonce, str) or not nonce or not self._nonce_validator(nonce):
            raise AuthenticationError("JWT nonce validation failed")
        if not self._replay_guard.consume(self._issuer, token_id, exp, now):
            raise AuthenticationError("JWT assertion replay detected")
        return VerifiedIdentity(
            issuer=self._issuer,
            subject=subject,
            audience=self._audience,
            expires_at=exp,
            authenticated_at=now,
        )


class SQLiteOIDCReplayGuard:
    """Durable, multi-process jti replay guard backed by a file SQLite database."""

    def __init__(self, database: str, *, timeout_seconds: float = 5.0) -> None:
        import os
        import sqlite3
        if not isinstance(database, str) or not database.strip() or database == ":memory:":
            raise ValueError("Replay guard requires a file-backed SQLite database")
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self._database = os.path.abspath(database)
        self._timeout = float(timeout_seconds)
        with sqlite3.connect(self._database, timeout=self._timeout) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS oidc_assertion_replay (
                    issuer TEXT NOT NULL,
                    token_id TEXT NOT NULL,
                    expires_at INTEGER NOT NULL,
                    PRIMARY KEY (issuer, token_id)
                )
                """
            )

    def consume(self, issuer: str, token_id: str, expires_at: int, now: int) -> bool:
        import sqlite3
        if (
            not isinstance(issuer, str) or not issuer
            or not isinstance(token_id, str) or not token_id
            or isinstance(expires_at, bool) or not isinstance(expires_at, int)
            or isinstance(now, bool) or not isinstance(now, int)
            or expires_at <= now
        ):
            raise ValueError("Replay guard input is invalid or already expired")
        connection = sqlite3.connect(
            self._database, timeout=self._timeout, isolation_level=None
        )
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "DELETE FROM oidc_assertion_replay WHERE expires_at <= ?", (now,)
            )
            cursor = connection.execute(
                "INSERT OR IGNORE INTO oidc_assertion_replay "
                "(issuer, token_id, expires_at) VALUES (?, ?, ?)",
                (issuer, token_id, expires_at),
            )
            accepted = cursor.rowcount == 1
            connection.execute("COMMIT")
            return accepted
        except Exception:
            try:
                connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            connection.close()
