"""Strict data contract for bounded Parent–Child Agent delegation.

This module validates delegation structure and attenuation only. It does not
sign grants, authenticate Agent identities, persist revocation, account for
budgets, or authorize execution. Those operations must remain in the trusted
Runtime capability authority/service and Kernel SAEL boundary.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable


_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}$")
_FORBIDDEN_SCOPE = {"*", "**"}


class DelegationGrantError(PermissionError):
    """Raised when a delegation grant is malformed or widens authority."""


def _identifier(value: str, field: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise DelegationGrantError(f"{field} must be a canonical non-empty identifier")
    return value


def _scope(values: Iterable[str], field: str) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)):
        raise DelegationGrantError(f"{field} must be a collection of exact scopes")
    try:
        items = tuple(values)
    except TypeError as exc:
        raise DelegationGrantError(f"{field} must be iterable") from exc
    if not items:
        raise DelegationGrantError(f"{field} must not be empty")
    for item in items:
        _identifier(item, field)
        if item in _FORBIDDEN_SCOPE or any(ch in item for ch in "*?[]"):
            raise DelegationGrantError(f"{field} must use exact scopes, not patterns")
    if len(set(items)) != len(items):
        raise DelegationGrantError(f"{field} must not contain duplicates")
    return tuple(sorted(items))


@dataclass(frozen=True, slots=True)
class AgentDelegationGrant:
    """Versioned immutable description of one parent-to-child grant.

    A trusted signer must authenticate every field before this object can be
    treated as an authorization credential.
    """

    grant_id: str
    parent_grant_id: str | None
    principal_id: str
    parent_agent_id: str | None
    child_agent_id: str
    task_id: str
    actions: tuple[str, ...]
    resources: tuple[str, ...]
    issued_at: int
    expires_at: int
    depth: int
    can_delegate: bool
    version: int = 1

    def __post_init__(self) -> None:
        for field in ("grant_id", "principal_id", "child_agent_id", "task_id"):
            _identifier(getattr(self, field), field)
        if self.parent_grant_id is not None:
            _identifier(self.parent_grant_id, "parent_grant_id")
        if self.parent_agent_id is not None:
            _identifier(self.parent_agent_id, "parent_agent_id")
        object.__setattr__(self, "actions", _scope(self.actions, "actions"))
        object.__setattr__(self, "resources", _scope(self.resources, "resources"))
        if isinstance(self.version, bool) or self.version != 1:
            raise DelegationGrantError("unsupported delegation grant version")
        for field in ("issued_at", "expires_at", "depth"):
            value = getattr(self, field)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise DelegationGrantError(f"{field} must be a non-negative integer")
        if self.expires_at <= self.issued_at:
            raise DelegationGrantError("grant expiry must be later than issuance")
        if isinstance(self.can_delegate, bool) is False:
            raise DelegationGrantError("can_delegate must be boolean")
        if self.depth == 0:
            if self.parent_grant_id is not None or self.parent_agent_id is not None:
                raise DelegationGrantError("root grant cannot declare a parent")
        elif self.parent_grant_id is None or self.parent_agent_id is None:
            raise DelegationGrantError("child grant must declare its parent lineage")

    def to_dict(self) -> dict:
        """Return a canonical JSON-compatible representation."""
        return {
            "v": self.version,
            "grant_id": self.grant_id,
            "parent_grant_id": self.parent_grant_id,
            "principal_id": self.principal_id,
            "parent_agent_id": self.parent_agent_id,
            "child_agent_id": self.child_agent_id,
            "task_id": self.task_id,
            "actions": list(self.actions),
            "resources": list(self.resources),
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "depth": self.depth,
            "can_delegate": self.can_delegate,
        }


def validate_child_grant(
    parent: AgentDelegationGrant,
    child: AgentDelegationGrant,
    *,
    max_depth: int,
) -> None:
    """Validate exact parent lineage and strict permission/time attenuation.

    This is a pure structural check, not a cryptographic or live authorization
    decision. Call only after trusted Runtime code resolves and verifies the
    parent grant; independently verify the child signature before use.
    """
    if not isinstance(parent, AgentDelegationGrant) or not isinstance(child, AgentDelegationGrant):
        raise DelegationGrantError("parent and child must be validated grants")
    if isinstance(max_depth, bool) or not isinstance(max_depth, int) or max_depth < 0:
        raise ValueError("max_depth must be a non-negative integer")
    if not parent.can_delegate:
        raise DelegationGrantError("parent grant does not permit further delegation")
    if child.grant_id == parent.grant_id:
        raise DelegationGrantError("child grant must have a unique grant ID")
    if child.child_agent_id == parent.child_agent_id:
        raise DelegationGrantError("child Agent identity must differ from parent Agent")
    if child.parent_grant_id != parent.grant_id or child.parent_agent_id != parent.child_agent_id:
        raise DelegationGrantError("child grant parent lineage does not match")
    if child.principal_id != parent.principal_id or child.task_id != parent.task_id:
        raise DelegationGrantError("child grant Principal/task binding differs from parent")
    if child.depth != parent.depth + 1 or child.depth > max_depth:
        raise DelegationGrantError("delegation depth is invalid or exceeds configured maximum")
    if child.can_delegate and child.depth >= max_depth:
        raise DelegationGrantError("grant at maximum depth cannot delegate further")
    if not set(child.actions).issubset(parent.actions):
        raise DelegationGrantError("child actions exceed parent authority")
    if not set(child.resources).issubset(parent.resources):
        raise DelegationGrantError("child resources exceed parent authority")
    if child.issued_at < parent.issued_at or child.expires_at > parent.expires_at:
        raise DelegationGrantError("child grant lifetime exceeds parent grant")
