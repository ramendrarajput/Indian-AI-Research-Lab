"""Tests for Ed25519-authenticated Agent message transport records."""
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.AGENTS.ORCHESTRATION.agent_message_envelope import AgentMessageEnvelope
from ENGINEERING.AGENTS.ORCHESTRATION.agent_message_auth import (
    sign_agent_message, verify_agent_message,
)


class AgentMessageAuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.private_key = Ed25519PrivateKey.generate()
        self.public_key = self.private_key.public_key()
        self.envelope = AgentMessageEnvelope.create(
            orchestration_id="orch-auth", task_id="analysis",
            sender_agent="researcher", recipient_agent="analyst",
            payload={"finding": "bounded-data"},
            provenance_task_ids=("research",),
        )
        self.trusted = {"researcher-key-v1": self.public_key}

    def _signed(self):
        return sign_agent_message(
            self.envelope, key_id="researcher-key-v1",
            signing_key=self.private_key,
        )

    def test_trusted_signature_round_trip(self):
        signed = self._signed()
        parsed = verify_agent_message(
            signed, trusted_keys=self.trusted, expected_recipient="analyst"
        )
        self.assertEqual(parsed.to_dict(), self.envelope.to_dict())

    def test_payload_tampering_is_rejected(self):
        signed = self._signed()
        signed["envelope"]["payload"]["finding"] = "tampered"
        with self.assertRaisesRegex(PermissionError, "signature"):
            verify_agent_message(signed, trusted_keys=self.trusted)

    def test_unknown_key_is_rejected(self):
        with self.assertRaisesRegex(PermissionError, "untrusted signing key"):
            verify_agent_message(
                self._signed(), trusted_keys={"other-key": self.public_key}
            )

    def test_wrong_recipient_is_rejected_after_signature_verification(self):
        with self.assertRaisesRegex(PermissionError, "recipient"):
            verify_agent_message(
                self._signed(), trusted_keys=self.trusted,
                expected_recipient="different-agent",
            )

    def test_signature_and_transport_schema_are_strict(self):
        signed = self._signed()
        signed["extra"] = "not-allowed"
        with self.assertRaises(ValueError):
            verify_agent_message(signed, trusted_keys=self.trusted)
        signed = self._signed()
        signed["signature"] = "not base64!"
        with self.assertRaisesRegex(PermissionError, "encoding"):
            verify_agent_message(signed, trusted_keys=self.trusted)

    def test_wrong_private_key_cannot_impersonate_registered_sender(self):
        other = Ed25519PrivateKey.generate()
        signed = sign_agent_message(
            self.envelope, key_id="researcher-key-v1", signing_key=other
        )
        with self.assertRaisesRegex(PermissionError, "signature"):
            verify_agent_message(signed, trusted_keys=self.trusted)


    def test_registered_key_verification_binds_sender_and_recipient(self):
        import tempfile
        from pathlib import Path
        from ENGINEERING.AGENTS.ORCHESTRATION.agent_key_registry import SQLiteAgentKeyRegistry
        from ENGINEERING.AGENTS.ORCHESTRATION.agent_message_auth import verify_registered_agent_message
        with tempfile.TemporaryDirectory() as directory:
            registry = SQLiteAgentKeyRegistry(database=Path(directory) / "keys.sqlite")
            registry.enroll(
                agent_id="researcher", key_id="researcher-key-v1",
                public_key=self.public_key,
            )
            signed = self._signed()
            parsed = verify_registered_agent_message(
                signed, key_registry=registry,
                expected_sender="researcher", expected_recipient="analyst",
            )
            self.assertEqual(parsed.sender_agent, "researcher")
            with self.assertRaisesRegex(PermissionError, "unknown|mismatched|revoked"):
                verify_registered_agent_message(
                    signed, key_registry=registry,
                    expected_sender="analyst", expected_recipient="analyst",
                )
            with self.assertRaisesRegex(PermissionError, "recipient"):
                verify_registered_agent_message(
                    signed, key_registry=registry,
                    expected_sender="researcher", expected_recipient="other",
                )

    def test_rotation_waits_for_in_flight_registered_message_verification(self):
        import tempfile
        import threading
        import time
        from pathlib import Path
        from unittest.mock import patch
        from ENGINEERING.AGENTS.ORCHESTRATION.agent_key_registry import SQLiteAgentKeyRegistry
        from ENGINEERING.AGENTS.ORCHESTRATION import agent_message_auth

        with tempfile.TemporaryDirectory() as directory:
            registry = SQLiteAgentKeyRegistry(database=Path(directory) / "keys.sqlite")
            registry.enroll(
                agent_id="researcher", key_id="researcher-key-v1",
                public_key=self.public_key,
            )
            signed = self._signed()
            verification_entered = threading.Event()
            allow_verification = threading.Event()
            verified = []
            rotation = []
            errors = []
            original_verify = agent_message_auth.verify_agent_message

            def paused_verify(*args, **kwargs):
                verification_entered.set()
                if not allow_verification.wait(timeout=5):
                    raise TimeoutError("test did not release verification")
                return original_verify(*args, **kwargs)

            def verify():
                try:
                    verified.append(agent_message_auth.verify_registered_agent_message(
                        signed, key_registry=registry,
                        expected_sender="researcher", expected_recipient="analyst",
                    ))
                except Exception as exc:
                    errors.append(exc)

            def rotate():
                try:
                    rotation.append(registry.rotate(
                        agent_id="researcher", old_key_id="researcher-key-v1",
                        new_key_id="researcher-key-v2",
                        new_public_key=Ed25519PrivateKey.generate().public_key(),
                    ))
                except Exception as exc:
                    errors.append(exc)

            with patch.object(agent_message_auth, "verify_agent_message", side_effect=paused_verify):
                verifier_thread = threading.Thread(target=verify)
                verifier_thread.start()
                self.assertTrue(verification_entered.wait(timeout=3))
                rotation_thread = threading.Thread(target=rotate)
                rotation_thread.start()
                time.sleep(0.15)
                self.assertTrue(
                    rotation_thread.is_alive(),
                    "rotation must wait for in-flight protected key verification",
                )
                allow_verification.set()
                verifier_thread.join(timeout=5)
                rotation_thread.join(timeout=5)

            self.assertFalse(verifier_thread.is_alive())
            self.assertFalse(rotation_thread.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual(len(verified), 1)
            self.assertEqual(rotation, [2])
            with self.assertRaisesRegex(PermissionError, "revoked"):
                agent_message_auth.verify_registered_agent_message(
                    signed, key_registry=registry,
                    expected_sender="researcher", expected_recipient="analyst",
                )

    def test_revoked_registered_key_is_rejected(self):
        import tempfile
        from pathlib import Path
        from ENGINEERING.AGENTS.ORCHESTRATION.agent_key_registry import SQLiteAgentKeyRegistry
        from ENGINEERING.AGENTS.ORCHESTRATION.agent_message_auth import verify_registered_agent_message
        with tempfile.TemporaryDirectory() as directory:
            registry = SQLiteAgentKeyRegistry(database=Path(directory) / "keys.sqlite")
            registry.enroll(
                agent_id="researcher", key_id="researcher-key-v1",
                public_key=self.public_key,
            )
            registry.revoke(agent_id="researcher", key_id="researcher-key-v1")
            with self.assertRaisesRegex(PermissionError, "revoked"):
                verify_registered_agent_message(
                    self._signed(), key_registry=registry,
                    expected_sender="researcher", expected_recipient="analyst",
                )


    def test_verified_registered_message_is_accepted_once_and_replay_rejected(self):
        import tempfile
        from pathlib import Path
        from ENGINEERING.AGENTS.ORCHESTRATION.agent_key_registry import SQLiteAgentKeyRegistry
        from ENGINEERING.AGENTS.ORCHESTRATION.agent_message_receipt_ledger import MessageReplayError, SQLiteMessageReceiptLedger
        from ENGINEERING.AGENTS.ORCHESTRATION.agent_message_auth import verify_and_accept_registered_agent_message
        with tempfile.TemporaryDirectory() as directory:
            registry = SQLiteAgentKeyRegistry(database=Path(directory) / "keys.sqlite")
            ledger = SQLiteMessageReceiptLedger(database=Path(directory) / "receipts.sqlite")
            registry.enroll(
                agent_id="researcher", key_id="researcher-key-v1",
                public_key=self.public_key,
            )
            signed = self._signed()
            accepted = verify_and_accept_registered_agent_message(
                signed, key_registry=registry, receipt_ledger=ledger,
                expected_sender="researcher", expected_recipient="analyst",
            )
            self.assertEqual(accepted.message_id, self.envelope.message_id)
            with self.assertRaises(MessageReplayError):
                verify_and_accept_registered_agent_message(
                    signed, key_registry=registry, receipt_ledger=ledger,
                    expected_sender="researcher", expected_recipient="analyst",
                )

    def test_invalid_signature_is_not_recorded_in_receipt_ledger(self):
        import tempfile
        from pathlib import Path
        from ENGINEERING.AGENTS.ORCHESTRATION.agent_key_registry import SQLiteAgentKeyRegistry
        from ENGINEERING.AGENTS.ORCHESTRATION.agent_message_receipt_ledger import SQLiteMessageReceiptLedger
        from ENGINEERING.AGENTS.ORCHESTRATION.agent_message_auth import verify_and_accept_registered_agent_message
        with tempfile.TemporaryDirectory() as directory:
            registry = SQLiteAgentKeyRegistry(database=Path(directory) / "keys.sqlite")
            ledger = SQLiteMessageReceiptLedger(database=Path(directory) / "receipts.sqlite")
            registry.enroll(
                agent_id="researcher", key_id="researcher-key-v1",
                public_key=self.public_key,
            )
            signed = self._signed()
            signed["envelope"]["payload"]["finding"] = "tampered"
            with self.assertRaises(PermissionError):
                verify_and_accept_registered_agent_message(
                    signed, key_registry=registry, receipt_ledger=ledger,
                    expected_sender="researcher", expected_recipient="analyst",
                )
            self.assertFalse(ledger.was_accepted(self.envelope.message_id))



if __name__ == "__main__":
    unittest.main()
