"""Short-lived, resource-scoped Agent capability tokens.

Tokens are HMAC authenticated and must be issued/verified only by trusted
Runtime code. This module does not replace live SAEL authorization: every
capability issuance is expected to follow an allowed Kernel decision, and
execution should re-check the live session and policy.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass
from typing import Callable


_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")


class CapabilityError(PermissionError):
    """Raised when a capability is malformed, expired, or mismatched."""


@dataclass(frozen=True, slots=True)
class AgentCapability:
    principal_id: str
    agent_id: str
    action: str
    resource: str
    issued_at: int
    expires_at: int
    task_id: str | None = None


class AgentCapabilityAuthority:
    """Trusted issuer/verifier for narrowly scoped, expiring Agent capabilities."""

    def __init__(self, *, secret: bytes, clock: Callable[[], int] = None,
                 max_lifetime_seconds: int = 300) -> None:
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise ValueError("Capability signing secret must contain at least 32 bytes")
        if isinstance(max_lifetime_seconds, bool) or not isinstance(max_lifetime_seconds, int) or max_lifetime_seconds <= 0:
            raise ValueError("max_lifetime_seconds must be a positive integer")
        self._secret = secret
        self._clock = clock or (lambda: int(time.time()))
        self._max_lifetime = max_lifetime_seconds

    @staticmethod
    def _b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")

    @staticmethod
    def _unb64(value: str) -> bytes:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))

    def issue(self, *, principal_id: str, agent_id: str, action: str,
              resource: str, lifetime_seconds: int = 60,
              task_id: str | None = None) -> str:
        fields = (principal_id, agent_id, action, resource)
        if task_id is not None and (not isinstance(task_id, str) or not task_id.strip() or task_id != task_id.strip()):
            raise ValueError("Capability task_id must be a normalized non-empty string")
        if any(not isinstance(v, str) or not v.strip() or v != v.strip() for v in fields):
            raise ValueError("Capability identity, action, and resource must be normalized non-empty strings")
        if isinstance(lifetime_seconds, bool) or not isinstance(lifetime_seconds, int) or not 0 < lifetime_seconds <= self._max_lifetime:
            raise ValueError("Capability lifetime is outside the configured bound")
        now = self._clock()
        if isinstance(now, bool) or not isinstance(now, int) or now < 0:
            raise ValueError("Trusted clock returned an invalid timestamp")
        payload = {
            "v": 1, "principal_id": principal_id, "agent_id": agent_id,
            "action": action, "resource": resource, "issued_at": now,
            "expires_at": now + lifetime_seconds,
        }
        if task_id is not None:
            payload["task_id"] = task_id
            payload["v"] = 2
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        encoded = self._b64(raw)
        signature = self._b64(hmac.new(self._secret, encoded.encode("ascii"), hashlib.sha256).digest())
        return encoded + "." + signature

    def sign_delegation_grant(self, grant) -> str:
        """Sign a canonical delegation grant using this Runtime-owned authority.

        Domain separation prevents a delegation signature from being accepted
        as an ordinary capability-token signature.
        """
        from .agent_delegation_grant import AgentDelegationGrant
        if not isinstance(grant, AgentDelegationGrant):
            raise TypeError("grant must be an AgentDelegationGrant")
        raw = json.dumps(
            grant.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        encoded = self._b64(raw)
        message = b"BRAHMA_AGENT_DELEGATION_V1\\x00" + encoded.encode("ascii")
        signature = self._b64(hmac.new(self._secret, message, hashlib.sha256).digest())
        return encoded + "." + signature

    def verify_delegation_grant(self, token: str):
        """Verify and decode a signed delegation grant; reject non-canonical payloads."""
        from .agent_delegation_grant import AgentDelegationGrant, DelegationGrantError
        if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
            raise CapabilityError("Malformed Agent delegation grant")
        encoded, supplied = token.split(".", 1)
        message = b"BRAHMA_AGENT_DELEGATION_V1\\x00" + encoded.encode("ascii")
        expected = self._b64(hmac.new(self._secret, message, hashlib.sha256).digest())
        if not hmac.compare_digest(supplied, expected):
            raise CapabilityError("Agent delegation grant signature is invalid")
        try:
            raw = self._unb64(encoded)
            data = json.loads(raw)
            if not isinstance(data, dict) or data.get("v") != 1:
                raise ValueError("unsupported grant payload")
            canonical = json.dumps(
                data, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
            if not hmac.compare_digest(raw, canonical):
                raise ValueError("non-canonical grant payload")
            grant = AgentDelegationGrant(
                grant_id=data["grant_id"],
                parent_grant_id=data["parent_grant_id"],
                principal_id=data["principal_id"],
                parent_agent_id=data["parent_agent_id"],
                child_agent_id=data["child_agent_id"],
                task_id=data["task_id"],
                actions=tuple(data["actions"]),
                resources=tuple(data["resources"]),
                issued_at=data["issued_at"],
                expires_at=data["expires_at"],
                depth=data["depth"],
                can_delegate=data["can_delegate"],
                version=data["v"],
            )
        except (ValueError, TypeError, KeyError, json.JSONDecodeError, DelegationGrantError) as exc:
            raise CapabilityError("Agent delegation grant payload is invalid") from exc
        now = self._clock()
        if (isinstance(now, bool) or not isinstance(now, int)
                or grant.issued_at > now or grant.expires_at <= now
                or grant.expires_at - grant.issued_at > self._max_lifetime):
            raise CapabilityError("Agent delegation grant is expired or has invalid time bounds")
        return grant

    def verify(self, token: str, *, principal_id: str, agent_id: str,
               action: str, resource: str,
               task_id: str | None = None) -> AgentCapability:
        if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
            raise CapabilityError("Malformed Agent capability")
        encoded, supplied = token.split(".", 1)
        expected = self._b64(hmac.new(self._secret, encoded.encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(supplied, expected):
            raise CapabilityError("Agent capability signature is invalid")
        try:
            payload = json.loads(self._unb64(encoded))
            version = payload.get("v")
            expected_fields = {
                "v", "principal_id", "agent_id", "action", "resource", "issued_at", "expires_at"
            }
            if version == 2:
                expected_fields.add("task_id")
            if version not in (1, 2) or set(payload) != expected_fields:
                raise ValueError("unsupported payload")
            capability = AgentCapability(**{key: payload[key] for key in (
                "principal_id", "agent_id", "action", "resource", "issued_at", "expires_at"
            )}, task_id=payload.get("task_id"))
        except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
            raise CapabilityError("Agent capability payload is invalid") from exc
        if capability.task_id is not None and (
                not isinstance(capability.task_id, str)
                or not capability.task_id.strip()
                or capability.task_id != capability.task_id.strip()):
            raise CapabilityError("Agent capability task scope is invalid")
        if (payload.get("v") == 1 and capability.task_id is not None
                or payload.get("v") == 2 and capability.task_id is None):
            raise CapabilityError("Agent capability task scope version is invalid")
        now = self._clock()
        if (isinstance(now, bool) or not isinstance(now, int)
                or isinstance(capability.issued_at, bool) or not isinstance(capability.issued_at, int)
                or isinstance(capability.expires_at, bool) or not isinstance(capability.expires_at, int)
                or capability.issued_at > now or capability.expires_at <= now
                or capability.expires_at <= capability.issued_at
                or capability.expires_at - capability.issued_at > self._max_lifetime):
            raise CapabilityError("Agent capability is expired or has invalid time bounds")
        expected_scope = (principal_id, agent_id, action, resource)
        actual_scope = (capability.principal_id, capability.agent_id, capability.action, capability.resource)
        if actual_scope != expected_scope:
            raise CapabilityError("Agent capability scope does not match this operation")
        if capability.task_id != task_id:
            raise CapabilityError("Agent capability task scope does not match this operation")
        return capability
