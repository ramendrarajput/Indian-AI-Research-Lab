"""Contract tests for the HTTPS TSA adapter."""
import base64
import json
import unittest
from unittest.mock import Mock

from ENGINEERING.CORE.IMPLEMENTATION.runtime_checkpoint_freshness import RuntimeCheckpointFreshnessVerifier
from ENGINEERING.CORE.IMPLEMENTATION.runtime_tsa_provider import HttpTimestampAttestationProvider


class FakeResponse:
    def __init__(self, body, content_type="application/json"):
        self.body = body
        self.headers = {"Content-Type": content_type}
    def __enter__(self):
        return self
    def __exit__(self, *_args):
        return False
    def read(self, size=-1):
        return self.body[:size]


class FakeCheckpoint:
    signature = b"checkpoint-signature"
    def canonical_bytes(self):
        return b"checkpoint-payload"


class TsaProviderTests(unittest.TestCase):
    def provider(self, opener):
        return HttpTimestampAttestationProvider(
            endpoint="https://tsa.example.test/v1/attest",
            authority_id="tsa-primary", opener=opener,
        )

    def test_https_is_required(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            HttpTimestampAttestationProvider(
                endpoint="http://tsa.example.test/attest",
                authority_id="tsa-primary",
            )

    def test_signed_response_contract_is_parsed_and_bound_to_request(self):
        captured = {}
        def opener(request, timeout):
            captured["request"] = json.loads(request.data)
            digest = captured["request"]["checkpoint_hash"]
            nonce = captured["request"]["nonce"]
            body = {
                "schema_version": 2, "authority_id": "tsa-primary",
                "checkpoint_hash": digest, "timestamp": 1800000000,
                "nonce": nonce, "policy_version": 1, "key_version": 3,
                "signature": base64.b64encode(b"s" * 64).decode("ascii"),
            }
            return FakeResponse(json.dumps(body).encode())
        attestation, signature = self.provider(opener)(FakeCheckpoint())
        self.assertEqual(attestation.checkpoint_hash, captured["request"]["checkpoint_hash"])
        self.assertEqual(attestation.nonce, captured["request"]["nonce"])
        self.assertEqual(attestation.key_version, 3)
        self.assertEqual(captured["request"]["schema_version"], 2)
        self.assertEqual(len(signature), 64)

    def test_wrong_nonce_is_rejected(self):
        def opener(request, timeout):
            body = {
                "schema_version": 2, "authority_id": "tsa-primary",
                "checkpoint_hash": "0" * 64, "timestamp": 1800000000,
                "nonce": "attacker-nonce", "policy_version": 1, "key_version": 1,
                "signature": base64.b64encode(b"s" * 64).decode("ascii"),
            }
            return FakeResponse(json.dumps(body).encode())
        with self.assertRaisesRegex(ValueError, "outstanding request"):
            self.provider(opener)(FakeCheckpoint())

    def test_oversized_response_is_rejected(self):
        def opener(request, timeout):
            return FakeResponse(b" " * 17000)
        with self.assertRaisesRegex(ValueError, "size limit"):
            self.provider(opener)(FakeCheckpoint())

    def test_non_json_response_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "application/json"):
            self.provider(lambda request, timeout: FakeResponse(b"{}", "text/plain"))(FakeCheckpoint())

    def test_transport_failure_fails_closed(self):
        def unavailable(request, timeout):
            raise TimeoutError("timeout")
        with self.assertRaisesRegex(ConnectionError, "request failed"):
            self.provider(unavailable)(FakeCheckpoint())


if __name__ == "__main__":
    unittest.main()
