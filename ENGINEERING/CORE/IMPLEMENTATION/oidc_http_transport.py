"""Bounded HTTPS JSON transport for trusted OIDC metadata and JWKS.

Uses the platform TLS trust store, rejects cross-origin redirects, bounds
response bytes and request duration, and applies a per-instance request floor.
The deployment must still supply hostname allow-list policy and monitor egress.
"""
from __future__ import annotations

import json
import ssl
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    HTTPSHandler,
    Request,
    build_opener,
)


class OIDCTransportError(RuntimeError):
    """Raised when trusted OIDC HTTP retrieval cannot complete safely."""


class _SameHostHTTPSRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old = urlsplit(req.full_url)
        new = urlsplit(newurl)
        if (
            new.scheme != "https"
            or not new.hostname
            or new.hostname.lower().rstrip(".") != (old.hostname or "").lower().rstrip(".")
            or new.port != old.port
            or new.username is not None
            or new.password is not None
            or new.fragment
        ):
            raise OIDCTransportError("Cross-origin or non-HTTPS redirect rejected")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class HTTPSJSONFetcher:
    """Callable JSON fetcher suitable for TrustedOIDCDiscovery / JWKS providers."""

    def __init__(
        self,
        *,
        allowed_hosts,
        timeout_seconds: float = 5.0,
        max_response_bytes: int = 1_048_576,
        min_request_interval_seconds: float = 0.1,
        opener=None,
        monotonic=time.monotonic,
        sleeper=time.sleep,
    ) -> None:
        try:
            host_items = tuple(allowed_hosts)
        except TypeError as exc:
            raise ValueError("allowed_hosts must be an iterable of host names") from exc
        hosts = frozenset(
            host.lower().rstrip(".") for host in host_items
            if isinstance(host, str) and host.strip()
        )
        if not hosts or len(hosts) != len(host_items):
            raise ValueError("allowed_hosts must contain non-empty host names")
        if timeout_seconds <= 0 or max_response_bytes < 1 or min_request_interval_seconds < 0:
            raise ValueError("HTTP transport limits are invalid")
        if not callable(monotonic) or not callable(sleeper):
            raise TypeError("monotonic and sleeper must be callable")
        self._hosts = hosts
        self._timeout = timeout_seconds
        self._max_bytes = max_response_bytes
        self._interval = min_request_interval_seconds
        self._monotonic = monotonic
        self._sleep = sleeper
        self._opener = opener or build_opener(
            HTTPSHandler(context=ssl.create_default_context()),
            _SameHostHTTPSRedirectHandler(),
        )
        self._lock = threading.Lock()
        self._last_request_at = None

    def _validate_url(self, url: str):
        parts = urlsplit(url) if isinstance(url, str) else None
        if (
            parts is None or parts.scheme != "https" or not parts.hostname
            or parts.username is not None or parts.password is not None
            or parts.fragment
            or parts.hostname.lower().rstrip(".") not in self._hosts
        ):
            raise OIDCTransportError("URL violates configured HTTPS host policy")
        return parts

    def __call__(self, url: str):
        self._validate_url(url)
        with self._lock:
            now = self._monotonic()
            if self._last_request_at is not None:
                delay = self._interval - (now - self._last_request_at)
                if delay > 0:
                    self._sleep(delay)
            self._last_request_at = self._monotonic()
            request = Request(
                url,
                headers={
                    "Accept": "application/json",
                    "User-Agent": "Project-BRAHMA-OIDC/1.0",
                },
                method="GET",
            )
            try:
                response = self._opener.open(request, timeout=self._timeout)
                with response:
                    final_url = response.geturl()
                    final_parts = self._validate_url(final_url)
                    if (
                        final_parts.hostname.lower().rstrip(".")
                        != urlsplit(url).hostname.lower().rstrip(".")
                        or final_parts.port != urlsplit(url).port
                    ):
                        raise OIDCTransportError("Final response origin does not match request")
                    status = getattr(response, "status", 200)
                    if status != 200:
                        raise OIDCTransportError("OIDC endpoint returned a non-success status")
                    content_type = response.headers.get("Content-Type", "")
                    media_type = content_type.split(";", 1)[0].strip().lower()
                    if media_type != "application/json" and not (
                        media_type.startswith("application/") and media_type.endswith("+json")
                    ):
                        raise OIDCTransportError("OIDC endpoint did not return JSON")
                    declared = response.headers.get("Content-Length")
                    if declared is not None:
                        try:
                            if int(declared) > self._max_bytes:
                                raise OIDCTransportError("OIDC response exceeds configured size limit")
                        except ValueError as exc:
                            raise OIDCTransportError("Invalid Content-Length") from exc
                    body = response.read(self._max_bytes + 1)
                    if len(body) > self._max_bytes:
                        raise OIDCTransportError("OIDC response exceeds configured size limit")
            except OIDCTransportError:
                raise
            except (HTTPError, URLError, TimeoutError, OSError) as exc:
                raise OIDCTransportError("OIDC HTTPS request failed") from exc
        try:
            return json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OIDCTransportError("OIDC endpoint returned invalid UTF-8 JSON") from exc
