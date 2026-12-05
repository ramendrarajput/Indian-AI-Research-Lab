"""Local identity provider for BRAHMA with hardened token and password lifecycle.

This is a local credential provider, not an OAuth/OIDC server. Production
deployments must use TLS, managed signing keys, backups, filesystem controls,
MFA and external abuse monitoring.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Optional


class AuthenticationError(ValueError):
    """Credentials or tokens are invalid, expired, locked or revoked."""


def _b64e(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64d(value: str) -> bytes:
    if not value or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise AuthenticationError("Malformed token encoding")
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
    """SQLite users, PBKDF2 passwords, HS256 access JWTs and rotating refresh tokens."""

    def __init__(
        self,
        database_path: str | Path,
        *,
        signing_key: Optional[str] = None,
        issuer: str = "project-brahma",
        audience: str = "project-brahma-runtime",
        access_ttl_seconds: int = 900,
        refresh_ttl_seconds: int = 60 * 60 * 24 * 30,
        password_iterations: int = 600_000,
        max_failed_attempts: int = 8,
        lockout_seconds: int = 60,
    ) -> None:
        key = signing_key or os.getenv("BRAHMA_AUTH_SIGNING_KEY")
        if not key or len(key.encode("utf-8")) < 32:
            raise ValueError("BRAHMA_AUTH_SIGNING_KEY must contain at least 32 random bytes.")
        if not 60 <= access_ttl_seconds <= 3600:
            raise ValueError("access_ttl_seconds must be between 60 and 3600")
        if not access_ttl_seconds < refresh_ttl_seconds <= 60 * 60 * 24 * 90:
            raise ValueError("refresh_ttl_seconds must exceed access TTL and be <= 90 days")
        if password_iterations < 300_000:
            raise ValueError("PBKDF2 iteration count is below the safe minimum")
        if max_failed_attempts < 3 or lockout_seconds < 10:
            raise ValueError("Unsafe login throttling configuration")
        self._key = key.encode("utf-8")
        self.issuer = issuer
        self.audience = audience
        self.access_ttl_seconds = access_ttl_seconds
        self.refresh_ttl_seconds = refresh_ttl_seconds
        self.password_iterations = password_iterations
        self.max_failed_attempts = max_failed_attempts
        self.lockout_seconds = lockout_seconds
        self.database_path = str(database_path)
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self._dummy_salt = b"BRAHMA-DUMMY-SALT"
        self._dummy_hash = hashlib.pbkdf2_hmac(
            "sha256", b"not-a-real-password", self._dummy_salt,
            self.password_iterations, dklen=32
        )
        self._initialize_database()
        try:
            os.chmod(self.database_path, 0o600)
        except OSError:
            # Windows ACLs must be configured by the deployment operator.
            pass

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA journal_mode = WAL")
        try:
            yield db
        finally:
            db.close()

    def _initialize_database(self) -> None:
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS brahma_users (
                    user_id TEXT PRIMARY KEY,
                    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    password_salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL,
                    password_iterations INTEGER NOT NULL,
                    permissions_json TEXT NOT NULL,
                    disabled INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    auth_version INTEGER NOT NULL DEFAULT 1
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
                    token_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    revoked_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_brahma_revoked_expiry
                    ON brahma_revoked_access_tokens(expires_at);
                CREATE TABLE IF NOT EXISTS brahma_login_attempts (
                    username_key TEXT PRIMARY KEY,
                    failed_attempts INTEGER NOT NULL,
                    locked_until INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );
            """)
            # Backward-compatible schema upgrades for databases from the first PR.
            user_columns = {r["name"] for r in db.execute("PRAGMA table_info(brahma_users)")}
            if "updated_at" not in user_columns:
                db.execute("ALTER TABLE brahma_users ADD COLUMN updated_at INTEGER NOT NULL DEFAULT 0")
            if "auth_version" not in user_columns:
                db.execute("ALTER TABLE brahma_users ADD COLUMN auth_version INTEGER NOT NULL DEFAULT 1")
            revoked_columns = {r["name"] for r in db.execute("PRAGMA table_info(brahma_revoked_access_tokens)")}
            if "user_id" not in revoked_columns:
                db.execute("ALTER TABLE brahma_revoked_access_tokens ADD COLUMN user_id TEXT NOT NULL DEFAULT ''")

    @staticmethod
    def _validate_permissions(permissions: Iterable[str]) -> list[str]:
        grants = sorted(set(permissions))
        if any(not isinstance(p, str) or not re.fullmatch(r"[a-zA-Z0-9_*.-]{1,160}", p) for p in grants):
            raise ValueError("Invalid permission identifier")
        return grants

    @staticmethod
    def _password_digest(password: str, salt: bytes, iterations: int) -> bytes:
        return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations, dklen=32)

    def create_user(self, username: str, password: str, permissions: Iterable[str] = ()) -> str:
        username = username.strip()
        if not re.fullmatch(r"[A-Za-z0-9_.@-]{3,128}", username):
            raise ValueError("username must be 3..128 safe characters")
        if not isinstance(password, str) or len(password) < 12 or len(password) > 1024:
            raise ValueError("password must contain 12..1024 characters")
        grants = self._validate_permissions(permissions)
        salt = secrets.token_bytes(16)
        digest = self._password_digest(password, salt, self.password_iterations)
        user_id, now = "user:" + str(uuid.uuid4()), int(time.time())
        with self._db() as db:
            try:
                db.execute(
                    """INSERT INTO brahma_users
                    (user_id, username, password_salt, password_hash,
                     password_iterations, permissions_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (user_id, username, salt, digest, self.password_iterations,
                     json.dumps(grants), now, now),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("username already exists") from exc
        return user_id

    def _login_key(self, username: str) -> str:
        return _hash_token(username.strip().casefold())

    def _check_login_throttle(self, db: sqlite3.Connection, username_key: str, now: int) -> None:
        row = db.execute(
            "SELECT locked_until FROM brahma_login_attempts WHERE username_key = ?",
            (username_key,),
        ).fetchone()
        if row and row["locked_until"] > now:
            raise AuthenticationError("Login temporarily locked; try again later")

    def _record_failed_login(self, username_key: str, now: int) -> None:
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT failed_attempts FROM brahma_login_attempts WHERE username_key = ?",
                (username_key,),
            ).fetchone()
            attempts = (row["failed_attempts"] if row else 0) + 1
            locked_until = now + self.lockout_seconds if attempts >= self.max_failed_attempts else 0
            db.execute(
                """INSERT INTO brahma_login_attempts
                   (username_key, failed_attempts, locked_until, updated_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(username_key) DO UPDATE SET
                   failed_attempts=excluded.failed_attempts,
                   locked_until=excluded.locked_until, updated_at=excluded.updated_at""",
                (username_key, attempts, locked_until, now),
            )
            db.commit()

    def authenticate(self, username: str, password: str) -> TokenPair:
        username = username.strip()
        now = int(time.time())
        username_key = self._login_key(username)
        with self._db() as db:
            self._check_login_throttle(db, username_key, now)
            user = db.execute(
                "SELECT * FROM brahma_users WHERE username = ? COLLATE NOCASE",
                (username,),
            ).fetchone()
        if user is None:
            candidate = self._password_digest(password if isinstance(password, str) else "", self._dummy_salt, self.password_iterations)
            hmac.compare_digest(candidate, self._dummy_hash)
            self._record_failed_login(username_key, now)
            raise AuthenticationError("Invalid username or password")
        candidate = self._password_digest(password if isinstance(password, str) else "", user["password_salt"], user["password_iterations"])
        if user["disabled"] or not hmac.compare_digest(candidate, user["password_hash"]):
            self._record_failed_login(username_key, now)
            raise AuthenticationError("Invalid username or password")
        with self._db() as db:
            db.execute("DELETE FROM brahma_login_attempts WHERE username_key = ?", (username_key,))
        return self._issue_pair(
            user["user_id"], json.loads(user["permissions_json"]), user["auth_version"]
        )

    def _sign_jwt(self, claims: dict) -> str:
        header = _b64e(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
        payload = _b64e(json.dumps(claims, separators=(",", ":"), sort_keys=True).encode())
        signing_input = f"{header}.{payload}".encode("ascii")
        signature = _b64e(hmac.new(self._key, signing_input, hashlib.sha256).digest())
        return f"{header}.{payload}.{signature}"

    def _issue_access(
        self, user_id: str, permissions: list[str], auth_version: int, now: int
    ) -> tuple[str, str]:
        token_id = str(uuid.uuid4())
        token = self._sign_jwt({
            "iss": self.issuer, "aud": self.audience, "sub": user_id,
            "iat": now, "nbf": now, "exp": now + self.access_ttl_seconds,
            "jti": token_id, "typ": "access", "permissions": permissions,
            "ver": auth_version,
        })
        return token, token_id

    def _issue_pair(self, user_id: str, permissions: list[str], auth_version: int) -> TokenPair:
        now = int(time.time())
        access, _ = self._issue_access(user_id, permissions, auth_version, now)
        refresh = secrets.token_urlsafe(48)
        with self._db() as db:
            db.execute(
                """INSERT INTO brahma_refresh_tokens
                (token_hash, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)""",
                (_hash_token(refresh), user_id, now + self.refresh_ttl_seconds, now),
            )
        return TokenPair(access, refresh, expires_in=self.access_ttl_seconds)

    def verify_access_token(self, token: str) -> TokenIdentity:
        if not isinstance(token, str) or len(token) > 8192:
            raise AuthenticationError("Malformed access token")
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
            if claims.get("iss") != self.issuer or claims.get("aud") != self.audience or claims.get("typ") != "access":
                raise AuthenticationError("Invalid token issuer, audience or type")
            for claim in ("iat", "nbf", "exp"):
                if type(claims.get(claim)) is not int:
                    raise AuthenticationError("Invalid token time claims")
            if claims["iat"] > now + 30 or claims["nbf"] > now or claims["exp"] <= now or claims["exp"] <= claims["iat"]:
                raise AuthenticationError("Access token is expired or not yet valid")
            subject, token_id = claims.get("sub"), claims.get("jti")
            if not isinstance(subject, str) or not subject or not isinstance(token_id, str) or not token_id:
                raise AuthenticationError("Required token claims are missing")
            if type(claims.get("ver")) is not int or claims["ver"] < 1:
                raise AuthenticationError("Invalid credential version")
            token_permissions = claims.get("permissions")
            if not isinstance(token_permissions, list) or any(not isinstance(p, str) for p in token_permissions):
                raise AuthenticationError("Invalid permissions claim")
            with self._db() as db:
                user = db.execute(
                    "SELECT disabled, permissions_json, auth_version FROM brahma_users WHERE user_id = ?",
                    (subject,),
                ).fetchone()
                revoked = db.execute(
                    "SELECT 1 FROM brahma_revoked_access_tokens WHERE token_id = ?",
                    (token_id,),
                ).fetchone()
            if user is None or user["disabled"]:
                raise AuthenticationError("Identity is disabled or unavailable")
            current_permissions = frozenset(json.loads(user["permissions_json"]))
            if frozenset(token_permissions) != current_permissions or claims["ver"] != user["auth_version"]:
                raise AuthenticationError("Token credentials or permissions are stale")
            if revoked is not None:
                raise AuthenticationError("Access token has been revoked")
            return TokenIdentity(subject, current_permissions, token_id, claims["exp"])
        except AuthenticationError:
            raise
        except Exception as exc:
            raise AuthenticationError("Malformed access token") from exc

    def refresh(self, refresh_token: str) -> TokenPair:
        if not isinstance(refresh_token, str) or not refresh_token or len(refresh_token) > 512:
            raise AuthenticationError("Refresh token is invalid")
        now, old_hash = int(time.time()), _hash_token(refresh_token)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT r.user_id, r.expires_at, r.revoked_at,
                          u.permissions_json, u.disabled, u.auth_version
                   FROM brahma_refresh_tokens r
                   JOIN brahma_users u ON u.user_id = r.user_id
                   WHERE r.token_hash = ?""",
                (old_hash,),
            ).fetchone()
            if row is None or row["revoked_at"] is not None or row["expires_at"] <= now or row["disabled"]:
                db.rollback()
                raise AuthenticationError("Refresh token is invalid, expired, or revoked")
            db.execute("UPDATE brahma_refresh_tokens SET revoked_at = ? WHERE token_hash = ?", (now, old_hash))
            permissions = json.loads(row["permissions_json"])
            new_refresh = secrets.token_urlsafe(48)
            db.execute(
                """INSERT INTO brahma_refresh_tokens
                (token_hash, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)""",
                (_hash_token(new_refresh), row["user_id"], now + self.refresh_ttl_seconds, now),
            )
            db.commit()
        access, _ = self._issue_access(row["user_id"], permissions, row["auth_version"], now)
        return TokenPair(access, new_refresh, expires_in=self.access_ttl_seconds)

    def principal_from_access_token(self, token: str):
        """Build a Principal only after full access-token verification."""
        identity = self.verify_access_token(token)
        from .security_manager import Principal
        return Principal(identity.subject, identity.permissions, authenticated=True, credential=token)

    def revoke_access_token(self, access_token: str) -> None:
        """Revoke a token ID after validating its signature and issuer."""
        try:
            if not isinstance(access_token, str) or len(access_token) > 8192:
                raise AuthenticationError("Malformed access token")
            header, payload, signature = access_token.split(".")
            raw = f"{header}.{payload}".encode("ascii")
            expected = _b64e(hmac.new(self._key, raw, hashlib.sha256).digest())
            if not hmac.compare_digest(expected, signature):
                raise AuthenticationError("Invalid access token signature")
            claims = json.loads(_b64d(payload))
            if (claims.get("iss") != self.issuer or claims.get("aud") != self.audience
                    or claims.get("typ") != "access" or not claims.get("jti") or not claims.get("sub")):
                raise AuthenticationError("Invalid access token")
            expiry = int(claims["exp"])
            if expiry <= int(time.time()):
                return
            with self._db() as db:
                db.execute(
                    """INSERT OR IGNORE INTO brahma_revoked_access_tokens
                    (token_id, user_id, revoked_at, expires_at) VALUES (?, ?, ?, ?)""",
                    (claims["jti"], claims["sub"], int(time.time()), expiry),
                )
        except AuthenticationError:
            raise
        except Exception as exc:
            raise AuthenticationError("Malformed access token") from exc

    def revoke_session(self, access_token: str, refresh_token: str) -> None:
        self.revoke_access_token(access_token)
        self.revoke_refresh_token(refresh_token)

    def revoke_refresh_token(self, refresh_token: str) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE brahma_refresh_tokens SET revoked_at = ? WHERE token_hash = ? AND revoked_at IS NULL",
                (int(time.time()), _hash_token(refresh_token)),
            )

    def revoke_all_user_refresh_tokens(self, user_id: str) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE brahma_refresh_tokens SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (int(time.time()), user_id),
            )

    def set_user_permissions(self, user_id: str, permissions: Iterable[str]) -> None:
        grants = self._validate_permissions(permissions)
        with self._db() as db:
            cursor = db.execute(
                "UPDATE brahma_users SET permissions_json = ?, updated_at = ?, auth_version = auth_version + 1 WHERE user_id = ?",
                (json.dumps(grants), int(time.time()), user_id),
            )
            if cursor.rowcount != 1:
                raise KeyError("Unknown user")
            db.execute(
                "UPDATE brahma_refresh_tokens SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (int(time.time()), user_id),
            )

    def change_password(self, user_id: str, new_password: str) -> None:
        if not isinstance(new_password, str) or len(new_password) < 12 or len(new_password) > 1024:
            raise ValueError("password must contain 12..1024 characters")
        salt = secrets.token_bytes(16)
        digest = self._password_digest(new_password, salt, self.password_iterations)
        now = int(time.time())
        with self._db() as db:
            cursor = db.execute(
                """UPDATE brahma_users SET password_salt = ?, password_hash = ?,
                   password_iterations = ?, updated_at = ?, auth_version = auth_version + 1 WHERE user_id = ?""",
                (salt, digest, self.password_iterations, now, user_id),
            )
            if cursor.rowcount != 1:
                raise KeyError("Unknown user")
            db.execute(
                "UPDATE brahma_refresh_tokens SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (now, user_id),
            )

    def set_user_disabled(self, user_id: str, disabled: bool = True) -> None:
        with self._db() as db:
            cursor = db.execute(
                "UPDATE brahma_users SET disabled = ?, updated_at = ?, auth_version = auth_version + 1 WHERE user_id = ?",
                (int(disabled), int(time.time()), user_id),
            )
            if cursor.rowcount != 1:
                raise KeyError("Unknown user")
            if disabled:
                db.execute(
                    "UPDATE brahma_refresh_tokens SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                    (int(time.time()), user_id),
                )

    def prune_expired_tokens(self) -> int:
        """Remove expired revocation and refresh-token rows; return rows deleted."""
        now = int(time.time())
        with self._db() as db:
            a = db.execute("DELETE FROM brahma_revoked_access_tokens WHERE expires_at <= ?", (now,)).rowcount
            b = db.execute("DELETE FROM brahma_refresh_tokens WHERE expires_at <= ?", (now,)).rowcount
            return a + b
