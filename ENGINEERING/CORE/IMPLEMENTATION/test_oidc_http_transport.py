"""Tests for bounded OIDC HTTPS JSON transport."""
import io
import unittest

from ENGINEERING.CORE.IMPLEMENTATION.oidc_http_transport import (
    HTTPSJSONFetcher, OIDCTransportError, _SameHostHTTPSRedirectHandler,
)


class FakeResponse:
    def __init__(self, body=b'{"ok": true}', url="https://id.example/config", headers=None, status=200):
        self._body = body
        self._stream = io.BytesIO(body)
        self._url = url
        self.headers = headers or {"Content-Type": "application/json", "Content-Length": str(len(body))}
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def geturl(self):
        return self._url

    def read(self, size=-1):
        return self._stream.read(size)


class FakeOpener:
    def __init__(self, response=None):
        self.response = response or FakeResponse()
        self.calls = []

    def open(self, request, timeout):
        self.calls.append((request, timeout))
        return self.response


class HTTPSJSONFetcherTests(unittest.TestCase):
    def make_fetcher(self, response=None, **kwargs):
        self.opener = FakeOpener(response)
        return HTTPSJSONFetcher(
            allowed_hosts={"id.example"},
            opener=self.opener,
            monotonic=lambda: 10.0,
            sleeper=lambda delay: None,
            **kwargs,
        )

    def test_fetches_json_from_allowlisted_https_origin(self):
        fetcher = self.make_fetcher()
        self.assertEqual(fetcher("https://id.example/config"), {"ok": True})
        self.assertEqual(self.opener.calls[0][1], 5.0)

    def test_rejects_http_and_unapproved_hosts_before_request(self):
        fetcher = self.make_fetcher()
        for url in ("http://id.example/config", "https://evil.example/config"):
            with self.assertRaises(OIDCTransportError):
                fetcher(url)
        self.assertEqual(self.opener.calls, [])

    def test_rejects_oversized_content_length(self):
        response = FakeResponse(headers={"Content-Type": "application/json", "Content-Length": "100"})
        fetcher = self.make_fetcher(response, max_response_bytes=10)
        with self.assertRaises(OIDCTransportError):
            fetcher("https://id.example/config")

    def test_rejects_oversized_stream_without_content_length(self):
        response = FakeResponse(body=b"x" * 20, headers={"Content-Type": "application/json"})
        fetcher = self.make_fetcher(response, max_response_bytes=10)
        with self.assertRaises(OIDCTransportError):
            fetcher("https://id.example/config")

    def test_rejects_non_json_content_type(self):
        response = FakeResponse(headers={"Content-Type": "text/plain"})
        fetcher = self.make_fetcher(response)
        with self.assertRaises(OIDCTransportError):
            fetcher("https://id.example/config")

    def test_accepts_jwks_media_type(self):
        response = FakeResponse(headers={"Content-Type": "application/jwk-set+json"})
        fetcher = self.make_fetcher(response)
        self.assertEqual(fetcher("https://id.example/config"), {"ok": True})

    def test_rejects_invalid_json(self):
        fetcher = self.make_fetcher(FakeResponse(body=b"not-json"))
        with self.assertRaises(OIDCTransportError):
            fetcher("https://id.example/config")

    def test_rejects_cross_origin_redirect(self):
        handler = _SameHostHTTPSRedirectHandler()
        request = type("Request", (), {"full_url": "https://id.example/config"})()
        with self.assertRaises(OIDCTransportError):
            handler.redirect_request(request, None, 302, "Found", {}, "https://evil.example/config")

    def test_rejects_final_origin_mismatch(self):
        response = FakeResponse(url="https://evil.example/config")
        fetcher = self.make_fetcher(response)
        with self.assertRaises(OIDCTransportError):
            fetcher("https://id.example/config")


if __name__ == "__main__":
    unittest.main()
