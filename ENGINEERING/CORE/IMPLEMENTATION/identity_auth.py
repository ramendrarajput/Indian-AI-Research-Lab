"""Production-oriented local identity provider for Project BRAHMA.

Uses only the Python standard library. Access tokens are short-lived HS256 JWTs;
refresh tokens are opaque random values stored only as SHA-256 hashes and rotated
on every use. For production, place the signing key in a managed secret store and
use a hardened database deployment (TLS, backups, filesystem permissions).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional


class AuthenticationError(ValueError):
    """Credentials or tokens are invalid, expired, or revoked."""


def _b64e(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64d(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _hash_token(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class TokenPair:
    access_token: str
    refresh_token: str
    token_type: str = "Bearer"
    expires_in: int = 900


@dataclass(frozen=True, slots=True)
class TokenIdentity:
    subject: str
    permissions: frozenset[str]
    token_id: str
    expires_at: int


class IdentityAuthService:
    """SQLite-backed users, password verification, JWT access and rotating refresh tokens."""

    def __init__(
        self,
        database_path: str | Path,
        *,
        signing_key: Optional[str] = None,
        issuer: str = "project-brahma",
        access_ttl_seconds: int = 900,
        refresh_ttl_seconds: int = 60 * 60 * 24 * 30,
        password_iterations: int = 600_000,
    ) -> None:
        key = signing_key or os.getenv("BRAHMA_AUTH_SIGNING_KEY")
        if not key or len(key.encode("utf-8")) < 32:
            raise ValueError(
                "BRAHMA_AUTH_SIGNING_KEY must be configured with at least 32 bytes "
                "from a secret manager; never hard-code it."
            )
        if access_ttl_seconds < 60 or refresh_ttl_seconds <= access_ttl_seconds:
            raise ValueError("Token TTL configuration is unsafe.")
        self._key = key.encode("utf-8")
        self.issuer = issuer
        self.access_ttl_seconds = access_ttl_seconds
        self.refresh_ttl_seconds = refresh_ttl_seconds
        self.password_iterations = password_iterations
        self.database_path = str(database_path)
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self._initialize_database()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        return connection

    def _initialize_database(self) -> None:
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS brahma_users (
                    user_id TEXT PRIMARY KEY,
                    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    password_salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL,
                    password_iterations INTEGER NOT NULL,
                    permissions_json TEXT NOT NULL,
                    disabled INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS brahma_refresh_tokens (
                    token_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES brahma_users(user_id),
                    expires_at INTEGER NOT NULL,
                    created_at INTEGER NOT NULL,
                    revoked_at INTEGER
                );
                CREATE INDEX IF NOT EXISTS idx_brahma_refresh_user
                    ON brahma_refresh_tokens(user_id);
                CREATE TABLE IF NOT EXISTS brahma_revoked_access_tokens (
                    token_id TEXT PRIMARY KEY, revoked_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL
                );
            """)

    def create_user(
        self, username: str, password: str, permissions: Iterable[str] = ()
    ) -> str:
        username = username.strip()
        if len(username) < 3 or len(username) > 128:
            raise ValueError("username must contain 3..128 characters")
        if len(password) < 12:
            raise ValueError("password must contain at least 12 characters")
        grants = sorted(set(permissions))
        if any(not p or len(p) > 160 for p in grants):
            raise ValueError("invalid permission identifier")
        salt = secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt,
            self.password_iterations, dklen=32
        )
        user_id = "user:" + str(uuid.uuid4())
        with self._connect() as db:
            try:
                db.execute(
                    """INSERT INTO brahma_users
                    (user_id, username, password_salt, password_hash,
                     password_iterations, permissions_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (user_id, username, salt, digest, self.password_iterations,
                     json.dumps(grants), int(time.time())),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("username already exists") from exc
        return user_id

    def authenticate(self, username: str, password: str) -> TokenPair:
        with self._connect() as db:
            user = db.execute(
                "SELECT * FROM brahma_users WHERE username = ? COLLATE NOCASE",
                (username.strip(),),
            ).fetchone()
        if user is None or user["disabled"]:
            raise AuthenticationError("Invalid username or password")
        candidate = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), user["password_salt"],
            user["password_iterations"], dklen=32
        )
        if not hmac.compare_digest(candidate, user["password_hash"]):
            raise AuthenticationError("Invalid username or password")
        return self._issue_pair(user["user_id"], json.loads(user["permissions_json"]))

    def _sign_jwt(self, claims: dict) -> str:
        header = _b64e(json.dumps(
            {"alg": "HS256", "typ": "JWT"}, separators=(",", ":")
        ).encode())
        payload = _b64e(json.dumps(claims, separators=(",", ":"), sort_keys=True).encode())
        signing_input = f"{header}.{payload}".encode("ascii")
        signature = _b64e(hmac.new(self._key, signing_input, hashlib.sha256).digest())
        return f"{header}.{payload}.{signature}"

    def _issue_pair(self, user_id: str, permissions: list[str]) -> TokenPair:
        now = int(time.time())
        access_jti = str(uuid.uuid4())
        access = self._sign_jwt({
            "iss": self.issuer, "sub": user_id, "iat": now,
            "exp": now + self.access_ttl_seconds, "jti": access_jti,
            "typ": "access", "permissions": permissions,
        })
        refresh = secrets.token_urlsafe(48)
        with self._connect() as db:
            db.execute(
                """INSERT INTO brahma_refresh_tokens
                (token_hash, user_id, expires_at, created_at)
                VALUES (?, ?, ?, ?)""",
                (_hash_token(refresh), user_id, now + self.refresh_ttl_seconds, now),
            )
        return TokenPair(access, refresh, expires_in=self.access_ttl_seconds)

    def verify_access_token(self, token: str) -> TokenIdentity:
        try:
            header_part, payload_part, signature_part = token.split(".")
            signing_input = f"{header_part}.{payload_part}".encode("ascii")
            expected = hmac.new(self._key, signing_input, hashlib.sha256).digest()
            if not hmac.compare_digest(expected, _b64d(signature_part)):
                raise AuthenticationError("Invalid access token signature")
            header = json.loads(_b64d(header_part))
            claims = json.loads(_b64d(payload_part))
            now = int(time.time())
            if header != {"alg": "HS256", "typ": "JWT"}:
                raise AuthenticationError("Unsupported token header")
            if claims.get("iss") != self.issuer or claims.get("typ") != "access":
                raise AuthenticationError("Invalid token issuer or type")
            if not isinstance(claims.get("exp"), int) or claims["exp"] <= now:
                raise AuthenticationError("Access token expired")
            if not isinstance(claims.get("iat"), int) or claims["iat"] > now + 30:
                raise AuthenticationError("Invalid token issue time")
            if not claims.get("sub") or not claims.get("jti"):
                raise AuthenticationError("Required token claims are missing")
            permissions = claims.get("permissions")
            if not isinstance(permissions, list) or any(not isinstance(p, str) for p in permissions):
                raise AuthenticationError("Invalid permissions claim")
            with self._connect() as db:
                user = db.execute(
                    "SELECT disabled FROM brahma_users WHERE user_id = ?",
                    (claims["sub"],),
                ).fetchone()
                revoked = db.execute(
                    "SELECT 1 FROM brahma_revoked_access_tokens WHERE token_id = ?",
                    (claims["jti"],),
                ).fetchone()
            if user is None or user["disabled"]:
                raise AuthenticationError("Identity is disabled or unavailable")
            if revoked is not None:
                raise AuthenticationError("Access token has been revoked")
            return TokenIdentity(
                claims["sub"], frozenset(permissions), claims["jti"], claims["exp"]
            )
        except AuthenticationError:
            raise
        except Exception as exc:
            raise AuthenticationError("Malformed access token") from exc

    def refresh(self, refresh_token: str) -> TokenPair:
        if not refresh_token:
            raise AuthenticationError("Refresh token is required")
        now = int(time.time())
        old_hash = _hash_token(refresh_token)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT r.user_id, r.expires_at, r.revoked_at,
                          u.permissions_json, u.disabled
                   FROM brahma_refresh_tokens r
                   JOIN brahma_users u ON u.user_id = r.user_id
                   WHERE r.token_hash = ?""",
                (old_hash,),
            ).fetchone()
            if row is None or row["revoked_at"] is not None or row["expires_at"] <= now or row["disabled"]:
                db.rollback()
                raise AuthenticationError("Refresh token is invalid, expired, or revoked")
            db.execute(
                "UPDATE brahma_refresh_tokens SET revoked_at = ? WHERE token_hash = ?",
                (now, old_hash),
            )
            permissions = json.loads(row["permissions_json"])
            new_refresh = secrets.token_urlsafe(48)
            db.execute(
                """INSERT INTO brahma_refresh_tokens
                (token_hash, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)""",
                (_hash_token(new_refresh), row["user_id"],
                 now + self.refresh_ttl_seconds, now),
            )
            db.commit()
        access = self._sign_jwt({
            "iss": self.issuer, "sub": row["user_id"], "iat": now,
            "exp": now + self.access_ttl_seconds, "jti": str(uuid.uuid4()),
            "typ": "access", "permissions": permissions,
        })
        return TokenPair(access, new_refresh, expires_in=self.access_ttl_seconds)

    def principal_from_access_token(self, token: str):
        """Build a Principal only after cryptographic access-token verification."""
        identity = self.verify_access_token(token)
        from .security_manager import Principal
        return Principal(principal_id=identity.subject, permissions=identity.permissions, authenticated=True, credential=token)

    def revoke_access_token(self, access_token: str) -> None:
        """Immediately revoke one signed access token by its JWT ID."""
        try:
            header, payload, signature = access_token.split(".")
            raw = f"{header}.{payload}".encode("ascii")
            expected = _b64e(hmac.new(self._key, raw, hashlib.sha256).digest())
            if not hmac.compare_digest(expected, signature):
                raise AuthenticationError("Invalid access token signature")
            claims = json.loads(_b64d(payload))
            if claims.get("iss") != self.issuer or claims.get("typ") != "access":
                raise AuthenticationError("Invalid access token")
            token_id, expiry = claims["jti"], int(claims["exp"])
            if expiry <= int(time.time()):
                return
            with self._connect() as db:
                db.execute(
                    "INSERT OR IGNORE INTO brahma_revoked_access_tokens VALUES (?, ?, ?)",
                    (token_id, int(time.time()), expiry),
                )
        except AuthenticationError:
            raise
        except Exception as exc:
            raise AuthenticationError("Malformed access token") from exc

    def revoke_session(self, access_token: str, refresh_token: str) -> None:
        """Revoke both tokens associated with a client session."""
        self.revoke_access_token(access_token)
        self.revoke_refresh_token(refresh_token)

    def revoke_refresh_token(self, refresh_token: str) -> None:
        with self._connect() as db:
            db.execute(
                """UPDATE brahma_refresh_tokens SET revoked_at = ?
                   WHERE token_hash = ? AND revoked_at IS NULL""",
                (int(time.time()), _hash_token(refresh_token)),
            )

    def revoke_all_user_refresh_tokens(self, user_id: str) -> None:
        with self._connect() as db:
            db.execute(
                """UPDATE brahma_refresh_tokens SET revoked_at = ?
                   WHERE user_id = ? AND revoked_at IS NULL""",
                (int(time.time()), user_id),
            )

    def set_user_disabled(self, user_id: str, disabled: bool = True) -> None:
        with self._connect() as db:
            cursor = db.execute(
                "UPDATE brahma_users SET disabled = ? WHERE user_id = ?",
                (int(disabled), user_id),
            )
            if cursor.rowcount != 1:
                raise KeyError("Unknown user")
            if disabled:
                db.execute(
                    """UPDATE brahma_refresh_tokens SET revoked_at = ?
                       WHERE user_id = ? AND revoked_at IS NULL""",
                    (int(time.time()), user_id),
                )
