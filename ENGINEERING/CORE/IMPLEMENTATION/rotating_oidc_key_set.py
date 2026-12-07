"""Thread-safe, deployment-managed OIDC verification key set with overlap rotation."""
from __future__ import annotations

import threading
from typing import Mapping


class RotatingOIDCKeySet:
    """Resolve only explicitly installed keys within their configured validity.

    Rotation is an atomic replacement of the configured key snapshot. Keep old
    and new keys simultaneously during a planned overlap; remove old keys only
    after all tokens signed by them have expired. No network/JWKS discovery is
    performed by this class.
    """

    def __init__(self, keys: Mapping[str, tuple[object, int, int]]) -> None:
        self._lock = threading.RLock()
        self._keys: dict[str, tuple[object, int, int]] = {}
        self.replace(keys)

    @staticmethod
    def _validate(keys):
        if not isinstance(keys, Mapping) or not keys:
            raise ValueError("At least one OIDC verification key is required")
        normalized = {}
        for key_id, entry in keys.items():
            if not isinstance(key_id, str) or not key_id.strip() or key_id != key_id.strip():
                raise ValueError("OIDC key IDs must be normalized non-empty strings")
            if not isinstance(entry, tuple) or len(entry) != 3:
                raise ValueError("Each key entry must be (public_key, not_before, not_after)")
            public_key, not_before, not_after = entry
            if public_key is None:
                raise ValueError("OIDC public key cannot be None")
            if any(isinstance(value, bool) or not isinstance(value, int) for value in (not_before, not_after)):
                raise ValueError("OIDC key validity bounds must be integer timestamps")
            if not_before < 0 or not_after <= not_before:
                raise ValueError("OIDC key validity interval is invalid")
            normalized[key_id] = (public_key, not_before, not_after)
        return normalized

    def replace(self, keys: Mapping[str, tuple[object, int, int]]) -> None:
        candidate = self._validate(keys)
        with self._lock:
            self._keys = candidate

    def resolve(self, key_id: str, now: int):
        with self._lock:
            entry = self._keys.get(key_id)
            if entry is None:
                return None
            public_key, not_before, not_after = entry
            if now < not_before or now >= not_after:
                return None
            return public_key

    def get(self, key_id: str, now: int):
        """Compatibility lookup; returns only keys valid at the supplied time."""
        return self.resolve(key_id, now)

    def key_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._keys))
