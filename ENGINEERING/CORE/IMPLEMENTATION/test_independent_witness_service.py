"""Tests for the independent recovery witness service core."""
import ast
import hashlib
import base64
import json
import multiprocessing
import os
import sqlite3
import socket
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import rsa, padding
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives import serialization
from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import (
    IndependentWitnessService, SQLiteExternalCheckpointStore, SignedExternalCheckpointStore, UnifiedAuditTrustVerifier, CrossDatabaseTrustSnapshot, SingleUsePrivilegedExecutionAuthorization, ExternalRecoveryEvidenceAdapter, RecoveryIPCAuthenticator, UnixRecoveryIPCServer,
    ProtectedRecoveryIPCHandler, Ed25519DualControlApprovalVerifier, SQLiteOperatorKeyLifecycleRegistry, AuthenticatedEd25519DualControlApprovalVerifier, OIDCOperatorIdentityApprovalVerifier, SQLiteOIDCSubjectBindingRegistry, SQLiteRecoveryAuthorizationPolicyRegistry, ZeroTrustRecoveryApprovalGateway, DualControlPolicyAdministrationGateway, _canonical, SecurityEventCorrelationLedger, SignedRecoverySecurityAuditReport,
)


class RecoveryBypassRepositoryAuditTests(unittest.TestCase):
    """Static guard against accidental production call-site bypasses.

    This is a repository hygiene/CI guard, not an OS isolation boundary.
    """
    def test_production_modules_do_not_call_or_retain_recovery_executor(self):
        root = Path(__file__).resolve().parents[3]
        service_path = root / "ENGINEERING/CORE/IMPLEMENTATION/independent_witness_service.py"
        violations = []
        for source_path in (root / "ENGINEERING").rglob("*.py"):
            if source_path.name.startswith("test_") or source_path == service_path:
                continue
            try:
                tree = ast.parse(source_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, SyntaxError) as error:
                violations.append((str(source_path.relative_to(root)), f"unparseable: {error}"))
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr in {
                    "execute_protected_recovery", "_restore_executor",
                }:
                    violations.append((str(source_path.relative_to(root)), node.attr))
                elif isinstance(node, ast.Name) and node.id in {
                    "restore_executor", "_restore_executor",
                }:
                    violations.append((str(source_path.relative_to(root)), node.id))
                elif isinstance(node, ast.keyword) and node.arg in {
                    "restore_executor", "executor",
                }:
                    # Only flag the privileged restore-specific keyword.
                    if node.arg == "restore_executor":
                        violations.append((str(source_path.relative_to(root)), node.arg))
        self.assertEqual(violations, [], "Recovery executor bypass candidates found")

    def test_recovery_orchestration_call_is_confined_to_typed_facade(self):
        root = Path(__file__).resolve().parents[3]
        service_path = root / "ENGINEERING/CORE/IMPLEMENTATION/independent_witness_service.py"
        tree = ast.parse(service_path.read_text(encoding="utf-8"))
        approved_calls = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "execute_protected_recovery":
                    approved_calls.append(node)
        self.assertEqual(len(approved_calls), 1)
        call = approved_calls[0]
        enclosing = [
            node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "execute"
            and node.lineno <= call.lineno <= node.end_lineno
        ]
        self.assertTrue(enclosing, "Protected recovery must be delegated by a typed facade method")

    def test_public_runtime_module_has_no_recovery_executor_dependency(self):
        root = Path(__file__).resolve().parents[3]
        runtime_path = root / "ENGINEERING/RUNTIME/runtime.py"
        source = runtime_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        forbidden = {"ProtectedRecoveryFacade", "execute_protected_recovery",
                     "restore_executor", "_restore_executor"}
        found = sorted({
            node.id for node in ast.walk(tree)
            if isinstance(node, ast.Name) and node.id in forbidden
        } | {
            node.attr for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and node.attr in forbidden
        })
        self.assertEqual(found, [], "Public Runtime must not hold privileged recovery capability")


class RecoveryIPCAuthenticatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.key = b"k" * 32
        self.auth = RecoveryIPCAuthenticator(
            database=Path(self.temp.name) / "ipc.sqlite",
            principal_keys={"trusted-recovery-client": self.key},
            max_age_seconds=30,
        )

    def tearDown(self):
        self.temp.cleanup()

    def _envelope(self, nonce="nonce-1", issued_at=100):
        return RecoveryIPCAuthenticator.sign_envelope(
            principal="trusted-recovery-client", key=self.key,
            issued_at=issued_at, nonce=nonce,
            payload={"authorization_id": "auth-1", "bundle_sha256": "a" * 64},
        )

    def test_valid_authenticated_ipc_envelope_is_accepted_once(self):
        result = self.auth.verify_and_consume(self._envelope(), now=110)
        self.assertEqual(result["principal"], "trusted-recovery-client")
        self.assertEqual(result["payload"]["authorization_id"], "auth-1")

    def test_ipc_nonce_replay_is_rejected(self):
        envelope = self._envelope()
        self.auth.verify_and_consume(envelope, now=110)
        with self.assertRaisesRegex(PermissionError, "replay"):
            self.auth.verify_and_consume(envelope, now=110)

    def test_ipc_tampering_is_rejected(self):
        envelope = self._envelope()
        envelope["payload"]["authorization_id"] = "attacker-auth"
        with self.assertRaisesRegex(PermissionError, "signature"):
            self.auth.verify_and_consume(envelope, now=110)

    def test_ipc_expired_and_future_requests_are_rejected(self):
        with self.assertRaisesRegex(PermissionError, "expired or future-dated"):
            self.auth.verify_and_consume(self._envelope("old", 60), now=100)
        with self.assertRaisesRegex(PermissionError, "expired or future-dated"):
            self.auth.verify_and_consume(self._envelope("future", 101), now=100)

    def test_ipc_restart_rejects_key_material_not_matching_persisted_version(self):
        self.auth.rotate_principal_key(
            principal="trusted-recovery-client", new_key=b"n" * 32,
        )
        with self.assertRaisesRegex(RuntimeError, "does not match"):
            RecoveryIPCAuthenticator(
                database=Path(self.temp.name) / "ipc.sqlite",
                principal_keys={"trusted-recovery-client": self.key},
                max_age_seconds=30,
            )

    def test_ipc_second_authenticator_rejects_request_after_other_process_rotates(self):
        peer = RecoveryIPCAuthenticator(
            database=Path(self.temp.name) / "ipc.sqlite",
            principal_keys={"trusted-recovery-client": self.key},
            max_age_seconds=30,
        )
        stale_envelope = self._envelope("cross-process-stale")
        self.auth.rotate_principal_key(
            principal="trusted-recovery-client", new_key=b"r" * 32,
        )
        with self.assertRaisesRegex(PermissionError, "stale or revoked"):
            peer.verify_and_consume(stale_envelope, now=110)

    def test_ipc_key_material_is_not_persisted_in_sqlite(self):
        replacement = b"secret-replacement-material-32bytes"
        self.auth.rotate_principal_key(
            principal="trusted-recovery-client", new_key=replacement,
        )
        with sqlite3.connect(Path(self.temp.name) / "ipc.sqlite") as db:
            rows = db.execute(
                "SELECT sql FROM sqlite_master WHERE type='table'"
            ).fetchall()
            table_data = db.execute(
                "SELECT * FROM recovery_ipc_principals"
            ).fetchall()
        serialized = repr(rows) + repr(table_data)
        self.assertNotIn(replacement.decode(), serialized)
        self.assertNotIn(self.key.decode(), serialized)

    def test_ipc_key_rotation_increments_version_and_accepts_new_key(self):
        new_key = b"n" * 32
        version = self.auth.rotate_principal_key(
            principal="trusted-recovery-client", new_key=new_key,
        )
        self.assertEqual(version, 2)
        envelope = RecoveryIPCAuthenticator.sign_envelope(
            principal="trusted-recovery-client", key=new_key,
            issued_at=110, nonce="after-rotation",
            payload={"authorization_id": "auth-2"},
        )
        result = self.auth.verify_and_consume(envelope, now=110)
        self.assertEqual(result["principal"], "trusted-recovery-client")
        self.assertEqual(self.auth.principal_key_status(
            principal="trusted-recovery-client",
        )["key_version"], 2)

    def test_ipc_key_rotation_rejects_old_key(self):
        old_envelope = self._envelope("before-rotation", 110)
        self.auth.rotate_principal_key(
            principal="trusted-recovery-client", new_key=b"n" * 32,
        )
        with self.assertRaisesRegex(PermissionError, "signature"):
            self.auth.verify_and_consume(old_envelope, now=110)

    def test_ipc_principal_revocation_survives_restart(self):
        self.auth.revoke_principal(principal="trusted-recovery-client")
        self.assertTrue(self.auth.principal_key_status(
            principal="trusted-recovery-client",
        )["revoked"])
        restarted = RecoveryIPCAuthenticator(
            database=Path(self.temp.name) / "ipc.sqlite",
            principal_keys={"trusted-recovery-client": self.key},
            max_age_seconds=30,
        )
        with self.assertRaisesRegex(PermissionError, "revoked"):
            restarted.verify_and_consume(self._envelope("after-revoke"), now=110)

    def test_ipc_key_audit_chain_verifies_registration_rotation_and_revocation(self):
        self.auth.rotate_principal_key(
            principal="trusted-recovery-client", new_key=b"z" * 32,
        )
        self.auth.revoke_principal(principal="trusted-recovery-client")
        result = self.auth.verify_key_audit_chain()
        self.assertTrue(result["valid"])
        self.assertEqual(result["verified_events"], 3)
        self.assertEqual(len(result["head_hash"]), 64)

    def test_ipc_key_audit_chain_detects_event_tampering(self):
        self.auth.rotate_principal_key(
            principal="trusted-recovery-client", new_key=b"z" * 32,
        )
        with sqlite3.connect(Path(self.temp.name) / "ipc.sqlite") as db:
            db.execute(
                "UPDATE recovery_ipc_audit_events SET event_type='REVOKED' WHERE sequence=1"
            )
        result = self.auth.verify_key_audit_chain()
        self.assertFalse(result["valid"])
        self.assertEqual(result["failed_sequence"], 1)

    def test_ipc_key_audit_chain_detects_deleted_middle_event(self):
        self.auth.rotate_principal_key(
            principal="trusted-recovery-client", new_key=b"z" * 32,
        )
        self.auth.revoke_principal(principal="trusted-recovery-client")
        with sqlite3.connect(Path(self.temp.name) / "ipc.sqlite") as db:
            db.execute("DELETE FROM recovery_ipc_audit_events WHERE sequence=2")
        result = self.auth.verify_key_audit_chain()
        self.assertFalse(result["valid"])

    def test_unknown_ipc_principal_is_rejected(self):
        envelope = self._envelope()
        envelope["principal"] = "untrusted-agent"
        with self.assertRaisesRegex(PermissionError, "identity or fields"):
            self.auth.verify_and_consume(envelope, now=110)


class ProtectedRecoveryIPCHandlerTests(unittest.TestCase):
    def setUp(self):
        self.payload = {
            "authorization_id": "auth-1",
            "bundle": {"checkpoint": {"sequence": 7}},
            "idempotency_key": "idem-1",
            "now": 110,
            "attestation": {"bundle_sha256": "a" * 64},
        }
        self.envelope = {"signed": "envelope"}

    def test_authenticated_ipc_is_converted_to_typed_facade_request(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import (
            ProtectedRecoveryIPCHandler, RecoveryExecutionRequest,
        )
        class Auth:
            def verify_and_consume(inner, envelope, *, now):
                self.assertEqual(envelope, self.envelope)
                self.assertEqual(now, 110)
                return {"principal": "trusted-runtime", "payload": self.payload}
        class Facade:
            def execute(inner, request):
                self.assertIs(type(request), RecoveryExecutionRequest)
                self.assertEqual(request.authorization_id, "auth-1")
                return {"state": "EXECUTED"}
        handler = ProtectedRecoveryIPCHandler(authenticator=Auth(), facade=Facade())
        result = handler.handle(self.envelope, now=110)
        self.assertEqual(result, {
            "status": "accepted", "principal": "trusted-runtime",
            "result": {"state": "EXECUTED"},
        })

    def test_ipc_handler_rejects_extra_payload_fields_before_facade(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import ProtectedRecoveryIPCHandler
        payload = dict(self.payload, restore_callable="attacker-controlled")
        class Auth:
            def verify_and_consume(inner, envelope, *, now):
                return {"principal": "trusted-runtime", "payload": payload}
        class Facade:
            def execute(inner, request):
                self.fail("facade must not be invoked for an invalid payload")
        handler = ProtectedRecoveryIPCHandler(authenticator=Auth(), facade=Facade())
        with self.assertRaisesRegex(PermissionError, "payload schema"):
            handler.handle(self.envelope, now=110)

    def test_ipc_handler_rejects_mismatched_request_clock(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import ProtectedRecoveryIPCHandler
        payload = dict(self.payload, now=109)
        class Auth:
            def verify_and_consume(inner, envelope, *, now):
                return {"principal": "trusted-runtime", "payload": payload}
        class Facade:
            def execute(inner, request):
                self.fail("facade must not be invoked for a mismatched clock")
        handler = ProtectedRecoveryIPCHandler(authenticator=Auth(), facade=Facade())
        with self.assertRaisesRegex(PermissionError, "clock"):
            handler.handle(self.envelope, now=110)


class UnixRecoveryIPCServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.socket_path = Path(self.temp.name) / "recovery.sock"

    def tearDown(self):
        self.temp.cleanup()

    def _round_trip(self, allowed_uids, payload=b'{"request":"ok"}\n', max_bytes=1024):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import UnixRecoveryIPCServer
        class Handler:
            def handle(inner, envelope, *, now):
                return {"status": "accepted", "echo": envelope, "now": now}
        server = UnixRecoveryIPCServer(
            socket_path=self.socket_path, request_handler=Handler(),
            allowed_uids=allowed_uids, max_request_bytes=max_bytes,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(2)
                client.connect(str(self.socket_path))
                client.sendall(payload)
                chunks = []
                while True:
                    chunk = client.recv(4096)
                    if not chunk or b"\n" in chunk:
                        chunks.append(chunk)
                        break
                    chunks.append(chunk)
                return json.loads(b"".join(chunks).split(b"\n", 1)[0])
        finally:
            server.shutdown()
            thread.join(timeout=2)
            server.server_close()

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and hasattr(socket, "AF_UNIX"),
                         "Linux Unix peer credentials are required")
    def test_unix_ipc_accepts_allowed_os_peer_uid(self):
        result = self._round_trip({os.getuid()})
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(result["echo"], {"request": "ok"})

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and hasattr(socket, "AF_UNIX"),
                         "Linux Unix peer credentials are required")
    def test_unix_ipc_rejects_unapproved_os_peer_uid(self):
        result = self._round_trip({os.getuid() + 1})
        self.assertEqual(result["status"], "rejected")
        self.assertIn("peer UID", result["error"])

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and hasattr(socket, "AF_UNIX"),
                         "Linux Unix peer credentials are required")
    def test_unix_ipc_rejects_oversized_frame(self):
        result = self._round_trip({os.getuid()}, payload=b"x" * 300 + b"\n", max_bytes=256)
        self.assertEqual(result["status"], "rejected")
        self.assertIn("too large", result["error"])

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and hasattr(socket, "AF_UNIX"),
                         "Linux Unix peer credentials are required")
    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and hasattr(socket, "AF_UNIX"),
                         "Linux Unix peer credentials are required")
    def test_unix_ipc_rejects_zero_client_timeout(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import UnixRecoveryIPCServer
        class Handler:
            def handle(self, envelope, *, now):
                return {}
        with self.assertRaisesRegex(ValueError, "client_timeout_seconds"):
            UnixRecoveryIPCServer(
                socket_path=self.socket_path, request_handler=Handler(),
                allowed_uids={os.getuid()}, client_timeout_seconds=0,
            )

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and hasattr(socket, "AF_UNIX"),
                         "Linux Unix peer credentials are required")
    def test_unix_ipc_rejects_invalid_client_limit(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import UnixRecoveryIPCServer
        class Handler:
            def handle(self, envelope, *, now):
                return {}
        with self.assertRaisesRegex(ValueError, "max_concurrent_clients"):
            UnixRecoveryIPCServer(
                socket_path=self.socket_path, request_handler=Handler(),
                allowed_uids={os.getuid()}, max_concurrent_clients=0,
            )

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and hasattr(socket, "AF_UNIX"),
                         "Linux Unix peer credentials are required")
    def test_unix_ipc_server_close_waits_for_inflight_handler(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import UnixRecoveryIPCServer
        entered = threading.Event()
        release = threading.Event()
        class Handler:
            def handle(inner, envelope, *, now):
                entered.set()
                release.wait(timeout=3)
                return {"status": "finished"}
        server = UnixRecoveryIPCServer(
            socket_path=self.socket_path, request_handler=Handler(),
            allowed_uids={os.getuid()},
        )
        serve_thread = threading.Thread(target=server.serve_forever, daemon=True)
        serve_thread.start()
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(3)
        client.connect(str(self.socket_path))
        client.sendall(b'{"request":"wait"}\n')
        self.assertTrue(entered.wait(timeout=2))
        server.shutdown()
        serve_thread.join(timeout=2)
        close_finished = threading.Event()
        close_thread = threading.Thread(
            target=lambda: (server.server_close(), close_finished.set()), daemon=True,
        )
        close_thread.start()
        self.assertFalse(close_finished.wait(timeout=0.1))
        release.set()
        self.assertTrue(close_finished.wait(timeout=2))
        close_thread.join(timeout=2)
        client.close()

    def test_unix_ipc_refuses_to_replace_regular_file(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import UnixRecoveryIPCServer
        self.socket_path.write_text("do not replace")
        class Handler:
            def handle(self, envelope, *, now):
                return {}
        with self.assertRaisesRegex(RuntimeError, "non-socket"):
            UnixRecoveryIPCServer(
                socket_path=self.socket_path, request_handler=Handler(),
                allowed_uids={os.getuid()},
            )
        self.assertEqual(self.socket_path.read_text(), "do not replace")


class _TwoProcessIPCProbeHandler:
    def handle(self, envelope, *, now):
        return {"status": "accepted", "operation": envelope.get("operation"), "handled_at": now}


def _run_two_process_ipc_probe(socket_path, allowed_uid, ready_queue, stop_event):
    server = UnixRecoveryIPCServer(
        socket_path=socket_path,
        request_handler=_TwoProcessIPCProbeHandler(),
        allowed_uids={allowed_uid},
        socket_mode=0o600,
        client_timeout_seconds=2,
    )
    serving = threading.Thread(target=server.serve_forever, daemon=False)
    serving.start()
    ready_queue.put("ready")
    try:
        stop_event.wait(8)
    finally:
        server.shutdown()
        serving.join(timeout=3)
        server.server_close()


class TwoProcessRecoveryIPCIntegrationTests(unittest.TestCase):
    def _exchange_with_service_process(self, allowed_uid):
        if not hasattr(socket, "AF_UNIX") or not hasattr(socket, "SO_PEERCRED"):
            self.skipTest("Linux Unix-domain SO_PEERCRED is required.")
        context = multiprocessing.get_context("fork")
        with tempfile.TemporaryDirectory() as temp:
            socket_path = str(Path(temp) / "recovery.sock")
            ready = context.Queue()
            stop = context.Event()
            process = context.Process(
                target=_run_two_process_ipc_probe,
                args=(socket_path, allowed_uid, ready, stop),
            )
            process.start()
            try:
                self.assertEqual(ready.get(timeout=5), "ready")
                client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                try:
                    client.settimeout(3)
                    client.connect(socket_path)
                    client.sendall(b'{"operation":"integration-probe"}\n')
                    response = b""
                    while not response.endswith(b"\n"):
                        chunk = client.recv(4096)
                        if not chunk:
                            break
                        response += chunk
                finally:
                    client.close()
                return json.loads(response.decode("utf-8"))
            finally:
                stop.set()
                process.join(timeout=5)
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=2)
                self.assertEqual(process.exitcode, 0)

    def test_authorized_runtime_process_reaches_recovery_ipc_handler(self):
        response = self._exchange_with_service_process(os.getuid())
        self.assertEqual(response["status"], "accepted")
        self.assertEqual(response["operation"], "integration-probe")

    def test_unlisted_peer_uid_is_rejected_before_handler_dispatch(self):
        response = self._exchange_with_service_process(os.getuid() + 1)
        self.assertEqual(response["status"], "rejected")
        self.assertEqual(response["error"], "peer UID is not authorized")


class _RecordingRecoveryFacade:
    def execute(self, request):
        return {
            "authorization_id": request.authorization_id,
            "idempotency_key": request.idempotency_key,
            "execution": "simulated-facade-dispatch",
        }


def _run_authenticated_recovery_ipc_service(socket_path, database, key, ready, stop):
    authenticator = RecoveryIPCAuthenticator(
        database=database,
        principal_keys={"trusted-runtime": key},
        max_age_seconds=30,
    )
    handler = ProtectedRecoveryIPCHandler(
        authenticator=authenticator,
        facade=_RecordingRecoveryFacade(),
    )
    server = UnixRecoveryIPCServer(
        socket_path=socket_path,
        request_handler=handler,
        allowed_uids={os.getuid()},
        socket_mode=0o600,
        client_timeout_seconds=2,
        clock=lambda: 100,
    )
    serving = threading.Thread(target=server.serve_forever, daemon=False)
    serving.start()
    ready.put("ready")
    try:
        stop.wait(8)
    finally:
        server.shutdown()
        serving.join(timeout=3)
        server.server_close()


class AuthenticatedTwoProcessRecoveryIPCIntegrationTests(unittest.TestCase):
    KEY = b"two-process-integration-key-material-32"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = str(Path(self.temp.name) / "recovery-ipc.sqlite")
        self.authenticator = RecoveryIPCAuthenticator(
            database=self.database,
            principal_keys={"trusted-runtime": self.KEY},
            max_age_seconds=30,
        )
        self.payload = {
            "authorization_id": "integration-auth-1",
            "bundle": {"checkpoint": {"sequence": 7}},
            "idempotency_key": "integration-idempotency-1",
            "now": 100,
            "attestation": {"bundle_sha256": "a" * 64},
        }

    def tearDown(self):
        self.temp.cleanup()

    def _start_service(self):
        if not hasattr(socket, "SO_PEERCRED"):
            self.skipTest("Linux SO_PEERCRED is required.")
        context = multiprocessing.get_context("fork")
        socket_path = str(Path(self.temp.name) / "authenticated-recovery.sock")
        ready, stop = context.Queue(), context.Event()
        process = context.Process(
            target=_run_authenticated_recovery_ipc_service,
            args=(socket_path, self.database, self.KEY, ready, stop),
        )
        process.start()
        self.assertEqual(ready.get(timeout=5), "ready")
        return process, stop, socket_path

    @staticmethod
    def _send(socket_path, envelope):
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            client.settimeout(3)
            client.connect(socket_path)
            client.sendall(json.dumps(envelope, separators=(",", ":")).encode() + b"\n")
            response = b""
            while not response.endswith(b"\n"):
                chunk = client.recv(4096)
                if not chunk:
                    break
                response += chunk
            return json.loads(response.decode())
        finally:
            client.close()

    def _envelope(self, nonce):
        return RecoveryIPCAuthenticator.sign_envelope(
            principal="trusted-runtime", key=self.KEY,
            issued_at=100, nonce=nonce, payload=self.payload,
        )

    def test_hmac_authenticated_request_crosses_process_boundary_and_replay_is_blocked(self):
        process, stop, socket_path = self._start_service()
        try:
            envelope = self._envelope("single-use-nonce")
            accepted = self._send(socket_path, envelope)
            self.assertEqual(accepted["status"], "accepted")
            self.assertEqual(accepted["principal"], "trusted-runtime")
            self.assertEqual(
                accepted["result"]["execution"], "simulated-facade-dispatch",
            )
            self.assertEqual(
                accepted["result"]["authorization_id"], "integration-auth-1",
            )
            replay = self._send(socket_path, envelope)
            self.assertEqual(replay["status"], "rejected")
            self.assertIn("replay", replay["error"])
        finally:
            stop.set()
            process.join(timeout=5)
            if process.is_alive():
                process.terminate()
                process.join(timeout=2)
            self.assertEqual(process.exitcode, 0)

    def test_tampered_hmac_request_is_rejected_before_facade_dispatch(self):
        process, stop, socket_path = self._start_service()
        try:
            envelope = self._envelope("tamper-nonce")
            envelope["payload"]["authorization_id"] = "attacker-modified"
            rejected = self._send(socket_path, envelope)
            self.assertEqual(rejected["status"], "rejected")
            self.assertIn("signature", rejected["error"])
        finally:
            stop.set()
            process.join(timeout=5)
            if process.is_alive():
                process.terminate()
                process.join(timeout=2)
            self.assertEqual(process.exitcode, 0)


class RecoveryServiceDaemonTests(unittest.TestCase):
    def test_factory_spec_requires_module_and_callable(self):
        from ENGINEERING.CORE.IMPLEMENTATION.recovery_service_daemon import load_handler_factory
        for invalid in ("", "not-a-path", ":factory", "module:", "bad-name:factory"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                load_handler_factory(invalid)

    def test_factory_spec_requires_resolvable_callable(self):
        from ENGINEERING.CORE.IMPLEMENTATION.recovery_service_daemon import load_handler_factory
        with self.assertRaises(TypeError):
            load_handler_factory("json:missing_recovery_factory")

    def test_daemon_requires_explicit_socket_factory_and_peer_uid_configuration(self):
        from ENGINEERING.CORE.IMPLEMENTATION.recovery_service_daemon import create_server_from_environment
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "BRAHMA_RECOVERY_SOCKET"):
                create_server_from_environment()

    def test_daemon_builds_private_uid_restricted_socket_from_configuration(self):
        from ENGINEERING.CORE.IMPLEMENTATION.recovery_service_daemon import create_server_from_environment
        class Handler:
            def reconcile_on_startup(self, *, now):
                self.reconciled_at = now
                return {"quarantined_count": 0, "executions": []}
            def handle(self, envelope, *, now):
                return {"status": "accepted"}
        with tempfile.TemporaryDirectory() as temp:
            socket_path = str(Path(temp) / "private" / "recovery.sock")
            env = {
                "BRAHMA_RECOVERY_SOCKET": socket_path,
                "BRAHMA_RECOVERY_FACTORY": "trusted.factory:build_handler",
                "BRAHMA_RECOVERY_ALLOWED_UIDS": f"{os.getuid()}",
                "BRAHMA_RECOVERY_MAX_REQUEST_BYTES": "4096",
                "BRAHMA_RECOVERY_CLIENT_TIMEOUT": "2.5",
                "BRAHMA_RECOVERY_MAX_CLIENTS": "3",
                "BRAHMA_RECOVERY_SOCKET_MODE": "0660",
            }
            with patch.dict(os.environ, env, clear=True):
                server = create_server_from_environment(
                    factory_loader=lambda spec: (lambda: Handler()),
                )
            try:
                self.assertEqual(server._allowed_uids, frozenset({os.getuid()}))
                self.assertEqual(server._max_request_bytes, 4096)
                self.assertEqual(server._client_timeout_seconds, 2.5)
                self.assertEqual(server._client_slots._initial_value, 3)
                self.assertEqual(Path(socket_path).stat().st_mode & 0o777, 0o660)
            finally:
                server.server_close()

    def test_daemon_fails_closed_when_handler_lacks_startup_reconciliation(self):
        from ENGINEERING.CORE.IMPLEMENTATION.recovery_service_daemon import create_server_from_environment
        env = {
            "BRAHMA_RECOVERY_SOCKET": "/tmp/should-not-open.sock",
            "BRAHMA_RECOVERY_FACTORY": "trusted.factory:build_handler",
            "BRAHMA_RECOVERY_ALLOWED_UIDS": str(os.getuid()),
        }
        class HandlerWithoutReconciliation:
            def handle(self, envelope, *, now):
                return {"status": "accepted"}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(RuntimeError, "mandatory startup reconciliation"):
                create_server_from_environment(
                    factory_loader=lambda spec: lambda: HandlerWithoutReconciliation(),
                )

    def test_daemon_runs_startup_reconciliation_before_socket_creation(self):
        from ENGINEERING.CORE.IMPLEMENTATION.recovery_service_daemon import create_server_from_environment
        env = {
            "BRAHMA_RECOVERY_SOCKET": "/tmp/should-not-open.sock",
            "BRAHMA_RECOVERY_FACTORY": "trusted.factory:build_handler",
            "BRAHMA_RECOVERY_ALLOWED_UIDS": str(os.getuid()),
        }
        calls = []
        class Handler:
            def reconcile_on_startup(self, *, now):
                calls.append(("reconcile", now))
                return {"quarantined_count": 0, "executions": []}
            def handle(self, envelope, *, now):
                return {"status": "accepted"}
        with patch.dict(os.environ, env, clear=True):
            server = create_server_from_environment(factory_loader=lambda spec: lambda: Handler())
        try:
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], "reconcile")
        finally:
            server.server_close()

    def test_daemon_rejects_invalid_peer_uid_configuration(self):
        from ENGINEERING.CORE.IMPLEMENTATION.recovery_service_daemon import create_server_from_environment
        env = {
            "BRAHMA_RECOVERY_SOCKET": "/tmp/not-created.sock",
            "BRAHMA_RECOVERY_FACTORY": "trusted.factory:build_handler",
            "BRAHMA_RECOVERY_ALLOWED_UIDS": "-1",
        }
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, "non-negative"):
                create_server_from_environment(factory_loader=lambda spec: lambda: object())


    def test_daemon_rejects_unsupported_socket_permissions(self):
        from ENGINEERING.CORE.IMPLEMENTATION.recovery_service_daemon import create_server_from_environment
        env = {
            "BRAHMA_RECOVERY_SOCKET": "/tmp/should-not-be-created.sock",
            "BRAHMA_RECOVERY_FACTORY": "trusted.factory:build_handler",
            "BRAHMA_RECOVERY_ALLOWED_UIDS": str(os.getuid()),
            "BRAHMA_RECOVERY_SOCKET_MODE": "0666",
        }
        class Handler:
            def reconcile_on_startup(self, *, now):
                return {"quarantined_count": 0, "executions": []}
            def handle(self, envelope, *, now):
                return {"status": "accepted"}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, "socket_mode"):
                create_server_from_environment(factory_loader=lambda spec: lambda: Handler())

    def test_daemon_rejects_empty_allowed_uid_list(self):
        from ENGINEERING.CORE.IMPLEMENTATION.recovery_service_daemon import create_server_from_environment
        env = {
            "BRAHMA_RECOVERY_SOCKET": "/tmp/should-not-be-created.sock",
            "BRAHMA_RECOVERY_FACTORY": "trusted.factory:build_handler",
            "BRAHMA_RECOVERY_ALLOWED_UIDS": "",
        }
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(RuntimeError, "BRAHMA_RECOVERY_ALLOWED_UIDS"):
                create_server_from_environment(factory_loader=lambda spec: lambda: object())


class IndependentWitnessServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.key = Ed25519PrivateKey.generate()
        self.service = IndependentWitnessService(
            database=Path(self.temp.name) / "witness.sqlite",
            key_id="witness-key-v1", signing_key=self.key,
            challenge_ttl_seconds=30,
        )
        self.bundle = {"checkpoint": {"sequence": 4, "current_root_sha256": "a" * 64}}

    def tearDown(self):
        self.temp.cleanup()

    def test_issues_nonce_and_signs_bundle_attestation(self):
        challenge = self.service.issue_challenge(now=100)
        record = self.service.attest_bundle(
            bundle=self.bundle, nonce=challenge["nonce"], now=110,
        )
        payload = {key: record[key] for key in (
            "schema_version", "bundle_sha256", "sequence", "witnessed_at", "nonce",
            "key_id", "key_version",
        )}
        self.key.public_key().verify(
            base64.b64decode(record["signature"]),
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode(),
        )
        self.assertEqual(record["sequence"], 4)
        self.assertEqual(record["key_id"], "witness-key-v1")

    def test_rejects_replayed_challenge(self):
        challenge = self.service.issue_challenge(now=100)
        self.service.attest_bundle(bundle=self.bundle, nonce=challenge["nonce"], now=101)
        with self.assertRaisesRegex(ValueError, "already been consumed"):
            self.service.attest_bundle(bundle=self.bundle, nonce=challenge["nonce"], now=102)

    def test_rejects_expired_challenge(self):
        challenge = self.service.issue_challenge(now=100)
        with self.assertRaisesRegex(ValueError, "expired"):
            self.service.attest_bundle(bundle=self.bundle, nonce=challenge["nonce"], now=131)

    def test_rejects_unknown_challenge(self):
        with self.assertRaisesRegex(ValueError, "unknown"):
            self.service.attest_bundle(bundle=self.bundle, nonce="not-issued", now=101)

    def test_rejects_sequence_rollback(self):
        first = self.service.issue_challenge(now=100)
        self.service.attest_bundle(bundle=self.bundle, nonce=first["nonce"], now=101)
        older = {"checkpoint": {"sequence": 3}}
        second = self.service.issue_challenge(now=102)
        with self.assertRaisesRegex(ValueError, "rollback"):
            self.service.attest_bundle(bundle=older, nonce=second["nonce"], now=103)

    def test_concurrent_duplicate_consumption_is_serialized(self):
        challenge = self.service.issue_challenge(now=100)
        self.service.attest_bundle(bundle=self.bundle, nonce=challenge["nonce"], now=101)
        with self.assertRaisesRegex(ValueError, "already been consumed"):
            self.service.attest_bundle(bundle=self.bundle, nonce=challenge["nonce"], now=102)


    def test_rejects_same_sequence_with_different_bundle(self):
        first = self.service.issue_challenge(now=100)
        self.service.attest_bundle(bundle=self.bundle, nonce=first["nonce"], now=101)
        conflicting = {"checkpoint": {"sequence": 4, "current_root_sha256": "b" * 64}}
        second = self.service.issue_challenge(now=102)
        with self.assertRaisesRegex(ValueError, "equivocation"):
            self.service.attest_bundle(bundle=conflicting, nonce=second["nonce"], now=103)

    def test_rejects_witness_timestamp_rollback(self):
        first = self.service.issue_challenge(now=100)
        self.service.attest_bundle(bundle=self.bundle, nonce=first["nonce"], now=110)
        # The challenge must be issued at or before the attempted attestation
        # time; issue it at 109 to reach the persisted witness-time rollback gate.
        second = self.service.issue_challenge(now=109)
        with self.assertRaisesRegex(ValueError, "timestamp rollback"):
            self.service.attest_bundle(bundle=self.bundle, nonce=second["nonce"], now=109)

    def test_rejects_lower_sequence_checkpoint(self):
        first = self.service.issue_challenge(now=100)
        self.service.attest_bundle(bundle=self.bundle, nonce=first["nonce"], now=101)
        older = {"checkpoint": {"sequence": 3, "current_root_sha256": "c" * 64}}
        second = self.service.issue_challenge(now=102)
        with self.assertRaisesRegex(ValueError, "sequence rollback"):
            self.service.attest_bundle(bundle=older, nonce=second["nonce"], now=103)


    def test_registered_witness_key_is_required_to_match_signer(self):
        class Registry:
            def resolve_public_key(self, *, key_id, now=None):
                self.last_lookup = (key_id, now)
                return self.key
        registry = Registry()
        registry.key = self.service.public_key_bytes()
        service = IndependentWitnessService(
            database=Path(self.temp.name) / "registered.sqlite",
            key_id="witness-key-v2", signing_key=self.key,
            key_version=2, key_registry=registry,
        )
        challenge = service.issue_challenge(now=200)
        record = service.attest_bundle(bundle=self.bundle, nonce=challenge["nonce"], now=201)
        self.assertEqual(record["key_version"], 2)
        self.assertEqual(registry.last_lookup, ("witness-key-v2", 201))

    def test_registered_witness_key_mismatch_fails_closed(self):
        class Registry:
            def resolve_public_key(self, *, key_id, now=None):
                return b"x" * 32
        service = IndependentWitnessService(
            database=Path(self.temp.name) / "mismatch.sqlite",
            key_id="witness-key-v2", signing_key=self.key,
            key_version=2, key_registry=Registry(),
        )
        challenge = service.issue_challenge(now=200)
        with self.assertRaisesRegex(ValueError, "does not match"):
            service.attest_bundle(bundle=self.bundle, nonce=challenge["nonce"], now=201)

    def test_rejects_invalid_witness_key_version(self):
        with self.assertRaisesRegex(ValueError, "positive integer"):
            IndependentWitnessService(
                database=Path(self.temp.name) / "invalid.sqlite",
                key_id="witness-key-v1", signing_key=self.key, key_version=0,
            )


    def test_historical_attestation_verification_uses_key_version(self):
        class Registry:
            def verify_checkpoint_signature(self, **kwargs):
                self.kwargs = kwargs
                self.public_key.verify(kwargs["signature"], kwargs["payload"])
        registry = Registry()
        registry.public_key = self.key.public_key()
        challenge = self.service.issue_challenge(now=100)
        attestation = self.service.attest_bundle(
            bundle=self.bundle, nonce=challenge["nonce"], now=110,
        )
        IndependentWitnessService.verify_attestation(
            attestation=attestation, key_registry=registry,
        )
        self.assertEqual(registry.kwargs["key_id"], "witness-key-v1")
        self.assertEqual(registry.kwargs["version"], 1)
        self.assertEqual(registry.kwargs["signed_at"], 110)

    def test_attestation_key_version_tampering_is_detected(self):
        class Registry:
            def verify_checkpoint_signature(self, **kwargs):
                raise ValueError("signature mismatch")
        challenge = self.service.issue_challenge(now=100)
        attestation = self.service.attest_bundle(
            bundle=self.bundle, nonce=challenge["nonce"], now=110,
        )
        attestation["key_version"] = 2
        with self.assertRaisesRegex(ValueError, "signature mismatch"):
            IndependentWitnessService.verify_attestation(
                attestation=attestation, key_registry=Registry(),
            )


    def test_dual_control_accepts_two_distinct_valid_authorities(self):
        bundle = self.bundle
        digest = __import__("hashlib").sha256(
            json.dumps(bundle, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        authorization = {"expires_at": 500, "approvals": [
            {"authority_id": "security", "bundle_sha256": digest, "sequence": 4,
             "approved_at": 200, "expires_at": 500, "signature": "sig-a"},
            {"authority_id": "recovery", "bundle_sha256": digest, "sequence": 4,
             "approved_at": 201, "expires_at": 500, "signature": "sig-b"},
        ]}
        result = IndependentWitnessService.verify_dual_control_recovery_authorization(
            authorization=authorization, bundle=bundle,
            approval_verifier=lambda approval: approval["signature"] in {"sig-a", "sig-b"},
            now=250,
        )
        self.assertTrue(result["authorized"])
        self.assertEqual(result["authorities"], ["recovery", "security"])

    def test_dual_control_rejects_duplicate_authority(self):
        bundle = self.bundle
        digest = __import__("hashlib").sha256(
            json.dumps(bundle, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        approval = {"authority_id": "same", "bundle_sha256": digest, "sequence": 4,
                    "approved_at": 200, "expires_at": 500, "signature": "sig"}
        with self.assertRaisesRegex(ValueError, "distinct authorities"):
            IndependentWitnessService.verify_dual_control_recovery_authorization(
                authorization={"expires_at": 500, "approvals": [approval, dict(approval)]},
                bundle=bundle, approval_verifier=lambda item: True, now=250,
            )

    def test_dual_control_rejects_approval_for_different_bundle(self):
        approval = {"authority_id": "security", "bundle_sha256": "f" * 64,
                    "sequence": 4, "approved_at": 200, "expires_at": 500, "signature": "sig"}
        second = dict(approval, authority_id="recovery")
        with self.assertRaisesRegex(ValueError, "does not bind"):
            IndependentWitnessService.verify_dual_control_recovery_authorization(
                authorization={"expires_at": 500, "approvals": [approval, second]},
                bundle=self.bundle, approval_verifier=lambda item: True, now=250,
            )

    def test_dual_control_rejects_expired_authorization(self):
        bundle = self.bundle
        digest = __import__("hashlib").sha256(
            json.dumps(bundle, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        approvals = [{"authority_id": name, "bundle_sha256": digest, "sequence": 4,
                      "approved_at": 200, "expires_at": 220, "signature": "sig"}
                     for name in ("security", "recovery")]
        with self.assertRaisesRegex(ValueError, "expired"):
            IndependentWitnessService.verify_dual_control_recovery_authorization(
                authorization={"expires_at": 220, "approvals": approvals},
                bundle=bundle, approval_verifier=lambda item: True, now=250,
            )

    def test_dual_control_fails_closed_on_invalid_signature(self):
        bundle = self.bundle
        digest = __import__("hashlib").sha256(
            json.dumps(bundle, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        approvals = [{"authority_id": name, "bundle_sha256": digest, "sequence": 4,
                      "approved_at": 200, "expires_at": 500, "signature": "bad"}
                     for name in ("security", "recovery")]
        with self.assertRaisesRegex(ValueError, "signature is invalid"):
            IndependentWitnessService.verify_dual_control_recovery_authorization(
                authorization={"expires_at": 500, "approvals": approvals},
                bundle=bundle, approval_verifier=lambda item: False, now=250,
            )


    def test_dual_control_authorization_is_consumed_exactly_once(self):
        import hashlib
        digest = hashlib.sha256(json.dumps(
            self.bundle, sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()
        authorization = {"authorization_id": "recovery-req-001", "expires_at": 500,
            "approvals": [
                {"authority_id": "security", "bundle_sha256": digest, "sequence": 4,
                 "approved_at": 200, "expires_at": 500, "signature": "sig-a"},
                {"authority_id": "recovery", "bundle_sha256": digest, "sequence": 4,
                 "approved_at": 201, "expires_at": 500, "signature": "sig-b"},
            ]}
        verifier = lambda approval: approval["signature"] in {"sig-a", "sig-b"}
        result = self.service.consume_dual_control_recovery_authorization(
            authorization=authorization, bundle=self.bundle,
            approval_verifier=verifier, now=250,
        )
        self.assertTrue(result["consumed"])
        with self.assertRaisesRegex(PermissionError, "already been consumed"):
            self.service.consume_dual_control_recovery_authorization(
                authorization=authorization, bundle=self.bundle,
                approval_verifier=verifier, now=251,
            )

    def test_dual_control_approval_set_cannot_be_replayed_with_new_authorization_id(self):
        import hashlib
        digest = hashlib.sha256(json.dumps(
            self.bundle, sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()
        approvals = [
            {"authority_id": "security", "bundle_sha256": digest, "sequence": 4,
             "approved_at": 200, "expires_at": 500, "signature": "sig-a"},
            {"authority_id": "recovery", "bundle_sha256": digest, "sequence": 4,
             "approved_at": 201, "expires_at": 500, "signature": "sig-b"},
        ]
        verifier = lambda approval: approval["signature"] in {"sig-a", "sig-b"}
        self.service.consume_dual_control_recovery_authorization(
            authorization={"authorization_id": "recovery-replay-a",
                           "expires_at": 500, "approvals": approvals},
            bundle=self.bundle, approval_verifier=verifier, now=250,
        )
        # Reordering must not create a new approval-set identity.
        with self.assertRaisesRegex(PermissionError, "approval set"):
            self.service.consume_dual_control_recovery_authorization(
                authorization={"authorization_id": "recovery-replay-b",
                               "expires_at": 500, "approvals": list(reversed(approvals))},
                bundle=self.bundle, approval_verifier=verifier, now=251,
            )

    def test_dual_control_rejects_boolean_approval_timestamp(self):
        digest = __import__("hashlib").sha256(json.dumps(
            self.bundle, sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()
        approvals = [
            {"authority_id": "security", "bundle_sha256": digest, "sequence": 4,
             "approved_at": True, "expires_at": 500, "signature": "sig-a"},
            {"authority_id": "recovery", "bundle_sha256": digest, "sequence": 4,
             "approved_at": 201, "expires_at": 500, "signature": "sig-b"},
        ]
        with self.assertRaisesRegex(ValueError, "timestamp is invalid"):
            IndependentWitnessService.verify_dual_control_recovery_authorization(
                authorization={"expires_at": 500, "approvals": approvals},
                bundle=self.bundle, approval_verifier=lambda _approval: True, now=250,
            )

    def test_consumption_rejects_same_authorization_id_for_other_bundle(self):
        import hashlib
        digest = hashlib.sha256(json.dumps(
            self.bundle, sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()
        authorization = {"authorization_id": "recovery-req-002", "expires_at": 500,
            "approvals": [
                {"authority_id": "security", "bundle_sha256": digest, "sequence": 4,
                 "approved_at": 200, "expires_at": 500, "signature": "sig"},
                {"authority_id": "recovery", "bundle_sha256": digest, "sequence": 4,
                 "approved_at": 200, "expires_at": 500, "signature": "sig"},
            ]}
        verifier = lambda approval: True
        self.service.consume_dual_control_recovery_authorization(
            authorization=authorization, bundle=self.bundle,
            approval_verifier=verifier, now=250,
        )
        other = {"checkpoint": {"sequence": 5, "current_root_sha256": "b" * 64}}
        with self.assertRaisesRegex(ValueError, "does not bind"):
            self.service.consume_dual_control_recovery_authorization(
                authorization=authorization, bundle=other,
                approval_verifier=verifier, now=251,
            )


    def test_consumed_recovery_authorization_is_recorded_in_hash_chain(self):
        import hashlib
        digest = hashlib.sha256(json.dumps(
            self.bundle, sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()
        authorization = {"authorization_id": "audit-chain-001", "expires_at": 500,
            "approvals": [
                {"authority_id": "security", "bundle_sha256": digest, "sequence": 4,
                 "approved_at": 200, "expires_at": 500, "signature": "sig-a"},
                {"authority_id": "recovery", "bundle_sha256": digest, "sequence": 4,
                 "approved_at": 201, "expires_at": 500, "signature": "sig-b"},
            ]}
        self.service.consume_dual_control_recovery_authorization(
            authorization=authorization, bundle=self.bundle,
            approval_verifier=lambda approval: approval["signature"] in {"sig-a", "sig-b"},
            now=250,
        )
        audit = self.service.verify_recovery_authorization_audit()
        self.assertTrue(audit["valid"])
        self.assertEqual(audit["events_verified"], 1)
        self.assertEqual(len(audit["head_hash"]), 64)

    def test_signed_ipc_audit_checkpoint_can_be_published_and_verified(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import RecoveryIPCAuthenticator
        RecoveryIPCAuthenticator(
            database=self.service.database,
            principal_keys={"recovery-client": b"q" * 32},
        )
        checkpoint = self.service.create_ipc_key_audit_checkpoint(generated_at=310)

        class Registry:
            def verify_checkpoint_signature(inner, **kwargs):
                self.key.public_key().verify(kwargs["signature"], kwargs["payload"])

        class Store:
            latest = None
            def put_if_newer(inner, item):
                if inner.latest is not None and item["event_count"] <= inner.latest["event_count"]:
                    return False
                inner.latest = dict(item)
                return True
            def get_latest(inner):
                return inner.latest

        store = Store()
        result = self.service.publish_ipc_key_audit_checkpoint(
            external_store=store, key_registry=Registry(), generated_at=310,
        )
        self.assertTrue(result["published"])
        verified = self.service.verify_local_ipc_audit_against_external_checkpoint(
            checkpoint=store.latest, key_registry=Registry(),
        )
        self.assertTrue(verified["valid"])
        self.assertEqual(verified["events_verified"], 1)

    def test_ipc_audit_checkpoint_rejects_wrong_checkpoint_stream(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import RecoveryIPCAuthenticator
        RecoveryIPCAuthenticator(
            database=self.service.database,
            principal_keys={"recovery-client": b"q" * 32},
        )
        checkpoint = self.service.create_recovery_audit_checkpoint(generated_at=310)
        class Registry:
            def verify_checkpoint_signature(inner, **kwargs):
                self.key.public_key().verify(kwargs["signature"], kwargs["payload"])
        with self.assertRaisesRegex(ValueError, "not an IPC credential"):
            self.service.verify_local_ipc_audit_against_external_checkpoint(
                checkpoint=checkpoint, key_registry=Registry(),
            )

    def test_ipc_audit_checkpoint_creation_fails_on_tampered_ledger(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import RecoveryIPCAuthenticator
        RecoveryIPCAuthenticator(
            database=self.service.database,
            principal_keys={"recovery-client": b"q" * 32},
        )
        with sqlite3.connect(self.service.database) as db:
            db.execute(
                "UPDATE recovery_ipc_audit_events SET event_type='REVOKED' WHERE sequence=1"
            )
        with self.assertRaisesRegex(ValueError, "integrity verification failed"):
            self.service.create_ipc_key_audit_checkpoint(generated_at=310)

    def test_signed_recovery_audit_checkpoint_can_be_historically_verified(self):
        checkpoint = self.service.create_recovery_audit_checkpoint(generated_at=300)
        class Registry:
            def verify_checkpoint_signature(self, **kwargs):
                self.kwargs = kwargs
                self.public_key.verify(kwargs["signature"], kwargs["payload"])
        registry = Registry()
        registry.public_key = self.key.public_key()
        IndependentWitnessService.verify_recovery_audit_checkpoint(
            checkpoint=checkpoint, key_registry=registry,
        )
        self.assertEqual(registry.kwargs["key_id"], "witness-key-v1")
        self.assertEqual(registry.kwargs["version"], 1)
        self.assertEqual(registry.kwargs["signed_at"], 300)

    def test_signed_recovery_audit_checkpoint_detects_field_tampering(self):
        checkpoint = self.service.create_recovery_audit_checkpoint(generated_at=300)
        checkpoint["event_count"] = 99
        class Registry:
            def verify_checkpoint_signature(self, **kwargs):
                raise ValueError("signature mismatch")
        with self.assertRaisesRegex(ValueError, "signature mismatch"):
            IndependentWitnessService.verify_recovery_audit_checkpoint(
                checkpoint=checkpoint, key_registry=Registry(),
            )

    def test_sqlite_external_store_persists_monotonic_checkpoint(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import SQLiteExternalCheckpointStore
        path = Path(self.temp.name) / "external-anchor.sqlite"
        store = SQLiteExternalCheckpointStore(database=path)
        first = {"event_count": 2, "head_hash": "a" * 64, "signature": "one"}
        second = {"event_count": 3, "head_hash": "b" * 64, "signature": "two"}
        self.assertTrue(store.put_if_newer(first))
        self.assertTrue(store.put_if_newer(second))
        reopened = SQLiteExternalCheckpointStore(database=path)
        self.assertEqual(reopened.get_latest(), second)
        self.assertFalse(reopened.put_if_newer(first))

    def test_sqlite_external_store_rejects_same_sequence_equivocation(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import SQLiteExternalCheckpointStore
        store = SQLiteExternalCheckpointStore(
            database=Path(self.temp.name) / "external-anchor.sqlite"
        )
        self.assertTrue(store.put_if_newer({"event_count": 2, "head_hash": "a" * 64}))
        with self.assertRaisesRegex(ValueError, "equivocation"):
            store.put_if_newer({"event_count": 2, "head_hash": "b" * 64})

    def test_sqlite_external_store_accepts_idempotent_checkpoint(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import SQLiteExternalCheckpointStore
        store = SQLiteExternalCheckpointStore(
            database=Path(self.temp.name) / "external-anchor.sqlite"
        )
        checkpoint = {"event_count": 2, "head_hash": "a" * 64}
        self.assertTrue(store.put_if_newer(checkpoint))
        self.assertTrue(store.put_if_newer(checkpoint))

    def test_external_checkpoint_publication_reads_back_verified_record(self):
        class Registry:
            def verify_checkpoint_signature(inner, **kwargs):
                self.key.public_key().verify(kwargs["signature"], kwargs["payload"])
        class Store:
            latest = None
            def put_if_newer(inner, checkpoint):
                if inner.latest is not None:
                    if checkpoint["event_count"] <= inner.latest["event_count"]:
                        return False
                inner.latest = dict(checkpoint)
                return True
            def get_latest(inner):
                return inner.latest
        store = Store()
        result = self.service.publish_recovery_audit_checkpoint(
            external_store=store, key_registry=Registry(), generated_at=300,
        )
        self.assertTrue(result["published"])
        self.assertEqual(store.latest["head_hash"], result["head_hash"])

    def test_external_checkpoint_publication_fails_when_store_rejects(self):
        class Registry:
            def verify_checkpoint_signature(inner, **kwargs):
                self.key.public_key().verify(kwargs["signature"], kwargs["payload"])
        class Store:
            def put_if_newer(inner, checkpoint):
                return False
            def get_latest(inner):
                return None
        with self.assertRaisesRegex(RuntimeError, "not accepted"):
            self.service.publish_recovery_audit_checkpoint(
                external_store=Store(), key_registry=Registry(), generated_at=300,
            )

    def test_local_audit_matches_independently_retained_checkpoint(self):
        checkpoint = self.service.create_recovery_audit_checkpoint(generated_at=300)
        class Registry:
            def verify_checkpoint_signature(inner, **kwargs):
                self.key.public_key().verify(kwargs["signature"], kwargs["payload"])
        result = self.service.verify_local_audit_against_external_checkpoint(
            checkpoint=checkpoint, key_registry=Registry(),
        )
        self.assertTrue(result["valid"])
        self.assertEqual(result["events_verified"], 0)

    def test_local_audit_rollback_or_divergence_fails_external_checkpoint_check(self):
        checkpoint = self.service.create_recovery_audit_checkpoint(generated_at=300)
        import hashlib
        digest = hashlib.sha256(json.dumps(
            self.bundle, sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()
        authorization = {"authorization_id": "after-checkpoint", "expires_at": 500,
            "approvals": [
                {"authority_id": "security", "bundle_sha256": digest, "sequence": 4,
                 "approved_at": 200, "expires_at": 500, "signature": "sig-a"},
                {"authority_id": "recovery", "bundle_sha256": digest, "sequence": 4,
                 "approved_at": 201, "expires_at": 500, "signature": "sig-b"},
            ]}
        self.service.consume_dual_control_recovery_authorization(
            authorization=authorization, bundle=self.bundle,
            approval_verifier=lambda _: True, now=250,
        )
        class Registry:
            def verify_checkpoint_signature(inner, **kwargs):
                self.key.public_key().verify(kwargs["signature"], kwargs["payload"])
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.service.verify_local_audit_against_external_checkpoint(
                checkpoint=checkpoint, key_registry=Registry(),
            )

    def test_recovery_authorization_audit_detects_tampering(self):
        import hashlib
        digest = hashlib.sha256(json.dumps(
            self.bundle, sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()
        authorization = {"authorization_id": "audit-chain-002", "expires_at": 500,
            "approvals": [
                {"authority_id": "security", "bundle_sha256": digest, "sequence": 4,
                 "approved_at": 200, "expires_at": 500, "signature": "sig"},
                {"authority_id": "recovery", "bundle_sha256": digest, "sequence": 4,
                 "approved_at": 201, "expires_at": 500, "signature": "sig"},
            ]}
        self.service.consume_dual_control_recovery_authorization(
            authorization=authorization, bundle=self.bundle,
            approval_verifier=lambda _: True, now=250,
        )
        with sqlite3.connect(self.service.database) as db:
            db.execute("UPDATE recovery_authorization_audit SET event_json='{}'")
        with self.assertRaisesRegex(ValueError, "hash mismatch|identity mismatch"):
            self.service.verify_recovery_authorization_audit()


    def _reconciliation_checkpoints(self, *, generated_at=100):
        auth = RecoveryIPCAuthenticator(
            database=self.service.database,
            principal_keys={"trusted-recovery-client": b"k" * 32},
        )
        class Registry:
            def verify_checkpoint_signature(inner, *, key_id, version, signed_at, payload, signature):
                if key_id != "witness-key-v1" or version != 1:
                    raise ValueError("unknown checkpoint signer")
                self.key.public_key().verify(signature, payload)
        registry = Registry()
        return (
            self.service.create_ipc_key_audit_checkpoint(generated_at=generated_at),
            self.service.create_recovery_audit_checkpoint(generated_at=generated_at),
            registry,
        )

    def test_joint_security_reconciliation_returns_ready_for_matching_fresh_heads(self):
        ipc, recovery, registry = self._reconciliation_checkpoints()
        result = self.service.reconcile_recovery_security_state(
            ipc_checkpoint=ipc, authorization_checkpoint=recovery,
            key_registry=registry, now=110, max_checkpoint_age_seconds=30,
        )
        self.assertEqual(result["status"], "READY")
        self.assertEqual(result["checkpoints_verified"], 2)

    def test_joint_security_reconciliation_blocks_missing_checkpoint(self):
        ipc, recovery, registry = self._reconciliation_checkpoints()
        with self.assertRaisesRegex(PermissionError, "missing"):
            self.service.reconcile_recovery_security_state(
                ipc_checkpoint=None, authorization_checkpoint=recovery,
                key_registry=registry, now=110,
            )

    def test_joint_security_reconciliation_blocks_stale_checkpoint(self):
        ipc, recovery, registry = self._reconciliation_checkpoints(generated_at=10)
        with self.assertRaisesRegex(PermissionError, "stale"):
            self.service.reconcile_recovery_security_state(
                ipc_checkpoint=ipc, authorization_checkpoint=recovery,
                key_registry=registry, now=400, max_checkpoint_age_seconds=30,
            )

    def test_joint_security_reconciliation_blocks_future_checkpoint(self):
        ipc, recovery, registry = self._reconciliation_checkpoints(generated_at=111)
        with self.assertRaisesRegex(PermissionError, "future-dated"):
            self.service.reconcile_recovery_security_state(
                ipc_checkpoint=ipc, authorization_checkpoint=recovery,
                key_registry=registry, now=110,
            )

    def test_joint_security_reconciliation_blocks_cross_stream_checkpoint_substitution(self):
        ipc, recovery, registry = self._reconciliation_checkpoints()
        with self.assertRaisesRegex(PermissionError, "stream type"):
            self.service.reconcile_recovery_security_state(
                ipc_checkpoint=recovery, authorization_checkpoint=ipc,
                key_registry=registry, now=110,
            )


    def test_joint_security_reconciliation_requires_aligned_checkpoint_snapshot(self):
        ipc, recovery, registry = self._reconciliation_checkpoints(generated_at=100)
        recovery["generated_at"] = 140
        payload = {key: recovery[key] for key in (
            "schema_version", "checkpoint_type", "event_count", "head_hash",
            "generated_at", "key_id", "key_version",
        )}
        recovery["signature"] = base64.b64encode(
            self.key.sign(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())
        ).decode()
        result = self.service.reconcile_recovery_security_state(
            ipc_checkpoint=ipc, authorization_checkpoint=recovery,
            key_registry=registry, now=150, max_checkpoint_age_seconds=100,
            max_checkpoint_skew_seconds=10,
        )
        self.assertEqual(result["status"], "REQUIRES_RECONCILIATION")

    def test_joint_security_reconciliation_blocks_local_ipc_chain_tampering(self):
        ipc, recovery, registry = self._reconciliation_checkpoints()
        with sqlite3.connect(self.service.database) as db:
            db.execute("UPDATE recovery_ipc_audit_events SET event_type='REVOKED' WHERE sequence=1")
        with self.assertRaisesRegex(ValueError, "integrity"):
            self.service.reconcile_recovery_security_state(
                ipc_checkpoint=ipc, authorization_checkpoint=recovery,
                key_registry=registry, now=110,
            )


class PostgreSQLExternalCheckpointStoreTests(unittest.TestCase):
    class FakeCursor:
        def __init__(self, responses):
            self.responses = list(responses)
            self.statements = []
            self.current = None
        def execute(self, query, params=None):
            self.statements.append((query, params))
            self.current = self.responses.pop(0)
        def fetchone(self):
            return self.current

    class FakeConnection:
        def __init__(self, responses):
            self._cursor = PostgreSQLExternalCheckpointStoreTests.FakeCursor(responses)
            self.commits = 0
            self.rollbacks = 0
            self.closed = False
        def cursor(self):
            return self._cursor
        def commit(self):
            self.commits += 1
        def rollback(self):
            self.rollbacks += 1
        def close(self):
            self.closed = True

    def _store(self, responses):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import PostgreSQLExternalCheckpointStore
        connection = self.FakeConnection(responses)
        store = PostgreSQLExternalCheckpointStore(
            connection_factory=lambda: connection,
        )
        return store, connection

    def test_postgres_store_uses_atomic_monotonic_upsert(self):
        store, connection = self._store([(5,)])
        checkpoint = {"event_count": 5, "head_hash": "a" * 64, "signature": "sig"}
        self.assertTrue(store.put_if_newer(checkpoint))
        sql, params = connection._cursor.statements[0]
        self.assertIn("ON CONFLICT (singleton) DO UPDATE", sql)
        self.assertIn("WHERE brahma_external_audit_checkpoints.event_count < EXCLUDED.event_count", sql)
        self.assertEqual(params, (5, "a" * 64, json.dumps(
            checkpoint, sort_keys=True, separators=(",", ":")
        )))
        self.assertEqual(connection.commits, 1)
        self.assertTrue(connection.closed)

    def test_postgres_store_rejects_rollback(self):
        store, connection = self._store([None, (8, "b" * 64, "{}")])
        self.assertFalse(store.put_if_newer(
            {"event_count": 7, "head_hash": "a" * 64}
        ))
        self.assertEqual(connection.commits, 1)
        self.assertEqual(connection.rollbacks, 0)

    def test_postgres_store_rejects_same_sequence_equivocation(self):
        store, connection = self._store([None, (8, "b" * 64, "{}")])
        with self.assertRaisesRegex(ValueError, "equivocation"):
            store.put_if_newer({"event_count": 8, "head_hash": "a" * 64})
        self.assertEqual(connection.rollbacks, 1)
        self.assertTrue(connection.closed)

    def test_postgres_store_rejects_advanced_count_with_unchanged_head(self):
        store, connection = self._store([None, (8, "a" * 64, "{}")])
        with self.assertRaisesRegex(ValueError, "without a new audit head"):
            store.put_if_newer({"event_count": 9, "head_hash": "a" * 64})
        self.assertEqual(connection.rollbacks, 1)

    def test_postgres_store_accepts_only_exact_idempotent_checkpoint(self):
        checkpoint = {"event_count": 8, "head_hash": "a" * 64}
        encoded = json.dumps(checkpoint, sort_keys=True, separators=(",", ":"))
        store, _ = self._store([None, (8, "a" * 64, encoded)])
        self.assertTrue(store.put_if_newer(checkpoint))

    def test_postgres_store_validates_table_identifier(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import PostgreSQLExternalCheckpointStore
        with self.assertRaisesRegex(ValueError, "simple SQL identifier"):
            PostgreSQLExternalCheckpointStore(
                connection_factory=lambda: None, table_name="checkpoints; DROP TABLE users",
            )


    @unittest.skipUnless(os.getenv("BRAHMA_TEST_POSTGRES_DSN"),
                         "requires disposable PostgreSQL test database")
    def test_postgresql_concurrent_writers_preserve_highest_checkpoint(self):
        try:
            import psycopg
        except ImportError:
            self.skipTest("psycopg is not installed in this test environment")
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import PostgreSQLExternalCheckpointStore

        table = "brahma_witness_test_" + uuid.uuid4().hex
        dsn = os.environ["BRAHMA_TEST_POSTGRES_DSN"]
        def connect():
            return psycopg.connect(dsn)

        setup = connect()
        try:
            setup.execute(
                f"CREATE TABLE {table} (singleton SMALLINT PRIMARY KEY CHECK(singleton=1), "
                "event_count BIGINT NOT NULL CHECK(event_count >= 0), "
                "head_hash CHAR(64) NOT NULL, checkpoint_json TEXT NOT NULL)"
            )
            setup.commit()
        finally:
            setup.close()

        store = PostgreSQLExternalCheckpointStore(
            connection_factory=connect, table_name=table,
        )
        checkpoints = [
            {"event_count": count, "head_hash": format(count, "064x"),
             "signature": f"test-{count}"}
            for count in range(1, 17)
        ]
        try:
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(store.put_if_newer, checkpoints))
            retained = store.get_latest()
            self.assertEqual(retained, checkpoints[-1])
            self.assertTrue(any(results))
        finally:
            cleanup = connect()
            try:
                cleanup.execute(f"DROP TABLE IF EXISTS {table}")
                cleanup.commit()
            finally:
                cleanup.close()


    def test_postgres_signed_store_round_trips_signed_checkpoint(self):
        raw_checkpoint = {
            "schema_version": 1, "event_count": 12,
            "head_hash": "c" * 64, "key_id": "pg-anchor",
            "key_version": 3, "signature": "signed-envelope",
        }
        encoded = json.dumps(raw_checkpoint, sort_keys=True, separators=(",", ":"))
        store, connection = self._store([None, (12, "c" * 64, encoded), (encoded,)])
        self.assertTrue(store.put_if_newer(raw_checkpoint))
        self.assertEqual(store.get_latest(), raw_checkpoint)
        self.assertEqual(connection.commits, 2)
        self.assertEqual(connection.rollbacks, 0)
        self.assertTrue(connection.closed)

    def test_postgres_signed_store_preserves_signature_in_canonical_payload(self):
        checkpoint = {
            "schema_version": 1, "event_count": 13,
            "head_hash": "d" * 64, "key_id": "pg-anchor",
            "key_version": 4, "signature": "base64-signature",
        }
        encoded = json.dumps(checkpoint, sort_keys=True, separators=(",", ":"))
        store, connection = self._store([(13,)])
        self.assertTrue(store.put_if_newer(checkpoint))
        self.assertEqual(connection._cursor.statements[0][1], (
            13, "d" * 64, encoded,
        ))


    def test_postgres_store_round_trips_signed_checkpoint_envelope(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import PostgreSQLExternalCheckpointStore
        signing_key = Ed25519PrivateKey.generate()
        public_key = signing_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
        )
        class RoundTripCursor:
            def __init__(self):
                self.row = None
                self.current = None
            def execute(self, query, params=None):
                if query.startswith("INSERT INTO"):
                    count, head, encoded = params
                    if self.row is None or count > self.row[0]:
                        self.row = (count, head, encoded)
                        self.current = (count,)
                    else:
                        self.current = None
                elif query.startswith("SELECT event_count"):
                    self.current = self.row
                elif query.startswith("SELECT checkpoint_json"):
                    self.current = None if self.row is None else (self.row[2],)
                else:
                    raise AssertionError("Unexpected SQL in fake PostgreSQL cursor.")
            def fetchone(self):
                return self.current
        class RoundTripConnection:
            def __init__(self):
                self.cur = RoundTripCursor()
            def cursor(self):
                return self.cur
            def commit(self):
                pass
            def rollback(self):
                pass
            def close(self):
                pass
        connection = RoundTripConnection()
        postgres = PostgreSQLExternalCheckpointStore(connection_factory=lambda: connection)
        signed = SignedExternalCheckpointStore(
            store=postgres, signing_key=signing_key, trusted_public_key=public_key,
            key_id="pg-checkpoint", key_version=1,
        )
        self.assertTrue(signed.put_if_newer({
            "event_count": 4, "head_hash": "4" * 64,
        }))
        self.assertEqual(signed.get_latest(), {
            "schema_version": 1, "event_count": 4, "head_hash": "4" * 64,
        })
        connection.cur.row = (
            4, "4" * 64,
            json.dumps({
                "schema_version": 1, "event_count": 4, "head_hash": "f" * 64,
                "key_id": "pg-checkpoint", "key_version": 1,
                "signature": "invalid",
            }, sort_keys=True, separators=(",", ":")),
        )
        with self.assertRaisesRegex(PermissionError, "signature verification failed"):
            signed.get_latest()


class OIDCSubjectBindingRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.registry = SQLiteOIDCSubjectBindingRegistry(
            database=str(Path(self.temp.name) / "subject-bindings.sqlite3")
        )

    def test_subject_binding_is_immutable_and_resolvable(self):
        result = self.registry.bind_subject(
            issuer="https://issuer.example/", subject="oidc-subject-123",
            operator_id="brahma-operator-7", now=10,
        )
        self.assertTrue(result["created"])
        self.assertEqual(
            self.registry.resolve_operator_id(
                issuer="https://issuer.example/", subject="oidc-subject-123",
            ), "brahma-operator-7",
        )
        self.assertFalse(self.registry.bind_subject(
            issuer="https://issuer.example/", subject="oidc-subject-123",
            operator_id="brahma-operator-7", now=11,
        )["created"])
        with self.assertRaisesRegex(PermissionError, "immutable"):
            self.registry.bind_subject(
                issuer="https://issuer.example/", subject="oidc-subject-123",
                operator_id="different-operator", now=12,
            )

    def test_subject_binding_audit_records_bind_and_revoke(self):
        self.registry.bind_subject(
            issuer="https://issuer.example/", subject="audit-subject",
            operator_id="audit-operator", now=10,
        )
        self.assertTrue(self.registry.verify_audit_chain())
        self.assertTrue(self.registry.revoke_subject(
            issuer="https://issuer.example/", subject="audit-subject", now=20,
        ))
        self.assertTrue(self.registry.verify_audit_chain())
        with sqlite3.connect(self.registry.database) as db:
            events = [json.loads(row[0]) for row in db.execute(
                "SELECT event_json FROM oidc_subject_binding_audit ORDER BY event_id"
            )]
        self.assertEqual([event["event"] for event in events],
                         ["OIDC_SUBJECT_BOUND", "OIDC_SUBJECT_REVOKED"])

    def test_subject_binding_audit_tampering_fails_closed(self):
        self.registry.bind_subject(
            issuer="https://issuer.example/", subject="tamper-subject",
            operator_id="tamper-operator", now=10,
        )
        with sqlite3.connect(self.registry.database) as db:
            db.execute(
                "UPDATE oidc_subject_binding_audit SET event_json='{}' WHERE event_id=1"
            )
        self.assertFalse(self.registry.verify_audit_chain())
        with self.assertRaisesRegex(PermissionError, "audit integrity failure"):
            self.registry.resolve_operator_id(
                issuer="https://issuer.example/", subject="tamper-subject",
            )
        with self.assertRaisesRegex(PermissionError, "audit integrity failure"):
            self.registry.revoke_subject(
                issuer="https://issuer.example/", subject="tamper-subject", now=20,
            )

    def test_subject_binding_revocation_fails_closed(self):
        self.registry.bind_subject(
            issuer="https://issuer.example/", subject="oidc-subject-456",
            operator_id="brahma-operator-8", now=10,
        )
        self.assertTrue(self.registry.revoke_subject(
            issuer="https://issuer.example/", subject="oidc-subject-456", now=20,
        ))
        with self.assertRaisesRegex(PermissionError, "no unique active"):
            self.registry.resolve_operator_id(
                issuer="https://issuer.example/", subject="oidc-subject-456",
            )


class OIDCOperatorIdentityApprovalVerifierTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.operator_registry = SQLiteOperatorKeyLifecycleRegistry(
            database=str(Path(self.temp.name) / "operators.sqlite3")
        )
        self.operator_private = Ed25519PrivateKey.generate()
        operator_public = self.operator_private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
        )
        self.operator_registry.register_operator_key(
            operator_id="oidc-approver", public_key=operator_public, now=1,
        )
        self.issuer_private = rsa.generate_private_key(public_exponent=65537,key_size=2048)
        numbers = self.issuer_private.public_key().public_numbers()
        self.jwk = {
            "kty":"RSA","use":"sig","alg":"RS256","kid":"issuer-key-v1",
            "n":base64.urlsafe_b64encode(numbers.n.to_bytes((numbers.n.bit_length()+7)//8,"big")).rstrip(b"=").decode(),
            "e":base64.urlsafe_b64encode(numbers.e.to_bytes((numbers.e.bit_length()+7)//8,"big")).rstrip(b"=").decode(),
        }
        self.configuration = {
            "issuer":"https://id.example.test/",
            "jwks_uri":"https://id.example.test/keys",
            "jwks":{"keys":[self.jwk]},
        }
        self.verifier = OIDCOperatorIdentityApprovalVerifier(
            operator_key_registry=self.operator_registry,
            trusted_issuer=self.configuration["issuer"],
            trusted_jwks_uri=self.configuration["jwks_uri"],
            audience="brahma-recovery",
            oidc_configuration_provider=lambda issuer:self.configuration,
            replay_database=str(Path(self.temp.name)/"oidc-replay.sqlite3"),
        )

    @staticmethod
    def _b64(value):
        return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")

    def _envelope(self, token_id="oidc-jti-1"):
        approval = {
            "schema_version":1,"approval_id":"oidc-approval",
            "authorization_id":"oidc-auth","receipt_sha256":"b"*64,
            "requester_id":"requester","approver_id":"oidc-approver",
            "decision":"APPROVE_RECONCILIATION","issued_at":100,"expires_at":200,
        }
        approval["signature"] = base64.b64encode(
            self.operator_private.sign(_canonical(approval))
        ).decode("ascii")
        header = {"alg":"RS256","typ":"JWT","kid":"issuer-key-v1"}
        claims = {
            "iss":self.configuration["issuer"],"sub":"oidc-approver",
            "aud":"brahma-recovery","iat":110,"nbf":110,"exp":170,
            "jti":token_id,
            "approval_sha256":hashlib.sha256(_canonical(approval)).hexdigest(),
        }
        h,p=self._b64(_canonical(header)),self._b64(_canonical(claims))
        signing_input=(h+"."+p).encode("ascii")
        signature=self.issuer_private.sign(
            signing_input,padding=__import__(
                "cryptography.hazmat.primitives.asymmetric.padding",
                fromlist=["PKCS1v15"]
            ).PKCS1v15(),algorithm=__import__(
                "cryptography.hazmat.primitives.hashes",fromlist=["SHA256"]
            ).SHA256(),
        )
        return {"approval":approval,"identity_token":h+"."+p+"."+self._b64(signature)}

    def test_valid_oidc_token_and_bound_operator_approval(self):
        self.assertTrue(self.verifier.verify(
            self._envelope(),authorization_id="oidc-auth",
            receipt_sha256="b"*64,now=120,
        ))

    def test_oidc_subject_is_mapped_to_immutable_brahma_operator_id(self):
        bindings = SQLiteOIDCSubjectBindingRegistry(
            database=str(Path(self.temp.name) / "subject-map.sqlite3")
        )
        bindings.bind_subject(
            issuer=self.configuration["issuer"], subject="oidc-approver",
            operator_id="brahma-operator-42", now=2,
        )
        self.operator_registry.register_operator_key(
            operator_id="brahma-operator-42",
            public_key=self.operator_private.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            ),
            now=2,
        )
        mapped_verifier = OIDCOperatorIdentityApprovalVerifier(
            operator_key_registry=self.operator_registry,
            trusted_issuer=self.configuration["issuer"],
            trusted_jwks_uri=self.configuration["jwks_uri"],
            audience="brahma-recovery",
            oidc_configuration_provider=lambda issuer:self.configuration,
            replay_database=str(Path(self.temp.name) / "mapped-replay.sqlite3"),
            subject_binding_registry=bindings,
        )
        envelope = self._envelope("mapped-jti")
        envelope["approval"]["approver_id"] = "brahma-operator-42"
        envelope["approval"]["signature"] = base64.b64encode(
            self.operator_private.sign(_canonical({
                key:value for key,value in envelope["approval"].items()
                if key != "signature"
            }))
        ).decode("ascii")
        parts=envelope["identity_token"].split(".")
        claims=json.loads(base64.urlsafe_b64decode(parts[1]+"="*(-len(parts[1])%4)))
        claims["approval_sha256"]=hashlib.sha256(_canonical(envelope["approval"])).hexdigest()
        p=self._b64(_canonical(claims))
        signing_input=(parts[0]+"."+p).encode("ascii")
        signature=self.issuer_private.sign(
            signing_input,
            __import__("cryptography.hazmat.primitives.asymmetric.padding",fromlist=["PKCS1v15"]).PKCS1v15(),
            __import__("cryptography.hazmat.primitives.hashes",fromlist=["SHA256"]).SHA256(),
        )
        envelope["identity_token"]=parts[0]+"."+p+"."+self._b64(signature)
        self.assertTrue(mapped_verifier.verify(
            envelope,authorization_id="oidc-auth",receipt_sha256="b"*64,now=120,
        ))

    def test_oidc_jti_replay_is_rejected(self):
        envelope=self._envelope()
        self.verifier.verify(envelope,authorization_id="oidc-auth",receipt_sha256="b"*64,now=120)
        with self.assertRaisesRegex(PermissionError,"replay"):
            self.verifier.verify(envelope,authorization_id="oidc-auth",receipt_sha256="b"*64,now=120)

    def test_oidc_issuer_and_not_before_claims_are_enforced(self):
        envelope=self._envelope("oidc-jti-2")
        # A validly signed token from a different issuer must still fail trust policy.
        parts=envelope["identity_token"].split(".")
        claims=json.loads(base64.urlsafe_b64decode(parts[1]+"="*(-len(parts[1])%4)))
        claims["iss"]="https://attacker.example/"
        p=self._b64(_canonical(claims))
        signing_input=(parts[0]+"."+p).encode("ascii")
        signature=self.issuer_private.sign(
            signing_input,
            __import__("cryptography.hazmat.primitives.asymmetric.padding",fromlist=["PKCS1v15"]).PKCS1v15(),
            __import__("cryptography.hazmat.primitives.hashes",fromlist=["SHA256"]).SHA256(),
        )
        envelope["identity_token"]=parts[0]+"."+p+"."+self._b64(signature)
        with self.assertRaisesRegex(PermissionError,"issuer claim mismatch"):
            self.verifier.verify(envelope,authorization_id="oidc-auth",receipt_sha256="b"*64,now=120)


    def test_policy_gateway_requires_oidc_subject_and_active_key_for_both_admins(self):
        bindings = SQLiteOIDCSubjectBindingRegistry(
            database=str(Path(self.temp.name) / "policy-admin-subjects.sqlite3"))
        second_private = Ed25519PrivateKey.generate()
        second_public = second_private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
        self.operator_registry.register_operator_key(
            operator_id="oidc-admin-two", public_key=second_public, now=2)
        bindings.bind_subject(issuer=self.configuration["issuer"],
            subject="oidc-approver", operator_id="oidc-approver", now=2)
        bindings.bind_subject(issuer=self.configuration["issuer"],
            subject="oidc-admin-two-subject", operator_id="oidc-admin-two", now=2)
        verifier = OIDCOperatorIdentityApprovalVerifier(
            operator_key_registry=self.operator_registry,
            trusted_issuer=self.configuration["issuer"],
            trusted_jwks_uri=self.configuration["jwks_uri"],
            audience="brahma-policy-admin",
            oidc_configuration_provider=lambda issuer:self.configuration,
            replay_database=str(Path(self.temp.name) / "policy-admin-oidc-replay.sqlite3"),
            subject_binding_registry=bindings)
        policy_registry = SQLiteRecoveryAuthorizationPolicyRegistry(
            database=str(Path(self.temp.name) / "policy-admin-policy.sqlite3"))
        gateway = DualControlPolicyAdministrationGateway(
            policy_registry=policy_registry,
            operator_key_registry=self.operator_registry,
            oidc_identity_verifier=verifier,
            replay_database=str(Path(self.temp.name) / "policy-admin-approval-replay.sqlite3"))

        payload={"max_risk":"HIGH","expires_at":500,"now":120,
                 "reason":"OIDC dual-admin approval"}
        digest=hashlib.sha256(_canonical(payload)).hexdigest()
        envelopes=[]
        for admin_id,subject,key,jti in (
            ("oidc-approver","oidc-approver",self.operator_private,"policy-jti-one"),
            ("oidc-admin-two","oidc-admin-two-subject",second_private,"policy-jti-two"),
        ):
            approval={"admin_id":admin_id,"approval_id":"approval-"+admin_id,
                      "action":"ACTIVATE_POLICY","payload_sha256":digest,
                      "issued_at":100,"expires_at":200,"key_version":1}
            approval["signature"]=base64.b64encode(key.sign(_canonical(approval))).decode("ascii")
            header={"alg":"RS256","typ":"JWT","kid":"issuer-key-v1"}
            claims={"iss":self.configuration["issuer"],"sub":subject,
                    "aud":"brahma-policy-admin","iat":110,"nbf":110,"exp":170,
                    "jti":jti,
                    "approval_sha256":hashlib.sha256(_canonical(approval)).hexdigest()}
            h,p=self._b64(_canonical(header)),self._b64(_canonical(claims))
            signing_input=(h+"."+p).encode("ascii")
            sig=self.issuer_private.sign(signing_input,padding.PKCS1v15(),hashes.SHA256())
            envelopes.append({"approval":approval,
                              "identity_token":h+"."+p+"."+self._b64(sig)})
        result=gateway.activate_policy(**payload,approvals=envelopes)
        self.assertEqual(result["version"],1)
        self.assertTrue(policy_registry.verify_audit_chain())
        # OIDC token replay records and policy approval consumption now share
        # the policy database transaction.
        with sqlite3.connect(policy_registry.database) as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM consumed_oidc_tokens"
            ).fetchone()[0], 2)
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM consumed_policy_admin_approvals"
            ).fetchone()[0], 2)
        with sqlite3.connect(verifier._replay_database) as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM consumed_oidc_tokens"
            ).fetchone()[0], 2)
        with self.assertRaisesRegex(PermissionError, "replay"):
            gateway.activate_policy(**payload,approvals=envelopes)

    def test_policy_gateway_rejects_oidc_subject_mapping_mismatch(self):
        bindings=SQLiteOIDCSubjectBindingRegistry(
            database=str(Path(self.temp.name)/"policy-admin-bad-subjects.sqlite3"))
        bindings.bind_subject(issuer=self.configuration["issuer"],
            subject="different-subject",operator_id="oidc-approver",now=2)
        verifier=OIDCOperatorIdentityApprovalVerifier(
            operator_key_registry=self.operator_registry,
            trusted_issuer=self.configuration["issuer"],
            trusted_jwks_uri=self.configuration["jwks_uri"],
            audience="brahma-policy-admin",
            oidc_configuration_provider=lambda issuer:self.configuration,
            replay_database=str(Path(self.temp.name)/"policy-admin-bad-oidc-replay.sqlite3"),
            subject_binding_registry=bindings)
        registry=SQLiteRecoveryAuthorizationPolicyRegistry(
            database=str(Path(self.temp.name)/"policy-admin-bad-policy.sqlite3"))
        gateway=DualControlPolicyAdministrationGateway(
            policy_registry=registry,operator_key_registry=self.operator_registry,
            oidc_identity_verifier=verifier,
            replay_database=str(Path(self.temp.name)/"policy-admin-bad-approval-replay.sqlite3"))
        payload={"max_risk":"LOW","expires_at":500,"now":120,"reason":"must reject"}
        digest=hashlib.sha256(_canonical(payload)).hexdigest()
        envelopes=[]
        for admin_id in ("oidc-approver","missing-admin"):
            approval={"admin_id":admin_id,"approval_id":"bad-"+admin_id,
                      "action":"ACTIVATE_POLICY","payload_sha256":digest,
                      "issued_at":100,"expires_at":200,"key_version":1,
                      "signature":base64.b64encode(b"not-a-signature").decode("ascii")}
            envelopes.append({"approval":approval,"identity_token":"invalid"})
        with self.assertRaises(PermissionError):
            gateway.activate_policy(**payload,approvals=envelopes)
        self.assertTrue(registry.verify_audit_chain())


class RecoveryAuthorizationPolicyRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.registry = SQLiteRecoveryAuthorizationPolicyRegistry(
            database=str(Path(self.temp.name) / "recovery-policy.sqlite3")
        )

    def test_invalid_policy_inputs_are_rejected(self):
        with self.assertRaises(ValueError):
            self.registry.activate_policy(
                max_risk="UNKNOWN", expires_at=500, now=100, reason="invalid risk",
            )
        with self.assertRaises(ValueError):
            self.registry.activate_policy(
                max_risk="LOW", expires_at=100, now=100, reason="non-positive window",
            )
        with self.assertRaises(ValueError):
            self.registry.activate_policy(
                max_risk="LOW", expires_at=500, now=100, reason="",
            )
        with self.assertRaises(PermissionError):
            self.registry.evaluate(version=1, risk_level="UNCLASSIFIED", now=120)

    def test_versioned_policy_allows_risk_at_or_below_ceiling(self):
        policy = self.registry.activate_policy(
            max_risk="HIGH", expires_at=500, now=100, reason="approved recovery policy",
        )
        self.assertEqual(policy["version"], 1)
        self.assertTrue(self.registry.evaluate(
            version=1, risk_level="HIGH", now=120,
        )["allowed"])
        with self.assertRaisesRegex(PermissionError, "exceeds"):
            self.registry.evaluate(version=1, risk_level="CRITICAL", now=120)

    def test_missing_disabled_and_expired_policies_fail_closed(self):
        with self.assertRaisesRegex(PermissionError, "missing or disabled"):
            self.registry.evaluate(version=99, risk_level="LOW", now=120)
        policy = self.registry.activate_policy(
            max_risk="LOW", expires_at=150, now=100, reason="short policy",
        )
        self.assertTrue(self.registry.disable_policy(
            version=policy["version"], now=110, reason="withdrawn",
        ))
        with self.assertRaisesRegex(PermissionError, "missing or disabled"):
            self.registry.evaluate(version=policy["version"], risk_level="LOW", now=120)
        policy2 = self.registry.activate_policy(
            max_risk="LOW", expires_at=150, now=110, reason="expiring policy",
        )
        with self.assertRaisesRegex(PermissionError, "expired"):
            self.registry.evaluate(version=policy2["version"], risk_level="LOW", now=151)

    def test_newer_policy_supersedes_previous_version(self):
        first = self.registry.activate_policy(
            max_risk="CRITICAL", expires_at=500, now=100, reason="initial",
        )
        second = self.registry.activate_policy(
            max_risk="LOW", expires_at=600, now=110, reason="tightened",
        )
        self.assertEqual(second["version"], first["version"] + 1)
        with self.assertRaisesRegex(PermissionError, "superseded"):
            self.registry.evaluate(
                version=first["version"], risk_level="LOW", now=120,
            )
        self.assertTrue(self.registry.evaluate(
            version=second["version"], risk_level="LOW", now=120,
        )["allowed"])

    def test_emergency_stop_blocks_policy_and_has_no_implicit_clear(self):
        policy = self.registry.activate_policy(
            max_risk="CRITICAL", expires_at=500, now=100, reason="incident policy",
        )
        self.registry.activate_emergency_stop(now=120, reason="suspected compromise")
        with self.assertRaisesRegex(PermissionError, "emergency stop"):
            self.registry.evaluate(version=policy["version"], risk_level="LOW", now=121)
        self.assertFalse(hasattr(self.registry, "deactivate_emergency_stop"))

    def test_policy_change_audit_chain_detects_tampering(self):
        policy = self.registry.activate_policy(
            max_risk="MEDIUM", expires_at=500, now=100, reason="initial",
        )
        self.registry.disable_policy(version=policy["version"], now=110, reason="retired")
        self.registry.activate_emergency_stop(now=120, reason="incident")
        self.assertTrue(self.registry.verify_audit_chain())
        with sqlite3.connect(self.registry.database) as db:
            db.execute(
                "UPDATE recovery_authorization_policy_audit SET event_json='{}' WHERE event_id=1"
            )
        self.assertFalse(self.registry.verify_audit_chain())
        with self.assertRaisesRegex(PermissionError, "audit integrity failure"):
            self.registry.evaluate(version=policy["version"], risk_level="LOW", now=121)
        with self.assertRaisesRegex(PermissionError, "audit integrity failure"):
            self.registry.activate_policy(
                max_risk="LOW", expires_at=600, now=130, reason="must fail closed",
            )


    def test_unified_audit_trust_verifier_accepts_all_intact_sources(self):
        policy = SQLiteRecoveryAuthorizationPolicyRegistry(
            database=str(Path(self.temp.name) / "unified-policy.sqlite3")
        )
        policy.activate_policy(
            max_risk="HIGH", expires_at=900, now=100, reason="unified trust test",
        )
        bindings = SQLiteOIDCSubjectBindingRegistry(
            database=str(Path(self.temp.name) / "unified-bindings.sqlite3")
        )
        bindings.bind_subject(
            issuer="https://issuer.example/", subject="subject-a",
            operator_id="operator-a", now=101,
        )
        verifier = UnifiedAuditTrustVerifier(audit_sources={
            "recovery_policy": policy,
            "oidc_subject_bindings": bindings,
        })
        result = verifier.verify()
        self.assertEqual(
            result["verified_sources"], ["oidc_subject_bindings", "recovery_policy"]
        )

    def test_unified_audit_trust_verifier_fails_closed_on_one_tampered_source(self):
        policy = SQLiteRecoveryAuthorizationPolicyRegistry(
            database=str(Path(self.temp.name) / "unified-policy-tamper.sqlite3")
        )
        policy.activate_policy(
            max_risk="HIGH", expires_at=900, now=100, reason="tamper test",
        )
        bindings = SQLiteOIDCSubjectBindingRegistry(
            database=str(Path(self.temp.name) / "unified-bindings-tamper.sqlite3")
        )
        bindings.bind_subject(
            issuer="https://issuer.example/", subject="subject-b",
            operator_id="operator-b", now=101,
        )
        verifier = UnifiedAuditTrustVerifier(audit_sources={
            "recovery_policy": policy,
            "oidc_subject_bindings": bindings,
        })
        with sqlite3.connect(bindings.database) as db:
            db.execute(
                "UPDATE oidc_subject_binding_audit SET event_json='{}' WHERE event_id=1"
            )
        with self.assertRaisesRegex(PermissionError, "oidc_subject_bindings"):
            verifier.verify()


    def test_cross_database_snapshot_detects_stale_state_and_replay(self):
        class MutableAuditSource:
            def __init__(self):
                self.sequence = 1
            def verify_audit_chain(self):
                return {"events_verified": self.sequence, "head_hash": str(self.sequence) * 64}
        source = MutableAuditSource()
        verifier = UnifiedAuditTrustVerifier(audit_sources={"mutable_audit": source})
        private = Ed25519PrivateKey.generate()
        public = private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
        )
        authority = CrossDatabaseTrustSnapshot(
            audit_verifier=verifier, signing_key=private, trusted_public_key=public,
            replay_database=str(Path(self.temp.name) / "trust-snapshot-replay.sqlite3"),
            key_id="trust-snapshot-key", key_version=1,
        )
        context = {
            "operation": "RECOVERY_RECONCILIATION",
            "authorization_id": "auth-001",
            "requester_id": "requester-a",
            "receipt_sha256": "a" * 64,
            "approval_sha256": "b" * 64,
            "policy_version": 7,
        }
        snapshot = authority.issue(now=100, ttl_seconds=20, context=context)
        self.assertTrue(authority.verify_and_consume(
            snapshot=snapshot, now=101, expected_context=context
        )["verified"])
        with self.assertRaisesRegex(PermissionError, "replay"):
            authority.verify_and_consume(snapshot=snapshot, now=102, expected_context=context)

        fresh = authority.issue(now=110, ttl_seconds=20, context=context)
        wrong_context = dict(context, authorization_id="auth-002")
        with self.assertRaisesRegex(PermissionError, "context mismatch"):
            authority.verify_and_consume(
                snapshot=fresh, now=111, expected_context=wrong_context
            )
        source.sequence = 2
        with self.assertRaisesRegex(PermissionError, "stale"):
            authority.verify_and_consume(snapshot=fresh, now=111, expected_context=context)

    def test_cross_database_snapshot_rejects_signature_and_expiry(self):
        class StaticAuditSource:
            def verify_audit_chain(self):
                return {"events_verified": 1, "head_hash": "a" * 64}
        verifier = UnifiedAuditTrustVerifier(audit_sources={"audit": StaticAuditSource()})
        private = Ed25519PrivateKey.generate()
        public = private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
        )
        authority = CrossDatabaseTrustSnapshot(
            audit_verifier=verifier, signing_key=private, trusted_public_key=public,
            replay_database=str(Path(self.temp.name) / "snapshot-expiry.sqlite3"),
            key_id="snapshot-key", key_version=1,
        )
        snapshot = authority.issue(now=200, ttl_seconds=5)
        with self.assertRaisesRegex(PermissionError, "expired or malformed"):
            authority.verify_and_consume(snapshot=snapshot, now=205)
        tampered = dict(snapshot)
        tampered["expires_at"] = 260
        with self.assertRaisesRegex(PermissionError, "signature failed"):
            authority.verify_and_consume(snapshot=tampered, now=201)


class ZeroTrustRecoveryApprovalGatewayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        registry = SQLiteOperatorKeyLifecycleRegistry(
            database=str(Path(self.temp.name) / "operator-keys.sqlite3")
        )
        operator_key = Ed25519PrivateKey.generate()
        operator_public = operator_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
        )
        registry.register_operator_key(
            operator_id="approver-2", public_key=operator_public, now=1,
        )
        issuer_key = rsa.generate_private_key(public_exponent=65537,key_size=2048)
        numbers = issuer_key.public_key().public_numbers()
        b64 = lambda raw: base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
        jwk = {
            "kty":"RSA","use":"sig","alg":"RS256","kid":"gateway-key",
            "n":b64(numbers.n.to_bytes((numbers.n.bit_length()+7)//8,"big")),
            "e":b64(numbers.e.to_bytes((numbers.e.bit_length()+7)//8,"big")),
        }
        self.verifier = OIDCOperatorIdentityApprovalVerifier(
            operator_key_registry=registry,
            trusted_issuer="https://issuer.example/",
            trusted_jwks_uri="https://issuer.example/jwks",
            audience="brahma-recovery",
            oidc_configuration_provider=lambda issuer:{
                "issuer":"https://issuer.example/",
                "jwks_uri":"https://issuer.example/jwks","jwks":{"keys":[jwk]},
            },
            replay_database=str(Path(self.temp.name)/"replay.sqlite3"),
        )

    def test_gateway_rejects_requester_impersonation_before_reconciliation(self):
        class Service:
            called = False
            def reconcile_recovery_execution_with_dual_control(self, **kwargs):
                self.called = True
        service = Service()
        gateway = ZeroTrustRecoveryApprovalGateway(
            recovery_service=service, receipt_verifier=lambda receipt:True,
            approval_verifier=self.verifier,
        )
        with self.assertRaisesRegex(PermissionError, "does not match authenticated"):
            gateway.reconcile(
                authenticated_requester_id="authenticated-user",
                authorization_id="auth-1", receipt={},
                approval_envelope={"approval":{"requester_id":"spoofed-user"}},
                now=100,
            )
        self.assertFalse(service.called)

    def test_gateway_rejects_self_approval(self):
        class Service:
            called = False
            def reconcile_recovery_execution_with_dual_control(self, **kwargs):
                self.called = True
        service = Service()
        gateway = ZeroTrustRecoveryApprovalGateway(
            recovery_service=service, receipt_verifier=lambda receipt:True,
            approval_verifier=self.verifier,
        )
        with self.assertRaisesRegex(PermissionError, "self-approval"):
            gateway.reconcile(
                authenticated_requester_id="same-user",
                authorization_id="auth-1", receipt={},
                approval_envelope={"approval":{
                    "requester_id":"same-user","approver_id":"same-user",
                    "decision":"APPROVE_RECONCILIATION",
                }},
                now=100,
            )
        self.assertFalse(service.called)


class AuthenticatedOperatorIdentityVerifierTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.registry = SQLiteOperatorKeyLifecycleRegistry(
            database=str(Path(self.temp.name) / "operator.sqlite3")
        )
        self.operator_private = Ed25519PrivateKey.generate()
        self.operator_public = self.operator_private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
        )
        self.registry.register_operator_key(
            operator_id="approver-1", public_key=self.operator_public, now=1,
        )
        self.issuer_private = Ed25519PrivateKey.generate()
        self.issuer_public = self.issuer_private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
        )
        self.verifier = AuthenticatedEd25519DualControlApprovalVerifier(
            operator_key_registry=self.registry,
            trusted_identity_issuers={"corp-idp": self.issuer_public},
            audience="brahma-recovery",
            replay_database=str(Path(self.temp.name) / "identity-replay.sqlite3"),
        )

    def _envelope(self, token_id="token-001"):
        approval = {
            "schema_version": 1, "approval_id": "approval-authenticated",
            "authorization_id": "auth-identity", "receipt_sha256": "a" * 64,
            "requester_id": "requester-1", "approver_id": "approver-1",
            "decision": "APPROVE_RECONCILIATION",
            "issued_at": 100, "expires_at": 200,
        }
        approval["signature"] = base64.b64encode(
            self.operator_private.sign(_canonical(approval))
        ).decode("ascii")
        assertion = {
            "issuer_id": "corp-idp", "subject": "approver-1",
            "audience": "brahma-recovery", "issued_at": 100,
            "expires_at": 150, "token_id": token_id,
            "approval_sha256": hashlib.sha256(_canonical(approval)).hexdigest(),
        }
        assertion["signature"] = base64.b64encode(
            self.issuer_private.sign(_canonical(assertion))
        ).decode("ascii")
        return {"approval": approval, "identity_assertion": assertion}

    def test_valid_authenticated_identity_and_approval(self):
        self.assertTrue(self.verifier.verify(
            self._envelope(), authorization_id="auth-identity",
            receipt_sha256="a" * 64, now=120,
        ))

    def test_identity_assertion_replay_is_rejected(self):
        envelope = self._envelope()
        self.assertTrue(self.verifier.verify(
            envelope, authorization_id="auth-identity",
            receipt_sha256="a" * 64, now=120,
        ))
        with self.assertRaisesRegex(PermissionError, "replay"):
            self.verifier.verify(
                envelope, authorization_id="auth-identity",
                receipt_sha256="a" * 64, now=120,
            )

    def test_identity_assertion_subject_and_audience_are_bound(self):
        envelope = self._envelope("token-002")
        envelope["identity_assertion"]["subject"] = "different-operator"
        envelope["identity_assertion"]["signature"] = base64.b64encode(
            self.issuer_private.sign(_canonical({
                key: value for key, value in envelope["identity_assertion"].items()
                if key != "signature"
            }))
        ).decode("ascii")
        with self.assertRaisesRegex(PermissionError, "does not match"):
            self.verifier.verify(
                envelope, authorization_id="auth-identity",
                receipt_sha256="a" * 64, now=120,
            )

class OperatorKeyLifecycleRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.registry = SQLiteOperatorKeyLifecycleRegistry(
            database=str(Path(self.temp.name) / "operator-keys.sqlite3")
        )
        self.private_key = Ed25519PrivateKey.generate()
        self.public_key = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )

    def test_register_resolve_rotate_and_revoke_key(self):
        first = self.registry.register_operator_key(
            operator_id="independent-operator", public_key=self.public_key, now=10,
        )
        self.assertEqual(first["key_version"], 1)
        self.assertEqual(
            self.registry.resolve_operator_public_key(
                operator_id="independent-operator", now=11,
            ), self.public_key,
        )
        next_private = Ed25519PrivateKey.generate()
        next_public = next_private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        second = self.registry.rotate_operator_key(
            operator_id="independent-operator", public_key=next_public, now=20,
        )
        self.assertEqual(second["key_version"], 2)
        self.assertEqual(
            self.registry.resolve_operator_public_key(
                operator_id="independent-operator", now=20,
            ), next_public,
        )
        self.assertTrue(self.registry.revoke_operator_key(
            operator_id="independent-operator", key_version=2, now=30,
        ))
        with self.assertRaisesRegex(PermissionError, "no unique active"):
            self.registry.resolve_operator_public_key(
                operator_id="independent-operator", now=31,
            )
        self.assertEqual(
            self.registry.verify_lifecycle_audit()["events_verified"], 3,
        )

    def test_registry_backed_verifier_rejects_revoked_operator_key(self):
        self.registry.register_operator_key(
            operator_id="independent-operator", public_key=self.public_key, now=10,
        )
        verifier = Ed25519DualControlApprovalVerifier(
            operator_key_registry=self.registry,
        )
        approval = {
            "schema_version": 1, "approval_id": "registry-approval",
            "authorization_id": "registry-auth", "receipt_sha256": "a" * 64,
            "requester_id": "requesting-operator",
            "approver_id": "independent-operator",
            "decision": "APPROVE_RECONCILIATION",
            "issued_at": 10, "expires_at": 100,
        }
        approval["signature"] = base64.b64encode(
            self.private_key.sign(_canonical(approval))
        ).decode("ascii")
        self.assertTrue(verifier.verify(
            approval, authorization_id="registry-auth",
            receipt_sha256="a" * 64, now=50,
        ))
        self.registry.revoke_operator_key(
            operator_id="independent-operator", key_version=1, now=60,
        )
        with self.assertRaisesRegex(PermissionError, "no unique active"):
            verifier.verify(
                approval, authorization_id="registry-auth",
                receipt_sha256="a" * 64, now=70,
            )


    def test_key_resolution_fails_closed_when_lifecycle_audit_is_tampered(self):
        self.registry.register_operator_key(
            operator_id="tamper-operator", public_key=self.public_key, now=10,
        )
        with sqlite3.connect(self.registry.database) as db:
            db.execute(
                "UPDATE operator_key_lifecycle_audit SET event_json=? WHERE event_id=1",
                ('{"event":"FORGED_KEY_REGISTRATION"}',),
            )
        with self.assertRaisesRegex(PermissionError, "audit integrity failure"):
            self.registry.resolve_operator_public_key(
                operator_id="tamper-operator", now=11,
            )
        with self.assertRaisesRegex(PermissionError, "audit integrity failure"):
            self.registry.resolve_operator_key_record(
                operator_id="tamper-operator", now=11,
            )


    def test_external_checkpoint_detects_lifecycle_audit_rollback_and_tampering(self):
        external = SQLiteExternalCheckpointStore(
            database=str(Path(self.temp.name) / "external-checkpoint.sqlite3")
        )
        anchored_registry = SQLiteOperatorKeyLifecycleRegistry(
            database=str(Path(self.temp.name) / "anchored-keys.sqlite3"),
            external_checkpoint_store=external,
        )
        anchored_registry.register_operator_key(
            operator_id="anchored-operator", public_key=self.public_key, now=10,
        )
        checkpoint = anchored_registry.publish_lifecycle_checkpoint()
        self.assertEqual(checkpoint["event_count"], 1)
        self.assertEqual(
            anchored_registry.resolve_operator_public_key(
                operator_id="anchored-operator", now=11,
            ), self.public_key,
        )
        # A valid local chain that is older/newer than the independently
        # retained checkpoint must not silently authorize key resolution.
        next_key = Ed25519PrivateKey.generate().public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        anchored_registry.rotate_operator_key(
            operator_id="anchored-operator", public_key=next_key, now=20,
        )
        with self.assertRaisesRegex(PermissionError, "differs from its independent"):
            anchored_registry.resolve_operator_public_key(
                operator_id="anchored-operator", now=21,
            )
        anchored_registry.publish_lifecycle_checkpoint()
        self.assertEqual(
            anchored_registry.resolve_operator_public_key(
                operator_id="anchored-operator", now=21,
            ), next_key,
        )
        with sqlite3.connect(anchored_registry.database) as db:
            db.execute(
                "UPDATE operator_key_lifecycle_audit SET event_json=? WHERE event_id=1",
                ('{"event":"REWRITTEN_HISTORY"}',),
            )
        with self.assertRaisesRegex(PermissionError, "audit integrity failure"):
            anchored_registry.resolve_operator_public_key(
                operator_id="anchored-operator", now=22,
            )


    def test_signed_external_checkpoint_verifies_and_rejects_tampering(self):
        raw_store = SQLiteExternalCheckpointStore(
            database=str(Path(self.temp.name) / "signed-checkpoints.sqlite3")
        )
        checkpoint_private = Ed25519PrivateKey.generate()
        checkpoint_public = checkpoint_private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        signed_store = SignedExternalCheckpointStore(
            store=raw_store, signing_key=checkpoint_private,
            trusted_public_key=checkpoint_public, key_id="audit-anchor", key_version=1,
        )
        anchored = SQLiteOperatorKeyLifecycleRegistry(
            database=str(Path(self.temp.name) / "signed-operator-keys.sqlite3"),
            external_checkpoint_store=signed_store,
        )
        anchored.register_operator_key(
            operator_id="signed-anchor-operator", public_key=self.public_key, now=10,
        )
        anchored.publish_lifecycle_checkpoint()
        self.assertEqual(
            anchored.resolve_operator_public_key(
                operator_id="signed-anchor-operator", now=11,
            ), self.public_key,
        )
        with sqlite3.connect(raw_store.database) as db:
            row = db.execute(
                "SELECT checkpoint_json FROM external_audit_checkpoints WHERE singleton=1"
            ).fetchone()
            envelope = json.loads(row[0])
            envelope["head_hash"] = "f" * 64
            db.execute(
                "UPDATE external_audit_checkpoints SET checkpoint_json=? WHERE singleton=1",
                (json.dumps(envelope, sort_keys=True, separators=(",", ":")),),
            )
        with self.assertRaisesRegex(PermissionError, "signature verification failed"):
            anchored.resolve_operator_public_key(
                operator_id="signed-anchor-operator", now=12,
            )


    def test_signed_checkpoint_refuses_to_overwrite_tampered_retained_record(self):
        raw = SQLiteExternalCheckpointStore(
            database=str(Path(self.temp.name) / "tampered-retained-checkpoint.sqlite3")
        )
        private = Ed25519PrivateKey.generate()
        public = private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
        )
        signed = SignedExternalCheckpointStore(
            store=raw, signing_key=private, trusted_public_key=public,
            key_id="audit-anchor", key_version=1,
        )
        self.assertTrue(signed.put_if_newer({
            "event_count": 1, "head_hash": "1" * 64,
        }))
        with sqlite3.connect(raw.database) as db:
            row = db.execute(
                "SELECT checkpoint_json FROM external_audit_checkpoints WHERE singleton=1"
            ).fetchone()
            envelope = json.loads(row[0])
            envelope["head_hash"] = "f" * 64
            db.execute(
                "UPDATE external_audit_checkpoints SET checkpoint_json=? WHERE singleton=1",
                (json.dumps(envelope, sort_keys=True, separators=(",", ":")),),
            )
        with self.assertRaisesRegex(PermissionError, "signature verification failed"):
            signed.put_if_newer({"event_count": 2, "head_hash": "2" * 64})
        self.assertEqual(raw.get_latest()["event_count"], 1)

    def test_signed_checkpoint_key_rotation_preserves_old_verification_and_revocation(self):
        raw = SQLiteExternalCheckpointStore(
            database=str(Path(self.temp.name) / "rotation-checkpoints.sqlite3")
        )
        old_private = Ed25519PrivateKey.generate()
        old_public = old_private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
        )
        new_private = Ed25519PrivateKey.generate()
        new_public = new_private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
        )
        old_writer = SignedExternalCheckpointStore(
            store=raw, signing_key=old_private, trusted_public_key=old_public,
            key_id="checkpoint-key", key_version=1,
        )
        self.assertTrue(old_writer.put_if_newer({
            "event_count": 1, "head_hash": "1" * 64,
        }))
        rotated_writer = SignedExternalCheckpointStore(
            store=raw, signing_key=new_private, key_id="checkpoint-key",
            key_version=2,
            trusted_signers={
                ("checkpoint-key", 1): old_public,
                ("checkpoint-key", 2): new_public,
            },
        )
        self.assertEqual(rotated_writer.get_latest()["event_count"], 1)
        self.assertTrue(rotated_writer.put_if_newer({
            "event_count": 2, "head_hash": "2" * 64,
        }))
        self.assertEqual(rotated_writer.get_latest()["event_count"], 2)
        old_key_revoked = SignedExternalCheckpointStore(
            store=raw, signing_key=new_private, key_id="checkpoint-key",
            key_version=2,
            trusted_signers={
                ("checkpoint-key", 1): old_public,
                ("checkpoint-key", 2): new_public,
            },
            revoked_signers={("checkpoint-key", 1)},
        )
        self.assertEqual(old_key_revoked.get_latest()["event_count"], 2)

        old_only_raw = SQLiteExternalCheckpointStore(
            database=str(Path(self.temp.name) / "revoked-old-checkpoint.sqlite3")
        )
        self.assertTrue(SignedExternalCheckpointStore(
            store=old_only_raw, signing_key=old_private,
            trusted_public_key=old_public, key_id="checkpoint-key", key_version=1,
        ).put_if_newer({"event_count": 1, "head_hash": "3" * 64}))
        revoked_verifier = SignedExternalCheckpointStore(
            store=old_only_raw, signing_key=new_private, key_id="checkpoint-key",
            key_version=2,
            trusted_signers={
                ("checkpoint-key", 1): old_public,
                ("checkpoint-key", 2): new_public,
            },
            revoked_signers={("checkpoint-key", 1)},
        )
        with self.assertRaisesRegex(PermissionError, "unknown or revoked"):
            revoked_verifier.get_latest()


class DualControlApprovalVerifierTests(unittest.TestCase):
    def setUp(self):
        self.requester = "operator-requester"
        self.approver = "operator-approver"
        self.private_key = Ed25519PrivateKey.generate()
        self.verifier = Ed25519DualControlApprovalVerifier(
            trusted_operator_keys={
                self.approver: self.private_key.public_key().public_bytes(
                    encoding=serialization.Encoding.Raw,
                    format=serialization.PublicFormat.Raw,
                )
            }
        )
        self.authorization_id = "auth-dual-control-1"
        self.receipt_sha256 = "a" * 64

    def _approval(self):
        approval = {
            "schema_version": 1,
            "approval_id": "approval-1",
            "authorization_id": self.authorization_id,
            "receipt_sha256": self.receipt_sha256,
            "requester_id": self.requester,
            "approver_id": self.approver,
            "decision": "APPROVE_RECONCILIATION",
            "issued_at": 100,
            "expires_at": 200,
        }
        approval["signature"] = base64.b64encode(
            self.private_key.sign(_canonical(approval))
        ).decode("ascii")
        return approval

    def test_signed_receipt_and_receipt_bound_operator_approval_compose(self):
        receipt_private = Ed25519PrivateKey.generate()
        receipt_public = receipt_private.public_key()
        receipt_body = {
            "schema_version": 1, "target_id": "vault-east",
            "grant_id": "a" * 64, "operation": "RESTORE_BUNDLE",
            "requester_id": self.requester, "payload_sha256": "b" * 64,
            "outcome": "NOT_EXECUTED", "observed_at": 140,
        }
        receipt = dict(
            receipt_body,
            signature=base64.b64encode(
                receipt_private.sign(_canonical(receipt_body))
            ).decode("ascii"),
        )

        signature = base64.b64decode(receipt["signature"], validate=True)
        receipt_public.verify(signature, _canonical(receipt_body))
        receipt_digest = hashlib.sha256(_canonical(receipt)).hexdigest()

        approval = {
            "schema_version": 1, "approval_id": "approval-bound-to-receipt",
            "authorization_id": self.authorization_id,
            "receipt_sha256": receipt_digest,
            "requester_id": self.requester, "approver_id": self.approver,
            "decision": "APPROVE_RECONCILIATION",
            "issued_at": 100, "expires_at": 200,
        }
        approval["signature"] = base64.b64encode(
            self.private_key.sign(_canonical(approval))
        ).decode("ascii")

        self.assertTrue(self.verifier.verify(
            approval, authorization_id=self.authorization_id,
            receipt_sha256=receipt_digest, now=150,
        ))
        with self.assertRaisesRegex(PermissionError, "evidence binding"):
            self.verifier.verify(
                approval, authorization_id=self.authorization_id,
                receipt_sha256="f" * 64, now=150,
            )
        with self.assertRaisesRegex(PermissionError, "expired"):
            self.verifier.verify(
                approval, authorization_id=self.authorization_id,
                receipt_sha256=receipt_digest, now=201,
            )

    def test_valid_signed_approval_requires_distinct_trusted_approver(self):
        self.assertTrue(self.verifier.verify(
            self._approval(), authorization_id=self.authorization_id,
            receipt_sha256=self.receipt_sha256, now=150,
        ))

    def test_same_requester_and_approver_is_rejected(self):
        approval = self._approval()
        approval["requester_id"] = self.approver
        approval["signature"] = base64.b64encode(
            self.private_key.sign(_canonical({
                key: value for key, value in approval.items() if key != "signature"
            }))
        ).decode("ascii")
        with self.assertRaisesRegex(PermissionError, "distinct requester"):
            self.verifier.verify(
                approval, authorization_id=self.authorization_id,
                receipt_sha256=self.receipt_sha256, now=150,
            )

    def test_receipt_binding_and_expiry_are_enforced(self):
        approval = self._approval()
        with self.assertRaisesRegex(PermissionError, "evidence binding"):
            self.verifier.verify(
                approval, authorization_id=self.authorization_id,
                receipt_sha256="b" * 64, now=150,
            )
        with self.assertRaisesRegex(PermissionError, "expired"):
            self.verifier.verify(
                approval, authorization_id=self.authorization_id,
                receipt_sha256=self.receipt_sha256, now=201,
            )

    def test_future_dated_signed_approval_is_rejected(self):
        approval = self._approval()
        payload = {key: value for key, value in approval.items() if key != "signature"}
        payload["issued_at"] = 151
        approval = dict(
            payload,
            signature=base64.b64encode(
                self.private_key.sign(_canonical(payload))
            ).decode("ascii"),
        )
        with self.assertRaisesRegex(PermissionError, "invalid timestamps"):
            self.verifier.verify(
                approval, authorization_id=self.authorization_id,
                receipt_sha256=self.receipt_sha256, now=150,
            )

    def test_real_ed25519_approval_rejects_wrong_trusted_operator_key(self):
        approval = self._approval()
        wrong_private = Ed25519PrivateKey.generate()
        wrong_public = wrong_private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        verifier = Ed25519DualControlApprovalVerifier(
            trusted_operator_keys={self.approver: wrong_public},
        )
        with self.assertRaisesRegex(PermissionError, "signature is invalid"):
            verifier.verify(
                approval, authorization_id=self.authorization_id,
                receipt_sha256=self.receipt_sha256, now=150,
            )

    def test_tampered_approval_signature_is_rejected(self):
        approval = self._approval()
        approval["approval_id"] = "tampered-approval-id"
        with self.assertRaisesRegex(PermissionError, "signature is invalid"):
            self.verifier.verify(
                approval, authorization_id=self.authorization_id,
                receipt_sha256=self.receipt_sha256, now=150,
            )


class SingleUsePrivilegedExecutionAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.private = Ed25519PrivateKey.generate()
        self.public = self.private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
        )
        self.authority = SingleUsePrivilegedExecutionAuthorization(
            signing_key=self.private, trusted_public_key=self.public,
            database=Path(self.temp.name) / "execution-grants.sqlite3",
            key_id="execution-grant-test", key_version=1,
        )
        self.payload = {"restore_bundle_sha256": "a" * 64, "target": "recovery-test"}
        self.grant = self.authority.issue(
            operation="RESTORE_BUNDLE", payload=self.payload,
            requester_id="requester-a", approver_ids=["admin-a", "admin-b"],
            policy_version=4, trust_snapshot_id="b" * 64, now=100, ttl_seconds=20,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_external_adapter_reconciles_with_real_receipt_and_dual_control_signatures(self):
        grant_id = "e" * 64
        with sqlite3.connect(self.authority._database) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO consumed_execution_grants VALUES(?,?,?,?)",
                (grant_id, 101, "requester-a", "d" * 64),
            )
            db.execute(
                """INSERT INTO execution_grant_journal
                   (grant_id,state,started_at,updated_at,requester_id,payload_sha256,
                    outcome,quarantine_reason)
                   VALUES(?,?,?,?,?,?,NULL,?)""",
                (grant_id, "QUARANTINED", 101, 150, "requester-a", "d" * 64,
                 "PROCESS_CRASH_OR_INCOMPLETE_RECEIPT"),
            )
            intent = {
                "grant_id": grant_id, "operation": "RESTORE_BUNDLE",
                "requester_id": "requester-a", "payload_sha256": "d" * 64,
                "correlation_id": grant_id, "idempotency_key": grant_id,
            }
            db.execute(
                """INSERT INTO recovery_execution_outbox
                   (grant_id,correlation_id,state,intent_json,outcome,result_sha256,
                    created_at,updated_at)
                   VALUES(?,?, 'QUARANTINED', ?,NULL,NULL,101,150)""",
                (grant_id, grant_id, _canonical(intent).decode("utf-8")),
            )

        receipt_private = Ed25519PrivateKey.generate()
        receipt_public = receipt_private.public_key()
        receipt_body = {
            "schema_version": 1, "target_id": "vault-east",
            "idempotency_key": grant_id, "grant_id": grant_id,
            "operation": "RESTORE_BUNDLE", "requester_id": "requester-a",
            "payload_sha256": "d" * 64, "outcome": "NOT_EXECUTED",
            "observed_at": 160, "result_sha256": None,
            "key_id": "vault-receipt-key", "key_version": 1,
        }
        receipt = dict(
            receipt_body,
            signature=base64.b64encode(
                receipt_private.sign(_canonical(receipt_body))
            ).decode("ascii"),
        )

        def verify_receipt(value, *, target_id):
            if target_id != "vault-east":
                return False
            try:
                signature = base64.b64decode(value["signature"], validate=True)
                body = {key: item for key, item in value.items() if key != "signature"}
                receipt_public.verify(signature, _canonical(body))
                return True
            except (KeyError, ValueError, TypeError, InvalidSignature):
                return False

        approver_private = Ed25519PrivateKey.generate()
        approver_public = approver_private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        receipt_digest = hashlib.sha256(_canonical(receipt)).hexdigest()
        approval_body = {
            "schema_version": 1, "approval_id": "approval-e2e-1",
            "authorization_id": grant_id, "receipt_sha256": receipt_digest,
            "requester_id": "requester-a", "approver_id": "operator-b",
            "decision": "APPROVE_RECONCILIATION",
            "issued_at": 150, "expires_at": 200,
        }
        approval = dict(
            approval_body,
            signature=base64.b64encode(
                approver_private.sign(_canonical(approval_body))
            ).decode("ascii"),
        )
        dual_control = Ed25519DualControlApprovalVerifier(
            trusted_operator_keys={"operator-b": approver_public},
        )
        adapter = ExternalRecoveryEvidenceAdapter(
            query_status=lambda **kwargs: receipt,
            verify_receipt=verify_receipt,
            trusted_target_ids={"vault-east"},
        )

        result = adapter.reconcile(
            authority=self.authority, grant_id=grant_id,
            target_id="vault-east", operator_approval=approval,
            dual_control_verifier=lambda value, **kwargs: dual_control.verify(
                value, authorization_id=kwargs["grant_id"],
                receipt_sha256=kwargs["receipt_sha256"], now=kwargs["now"],
            ),
            now=170,
        )
        self.assertEqual(result["state"], "REAUTHORIZATION_REQUIRED")
        self.assertEqual(result["evidence_sha256"], receipt_digest)
        self.assertEqual(
            self.authority.get_outbox_state(grant_id)["state"],
            "REAUTHORIZATION_REQUIRED",
        )
        self.assertEqual(
            self.authority.verify_reconciliation_chain()["checked_events"], 1,
        )
        self.assertTrue(self.authority.verify_reconciliation_chain()["valid"])
        self.assertTrue(self.authority.verify_journal_consistency()["valid"])


    def test_external_adapter_reconciles_executed_outcome_with_real_signatures(self):
        grant_id = "f" * 64
        with sqlite3.connect(self.authority._database) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO consumed_execution_grants VALUES(?,?,?,?)",
                (grant_id, 101, "requester-a", "d" * 64),
            )
            db.execute(
                """INSERT INTO execution_grant_journal
                   (grant_id,state,started_at,updated_at,requester_id,payload_sha256,
                    outcome,quarantine_reason)
                   VALUES(?,?,?,?,?,?,NULL,?)""",
                (grant_id, "QUARANTINED", 101, 150, "requester-a", "d" * 64,
                 "PROCESS_CRASH_OR_INCOMPLETE_RECEIPT"),
            )
            intent = {
                "grant_id": grant_id, "operation": "RESTORE_BUNDLE",
                "requester_id": "requester-a", "payload_sha256": "d" * 64,
                "correlation_id": grant_id, "idempotency_key": grant_id,
            }
            db.execute(
                """INSERT INTO recovery_execution_outbox
                   (grant_id,correlation_id,state,intent_json,outcome,result_sha256,
                    created_at,updated_at)
                   VALUES(?,?, 'QUARANTINED', ?,NULL,NULL,101,150)""",
                (grant_id, grant_id, _canonical(intent).decode("utf-8")),
            )

        receipt_private = Ed25519PrivateKey.generate()
        receipt_public = receipt_private.public_key()
        receipt_body = {
            "schema_version": 1, "target_id": "vault-east",
            "idempotency_key": grant_id, "grant_id": grant_id,
            "operation": "RESTORE_BUNDLE", "requester_id": "requester-a",
            "payload_sha256": "d" * 64, "outcome": "EXECUTED",
            "observed_at": 160, "result_sha256": "9" * 64,
            "key_id": "vault-receipt-key", "key_version": 1,
        }
        receipt = dict(
            receipt_body,
            signature=base64.b64encode(
                receipt_private.sign(_canonical(receipt_body))
            ).decode("ascii"),
        )

        def verify_receipt(value, *, target_id):
            if target_id != "vault-east":
                return False
            try:
                signature = base64.b64decode(value["signature"], validate=True)
                body = {key: item for key, item in value.items() if key != "signature"}
                receipt_public.verify(signature, _canonical(body))
                return True
            except (KeyError, ValueError, TypeError, InvalidSignature):
                return False

        approver_private = Ed25519PrivateKey.generate()
        approver_public = approver_private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        receipt_digest = hashlib.sha256(_canonical(receipt)).hexdigest()
        approval_body = {
            "schema_version": 1, "approval_id": "approval-e2e-1",
            "authorization_id": grant_id, "receipt_sha256": receipt_digest,
            "requester_id": "requester-a", "approver_id": "operator-b",
            "decision": "APPROVE_RECONCILIATION",
            "issued_at": 150, "expires_at": 200,
        }
        approval = dict(
            approval_body,
            signature=base64.b64encode(
                approver_private.sign(_canonical(approval_body))
            ).decode("ascii"),
        )
        dual_control = Ed25519DualControlApprovalVerifier(
            trusted_operator_keys={"operator-b": approver_public},
        )
        adapter = ExternalRecoveryEvidenceAdapter(
            query_status=lambda **kwargs: receipt,
            verify_receipt=verify_receipt,
            trusted_target_ids={"vault-east"},
        )

        result = adapter.reconcile(
            authority=self.authority, grant_id=grant_id,
            target_id="vault-east", operator_approval=approval,
            dual_control_verifier=lambda value, **kwargs: dual_control.verify(
                value, authorization_id=kwargs["grant_id"],
                receipt_sha256=kwargs["receipt_sha256"], now=kwargs["now"],
            ),
            now=170,
        )
        self.assertEqual(result["state"], "RECONCILED_EXECUTED")
        self.assertEqual(result["evidence_sha256"], receipt_digest)
        outbox = self.authority.get_outbox_state(grant_id)
        self.assertEqual(outbox["state"], "RECONCILED_EXECUTED")
        self.assertEqual(outbox["result_sha256"], "9" * 64)
        with self.assertRaisesRegex(PermissionError, "Only a quarantined"):
            self.authority.reconcile_quarantined_execution(
                grant_id=grant_id, external_receipt=receipt,
                operator_approval=approval,
                external_receipt_verifier=lambda value: True,
                dual_control_verifier=lambda value, **kwargs: True, now=171,
            )
        chain = self.authority.verify_reconciliation_chain()
        self.assertEqual(chain["checked_events"], 1)
        self.assertTrue(chain["valid"])
        self.assertTrue(self.authority.verify_journal_consistency()["valid"])

    def test_exact_request_executes_once_and_returns_signed_receipt(self):
        calls = []
        result = self.authority.execute(
            grant=self.grant, operation="RESTORE_BUNDLE", payload=self.payload,
            authenticated_requester_id="requester-a", now=101,
            executor=lambda payload: calls.append(payload) or {"restored": True},
        )
        self.assertEqual(result["status"], "SUCCEEDED")
        self.assertEqual(calls, [self.payload])
        self.assertTrue(self.authority.verify_receipt(result["receipt"]))
        with self.assertRaisesRegex(PermissionError, "replay"):
            self.authority.execute(
                grant=self.grant, operation="RESTORE_BUNDLE", payload=self.payload,
                authenticated_requester_id="requester-a", now=102,
                executor=lambda payload: calls.append(payload) or {"restored": True},
            )
        self.assertEqual(len(calls), 1)

    def test_payload_operation_and_requester_substitution_are_rejected(self):
        altered = dict(self.payload, target="attacker-target")
        for kwargs in (
            {"operation": "DELETE_BACKUP", "payload": self.payload,
             "authenticated_requester_id": "requester-a"},
            {"operation": "RESTORE_BUNDLE", "payload": altered,
             "authenticated_requester_id": "requester-a"},
            {"operation": "RESTORE_BUNDLE", "payload": self.payload,
             "authenticated_requester_id": "requester-b"},
        ):
            with self.assertRaises(PermissionError):
                self.authority.execute(
                    grant=self.grant, now=101, executor=lambda payload: {"ok": True},
                    **kwargs,
                )

    def test_expired_or_tampered_grant_never_calls_executor(self):
        calls = []
        with self.assertRaisesRegex(PermissionError, "expired"):
            self.authority.execute(
                grant=self.grant, operation="RESTORE_BUNDLE", payload=self.payload,
                authenticated_requester_id="requester-a", now=120,
                executor=lambda payload: calls.append(payload),
            )
        tampered = dict(self.grant, policy_version=5)
        with self.assertRaisesRegex(PermissionError, "signature"):
            self.authority.execute(
                grant=tampered, operation="RESTORE_BUNDLE", payload=self.payload,
                authenticated_requester_id="requester-a", now=101,
                executor=lambda payload: calls.append(payload),
            )
        self.assertEqual(calls, [])

    def test_executor_failure_still_consumes_grant_and_emits_signed_receipt(self):
        result = self.authority.execute(
            grant=self.grant, operation="RESTORE_BUNDLE", payload=self.payload,
            authenticated_requester_id="requester-a", now=101,
            executor=lambda payload: (_ for _ in ()).throw(RuntimeError("simulated")),
        )
        self.assertEqual(result["status"], "FAILED")
        self.assertTrue(self.authority.verify_receipt(result["receipt"]))
        with self.assertRaisesRegex(PermissionError, "replay"):
            self.authority.execute(
                grant=self.grant, operation="RESTORE_BUNDLE", payload=self.payload,
                authenticated_requester_id="requester-a", now=102,
                executor=lambda payload: {"ok": True},
            )




    def test_successful_execution_persists_completed_outbox_and_result_digest(self):
        result = self.authority.execute(
            grant=self.grant, operation="RESTORE_BUNDLE", payload=self.payload,
            authenticated_requester_id="requester-a", now=101,
            executor=lambda payload: {"restored": True, "target": payload["target"]},
        )
        state = self.authority.get_outbox_state(result["receipt"]["grant_id"])
        self.assertEqual(state["state"], "COMPLETED")
        self.assertEqual(state["outcome"], "SUCCEEDED")
        self.assertEqual(
            state["result_sha256"],
            hashlib.sha256(_canonical({"restored": True, "target": "recovery-test"})).hexdigest(),
        )
        self.assertEqual(state["intent"]["payload_sha256"],
                         hashlib.sha256(_canonical(self.payload)).hexdigest())
        self.assertTrue(self.authority.verify_journal_consistency()["valid"])

    def test_failed_execution_persists_failed_outbox(self):
        result = self.authority.execute(
            grant=self.grant, operation="RESTORE_BUNDLE", payload=self.payload,
            authenticated_requester_id="requester-a", now=101,
            executor=lambda payload: (_ for _ in ()).throw(RuntimeError("simulated")),
        )
        state = self.authority.get_outbox_state(result["receipt"]["grant_id"])
        self.assertEqual(result["status"], "FAILED")
        self.assertEqual(state["state"], "FAILED")
        self.assertEqual(state["outcome"], "FAILED")
        self.assertTrue(self.authority.verify_journal_consistency()["valid"])

    def test_crash_incomplete_execution_quarantines_outbox_without_retry(self):
        with sqlite3.connect(self.authority._database) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO consumed_execution_grants VALUES(?,?,?,?)",
                ("c" * 64, 101, "requester-a", "d" * 64),
            )
            db.execute(
                """INSERT INTO execution_grant_journal
                   (grant_id,state,started_at,updated_at,requester_id,payload_sha256,
                    outcome,quarantine_reason)
                   VALUES(?,?,?,?,?,?,NULL,NULL)""",
                ("c" * 64, "EXECUTION_STARTED", 101, 101, "requester-a", "d" * 64),
            )
            intent = {"grant_id": "c" * 64, "operation": "RESTORE_BUNDLE",
                      "requester_id": "requester-a", "payload_sha256": "d" * 64,
                      "correlation_id": "c" * 64}
            db.execute(
                """INSERT INTO recovery_execution_outbox
                   (grant_id,correlation_id,state,intent_json,outcome,result_sha256,
                    created_at,updated_at)
                   VALUES(?,?, 'PENDING', ?,NULL,NULL,?,?)""",
                ("c" * 64, "c" * 64, _canonical(intent).decode("utf-8"), 101, 101),
            )
        report = self.authority.reconcile_incomplete(now=150)
        self.assertEqual(report["quarantined_count"], 1)
        self.assertFalse(report["automatic_retry"])
        self.assertEqual(self.authority.get_outbox_state("c" * 64)["state"], "QUARANTINED")
        self.assertTrue(self.authority.verify_journal_consistency()["valid"])

    def test_missing_outbox_row_fails_journal_consistency(self):
        result = self.authority.execute(
            grant=self.grant, operation="RESTORE_BUNDLE", payload=self.payload,
            authenticated_requester_id="requester-a", now=101,
            executor=lambda payload: {"restored": True},
        )
        with sqlite3.connect(self.authority._database) as db:
            db.execute("DELETE FROM recovery_execution_outbox WHERE grant_id=?",
                       (result["receipt"]["grant_id"],))
        report = self.authority.verify_journal_consistency()
        self.assertFalse(report["valid"])
        self.assertEqual(report["failures"][0]["reason"], "EXECUTION_OUTBOX_MISSING")




    def _quarantine_for_reconciliation(self, grant_id="e" * 64):
        with sqlite3.connect(self.authority._database) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO consumed_execution_grants VALUES(?,?,?,?)",
                       (grant_id, 101, "requester-a", "d" * 64))
            db.execute(
                """INSERT INTO execution_grant_journal
                   (grant_id,state,started_at,updated_at,requester_id,payload_sha256,
                    outcome,quarantine_reason)
                   VALUES(?,?,?,?,?,?,NULL,?)""",
                (grant_id, "QUARANTINED", 101, 150, "requester-a", "d" * 64,
                 "PROCESS_CRASH_OR_INCOMPLETE_RECEIPT"),
            )
            intent = {"grant_id": grant_id, "operation": "RESTORE_BUNDLE",
                      "requester_id": "requester-a", "payload_sha256": "d" * 64,
                      "correlation_id": "recovery-correlated-9"}
            db.execute(
                """INSERT INTO recovery_execution_outbox
                   (grant_id,correlation_id,state,intent_json,outcome,result_sha256,
                    created_at,updated_at)
                   VALUES(?,?, 'QUARANTINED', ?,NULL,NULL,101,150)""",
                (grant_id, "recovery-correlated-9", _canonical(intent).decode("utf-8")),
            )
        return grant_id

    def test_external_executed_receipt_and_dual_control_reconcile_without_retry(self):
        grant_id = self._quarantine_for_reconciliation()
        receipt = {"grant_id": grant_id, "operation": "RESTORE_BUNDLE",
                   "requester_id": "requester-a", "payload_sha256": "d" * 64,
                   "outcome": "EXECUTED", "observed_at": 160,
                   "result_sha256": "f" * 64}
        approvals = []
        def verify_approval(approval, *, grant_id, receipt_sha256, now):
            approvals.append((grant_id, receipt_sha256, now))
            return approval.get("approved") is True
        result = self.authority.reconcile_quarantined_execution(
            grant_id=grant_id, external_receipt=receipt,
            operator_approval={"approved": True},
            external_receipt_verifier=lambda value: value == receipt,
            dual_control_verifier=verify_approval, now=170,
        )
        self.assertEqual(result["state"], "RECONCILED_EXECUTED")
        self.assertFalse(result["automatic_retry"])
        self.assertEqual(approvals[0][0], grant_id)
        self.assertTrue(self.authority.verify_reconciliation_chain()["valid"])
        self.assertTrue(self.authority.verify_journal_consistency()["valid"])
        self.assertEqual(self.authority.get_outbox_state(grant_id)["result_sha256"], "f" * 64)

    def test_not_executed_requires_new_authorization_and_never_reopens_grant(self):
        grant_id = self._quarantine_for_reconciliation("a" * 64)
        receipt = {"grant_id": grant_id, "operation": "RESTORE_BUNDLE",
                   "requester_id": "requester-a", "payload_sha256": "d" * 64,
                   "outcome": "NOT_EXECUTED", "observed_at": 160}
        result = self.authority.reconcile_quarantined_execution(
            grant_id=grant_id, external_receipt=receipt,
            operator_approval={"approved": True},
            external_receipt_verifier=lambda value: True,
            dual_control_verifier=lambda approval, **kwargs: True, now=170,
        )
        self.assertEqual(result["state"], "REAUTHORIZATION_REQUIRED")
        self.assertFalse(result["automatic_retry"])
        self.assertEqual(self.authority.get_execution_state(grant_id)["state"], "QUARANTINED")
        self.assertEqual(self.authority.get_outbox_state(grant_id)["state"],
                         "REAUTHORIZATION_REQUIRED")
        self.assertTrue(self.authority.verify_journal_consistency()["valid"])

    def test_external_receipt_must_bind_exact_quarantined_intent(self):
        grant_id = self._quarantine_for_reconciliation("b" * 64)
        receipt = {"grant_id": grant_id, "operation": "DELETE_BACKUP",
                   "requester_id": "requester-a", "payload_sha256": "d" * 64,
                   "outcome": "EXECUTED", "observed_at": 160,
                   "result_sha256": "f" * 64}
        with self.assertRaisesRegex(PermissionError, "does not bind"):
            self.authority.reconcile_quarantined_execution(
                grant_id=grant_id, external_receipt=receipt,
                operator_approval={"approved": True},
                external_receipt_verifier=lambda value: True,
                dual_control_verifier=lambda approval, **kwargs: True, now=170,
            )

    def test_missing_or_invalid_dual_control_never_reconciles(self):
        grant_id = self._quarantine_for_reconciliation("b" * 64)
        receipt = {"grant_id": grant_id, "operation": "RESTORE_BUNDLE",
                   "requester_id": "requester-a", "payload_sha256": "d" * 64,
                   "outcome": "NOT_EXECUTED", "observed_at": 160}
        with self.assertRaisesRegex(PermissionError, "Dual-control"):
            self.authority.reconcile_quarantined_execution(
                grant_id=grant_id, external_receipt=receipt,
                operator_approval={"approved": False},
                external_receipt_verifier=lambda value: True,
                dual_control_verifier=lambda approval, **kwargs: False, now=170,
            )
        self.assertEqual(self.authority.get_outbox_state(grant_id)["state"], "QUARANTINED")


    def test_conflicting_receipt_replay_is_rejected_without_second_audit_event(self):
        grant_id = self._quarantine_for_reconciliation("c" * 64)
        first_receipt = {
            "grant_id": grant_id, "operation": "RESTORE_BUNDLE",
            "requester_id": "requester-a", "payload_sha256": "d" * 64,
            "outcome": "NOT_EXECUTED", "observed_at": 160,
        }
        common = dict(
            grant_id=grant_id, operator_approval={"approved": True},
            external_receipt_verifier=lambda value: True,
            dual_control_verifier=lambda approval, **values: True, now=170,
        )
        first = self.authority.reconcile_quarantined_execution(
            external_receipt=first_receipt, **common,
        )
        self.assertEqual(first["state"], "REAUTHORIZATION_REQUIRED")

        conflicting_receipt = dict(
            first_receipt, outcome="EXECUTED", result_sha256="f" * 64,
        )
        with self.assertRaisesRegex(PermissionError, "Only a quarantined"):
            self.authority.reconcile_quarantined_execution(
                external_receipt=conflicting_receipt, **common,
            )

        self.assertEqual(
            self.authority.get_outbox_state(grant_id)["state"],
            "REAUTHORIZATION_REQUIRED",
        )
        self.assertEqual(
            self.authority.verify_reconciliation_chain()["checked_events"], 1,
        )
        self.assertTrue(self.authority.verify_reconciliation_chain()["valid"])
        self.assertTrue(self.authority.verify_journal_consistency()["valid"])

    def test_duplicate_reconciliation_is_rejected_after_first_commit(self):
        grant_id = self._quarantine_for_reconciliation("e" * 64)
        receipt = {"grant_id": grant_id, "operation": "RESTORE_BUNDLE",
                   "requester_id": "requester-a", "payload_sha256": "d" * 64,
                   "outcome": "NOT_EXECUTED", "observed_at": 160}
        kwargs = dict(
            grant_id=grant_id, external_receipt=receipt,
            operator_approval={"approved": True},
            external_receipt_verifier=lambda value: True,
            dual_control_verifier=lambda approval, **values: True, now=170,
        )
        first = self.authority.reconcile_quarantined_execution(**kwargs)
        self.assertEqual(first["state"], "REAUTHORIZATION_REQUIRED")
        with self.assertRaisesRegex(PermissionError, "Only a quarantined"):
            self.authority.reconcile_quarantined_execution(**kwargs)
        self.assertTrue(self.authority.verify_reconciliation_chain()["valid"])
        self.assertEqual(self.authority.get_outbox_state(grant_id)["state"],
                         "REAUTHORIZATION_REQUIRED")


class RecoveryExecutionStateMachineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.service = IndependentWitnessService(
            database=Path(self.temp.name) / "recovery-state.sqlite",
            key_id="recovery-state-test", signing_key=Ed25519PrivateKey.generate(),
        )
        self.bundle = {"checkpoint": {"sequence": 9, "current_root_sha256": "c" * 64}}
        self.digest = self.service.consume_dual_control_recovery_authorization

    def tearDown(self):
        self.temp.cleanup()

    def _consume(self, authorization_id="recovery-auth-1"):
        digest = __import__(
            "ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service",
            fromlist=["_bundle_digest"],
        )._bundle_digest(self.bundle)
        authorization = {
            "authorization_id": authorization_id,
            "expires_at": 500,
            "approvals": [
                {"authority_id": "authority-a", "bundle_sha256": digest,
                 "sequence": 9, "expires_at": 500, "approved_at": 90,
                 "signature": f"approval-a:{authorization_id}"},
                {"authority_id": "authority-b", "bundle_sha256": digest,
                 "sequence": 9, "expires_at": 500, "approved_at": 91,
                 "signature": f"approval-b:{authorization_id}"},
            ],
        }
        return self.service.consume_dual_control_recovery_authorization(
            authorization=authorization, bundle=self.bundle,
            approval_verifier=lambda _approval: True, now=100,
        )

    def test_execution_requires_consumed_authorization_for_exact_bundle(self):
        with self.assertRaisesRegex(PermissionError, "consumed authorization"):
            self.service.begin_recovery_execution(
                authorization_id="not-consumed", bundle=self.bundle,
                idempotency_key="idem-1", now=101,
            )

    def test_execution_start_rejects_expired_consumed_authorization(self):
        self._consume()
        with sqlite3.connect(self.service.database) as db:
            db.execute(
                "UPDATE consumed_recovery_authorizations SET expires_at=? "
                "WHERE authorization_id=?",
                (100, "recovery-auth-1"),
            )
        with self.assertRaisesRegex(PermissionError, "has expired"):
            self.service.begin_recovery_execution(
                authorization_id="recovery-auth-1", bundle=self.bundle,
                idempotency_key="expired-idem", now=101,
            )

    def test_execution_started_then_completed_is_durable(self):
        self._consume()
        started = self.service.begin_recovery_execution(
            authorization_id="recovery-auth-1", bundle=self.bundle,
            idempotency_key="idem-1", now=101,
        )
        self.assertEqual(started["state"], "EXECUTION_STARTED")
        completed = self.service.complete_recovery_execution(
            authorization_id="recovery-auth-1", bundle=self.bundle,
            result_digest="d" * 64, now=102,
        )
        self.assertEqual(completed["state"], "EXECUTED")
        self.assertEqual(
            self.service.get_recovery_execution_state(
                authorization_id="recovery-auth-1"
            )["result_digest"], "d" * 64,
        )

    def test_duplicate_start_is_rejected_and_cannot_reexecute(self):
        self._consume()
        self.service.begin_recovery_execution(
            authorization_id="recovery-auth-1", bundle=self.bundle,
            idempotency_key="idem-1", now=101,
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.service.begin_recovery_execution(
                authorization_id="recovery-auth-1", bundle=self.bundle,
                idempotency_key="idem-1", now=102,
            )

    def test_bundle_substitution_after_authorization_is_rejected(self):
        self._consume()
        changed = {"checkpoint": {"sequence": 9, "current_root_sha256": "e" * 64}}
        with self.assertRaisesRegex(PermissionError, "exact bundle"):
            self.service.begin_recovery_execution(
                authorization_id="recovery-auth-1", bundle=changed,
                idempotency_key="idem-1", now=101,
            )

    def test_interrupted_execution_is_quarantined_and_cannot_complete(self):
        self._consume()
        self.service.begin_recovery_execution(
            authorization_id="recovery-auth-1", bundle=self.bundle,
            idempotency_key="idem-1", now=101,
        )
        quarantined = self.service.require_recovery_reconciliation(
            authorization_id="recovery-auth-1",
            reason="process interrupted during restore", now=102,
        )
        self.assertEqual(quarantined["state"], "REQUIRES_RECONCILIATION")
        persisted = self.service.get_recovery_execution_state(
            authorization_id="recovery-auth-1"
        )
        self.assertEqual(
            persisted["reconciliation_reason"],
            "process interrupted during restore",
        )
        with self.assertRaisesRegex(PermissionError, "not in EXECUTION_STARTED"):
            self.service.complete_recovery_execution(
                authorization_id="recovery-auth-1", bundle=self.bundle,
                result_digest="f" * 64, now=103,
            )

    def test_startup_reconciliation_quarantines_all_incomplete_records_and_is_idempotent(self):
        self._consume("interrupted-auth-a")
        self._consume("interrupted-auth-b")
        for authorization_id, idem in (
            ("interrupted-auth-a", "idem-a"),
            ("interrupted-auth-b", "idem-b"),
        ):
            self.service.begin_recovery_execution(
                authorization_id=authorization_id, bundle=self.bundle,
                idempotency_key=idem, now=101,
            )
        # A completed operation must not be changed by restart reconciliation.
        self._consume("completed-auth")
        self.service.begin_recovery_execution(
            authorization_id="completed-auth", bundle=self.bundle,
            idempotency_key="idem-completed", now=101,
        )
        self.service.complete_recovery_execution(
            authorization_id="completed-auth", bundle=self.bundle,
            result_digest="d" * 64, now=102,
        )

        result = self.service.quarantine_incomplete_recovery_executions(now=110)
        self.assertEqual(result["quarantined_count"], 2)
        self.assertEqual(
            {item["authorization_id"] for item in result["executions"]},
            {"interrupted-auth-a", "interrupted-auth-b"},
        )
        for authorization_id in ("interrupted-auth-a", "interrupted-auth-b"):
            self.assertEqual(
                self.service.get_recovery_execution_state(
                    authorization_id=authorization_id
                )["state"],
                "REQUIRES_RECONCILIATION",
            )
        self.assertEqual(
            self.service.get_recovery_execution_state(
                authorization_id="completed-auth"
            )["state"],
            "EXECUTED",
        )
        second = self.service.quarantine_incomplete_recovery_executions(now=111)
        self.assertEqual(second["quarantined_count"], 0)

    def test_startup_reconciliation_rejects_invalid_clock_and_reason(self):
        with self.assertRaises(ValueError):
            self.service.quarantine_incomplete_recovery_executions(now=True)
        with self.assertRaises(ValueError):
            self.service.quarantine_incomplete_recovery_executions(now=1, reason=" ")

    def test_reconciliation_quarantine_prevents_late_completion(self):
        self._consume()
        self.service.begin_recovery_execution(
            authorization_id="recovery-auth-1", bundle=self.bundle,
            idempotency_key="idem-1", now=101,
        )
        self.service.quarantine_incomplete_recovery_executions(now=102)
        with self.assertRaisesRegex(PermissionError, "not in EXECUTION_STARTED"):
            self.service.complete_recovery_execution(
                authorization_id="recovery-auth-1", bundle=self.bundle,
                result_digest="e" * 64, now=103,
            )

    def _quarantine_one_execution(self):
        self._consume("reconcile-auth")
        self.service.begin_recovery_execution(
            authorization_id="reconcile-auth", bundle=self.bundle,
            idempotency_key="reconcile-idem", now=101,
        )
        self.service.quarantine_incomplete_recovery_executions(now=102)

    def test_reconciliation_requires_verified_receipt_and_operator_approval(self):
        self._quarantine_one_execution()
        receipt = {
            "authorization_id": "reconcile-auth",
            "bundle_sha256": __import__(
                "ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service",
                fromlist=["_bundle_digest"],
            )._bundle_digest(self.bundle),
            "idempotency_key": "reconcile-idem",
            "outcome": "EXECUTED", "observed_at": 103,
            "result_digest": "a" * 64,
        }
        with self.assertRaisesRegex(PermissionError, "receipt verification"):
            self.service.reconcile_recovery_execution(
                authorization_id="reconcile-auth", receipt=receipt,
                operator_approval={"approval_id": "operator-1"},
                receipt_verifier=lambda value: False,
                operator_approval_verifier=lambda value: True, now=104,
            )
        with self.assertRaisesRegex(PermissionError, "operator reconciliation approval"):
            self.service.reconcile_recovery_execution(
                authorization_id="reconcile-auth", receipt=receipt,
                operator_approval={"approval_id": "operator-1"},
                receipt_verifier=lambda value: True,
                operator_approval_verifier=lambda value: False, now=104,
            )
        result = self.service.reconcile_recovery_execution(
            authorization_id="reconcile-auth", receipt=receipt,
            operator_approval={"approval_id": "operator-1"},
            receipt_verifier=lambda value: True,
            operator_approval_verifier=lambda value: True, now=104,
        )
        self.assertEqual(result["state"], "EXECUTED")
        self.assertEqual(
            self.service.get_recovery_execution_state(
                authorization_id="reconcile-auth"
            )["result_digest"], "a" * 64,
        )
        audit = self.service.verify_recovery_execution_reconciliation_audit()
        self.assertTrue(audit["valid"])
        self.assertEqual(audit["events_verified"], 1)
        with self.assertRaisesRegex(PermissionError, "Only a quarantined"):
            self.service.reconcile_recovery_execution(
                authorization_id="reconcile-auth", receipt=receipt,
                operator_approval={"approval_id": "operator-1"},
                receipt_verifier=lambda value: True,
                operator_approval_verifier=lambda value: True, now=105,
            )

    def test_integrated_dual_control_reconciliation_accepts_valid_bound_signature(self):
        self._quarantine_one_execution()
        private_key = Ed25519PrivateKey.generate()
        verifier = Ed25519DualControlApprovalVerifier(
            trusted_operator_keys={
                "independent-approver": private_key.public_key().public_bytes(
                    encoding=serialization.Encoding.Raw,
                    format=serialization.PublicFormat.Raw,
                )
            }
        )
        receipt = {
            "authorization_id": "reconcile-auth",
            "bundle_sha256": __import__(
                "ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service",
                fromlist=["_bundle_digest"],
            )._bundle_digest(self.bundle),
            "idempotency_key": "reconcile-idem",
            "outcome": "EXECUTED", "observed_at": 103,
            "result_digest": "c" * 64,
        }
        receipt_digest = hashlib.sha256(_canonical(receipt)).hexdigest()
        approval = {
            "schema_version": 1, "approval_id": "approval-integrated",
            "authorization_id": "reconcile-auth",
            "receipt_sha256": receipt_digest,
            "requester_id": "requesting-operator",
            "approver_id": "independent-approver",
            "decision": "APPROVE_RECONCILIATION",
            "issued_at": 100, "expires_at": 200,
        }
        approval["signature"] = base64.b64encode(
            private_key.sign(_canonical(approval))
        ).decode("ascii")
        result = self.service.reconcile_recovery_execution_with_dual_control(
            authorization_id="reconcile-auth", receipt=receipt,
            operator_approval=approval, receipt_verifier=lambda value: True,
            approval_verifier=verifier, now=104,
        )
        self.assertEqual(result["state"], "EXECUTED")
        self.assertEqual(
            self.service.verify_recovery_execution_reconciliation_audit()["events_verified"],
            1,
        )

    def test_integrated_dual_control_reconciliation_rejects_receipt_substitution(self):
        self._quarantine_one_execution()
        private_key = Ed25519PrivateKey.generate()
        verifier = Ed25519DualControlApprovalVerifier(
            trusted_operator_keys={
                "independent-approver": private_key.public_key().public_bytes(
                    encoding=serialization.Encoding.Raw,
                    format=serialization.PublicFormat.Raw,
                )
            }
        )
        receipt = {
            "authorization_id": "reconcile-auth",
            "bundle_sha256": __import__(
                "ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service",
                fromlist=["_bundle_digest"],
            )._bundle_digest(self.bundle),
            "idempotency_key": "reconcile-idem",
            "outcome": "EXECUTED", "observed_at": 103,
            "result_digest": "d" * 64,
        }
        approval = {
            "schema_version": 1, "approval_id": "approval-substitution",
            "authorization_id": "reconcile-auth",
            "receipt_sha256": "0" * 64,
            "requester_id": "requesting-operator",
            "approver_id": "independent-approver",
            "decision": "APPROVE_RECONCILIATION",
            "issued_at": 100, "expires_at": 200,
        }
        approval["signature"] = base64.b64encode(
            private_key.sign(_canonical(approval))
        ).decode("ascii")
        with self.assertRaisesRegex(PermissionError, "evidence binding"):
            self.service.reconcile_recovery_execution_with_dual_control(
                authorization_id="reconcile-auth", receipt=receipt,
                operator_approval=approval, receipt_verifier=lambda value: True,
                approval_verifier=verifier, now=104,
            )
        self.assertEqual(
            self.service.get_recovery_execution_state(
                authorization_id="reconcile-auth"
            )["state"], "REQUIRES_RECONCILIATION",
        )

    def test_confirmed_non_execution_requires_fresh_authorization(self):
        self._quarantine_one_execution()
        receipt = {
            "authorization_id": "reconcile-auth",
            "bundle_sha256": __import__(
                "ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service",
                fromlist=["_bundle_digest"],
            )._bundle_digest(self.bundle),
            "idempotency_key": "reconcile-idem",
            "outcome": "NOT_EXECUTED", "observed_at": 103,
        }
        result = self.service.reconcile_recovery_execution(
            authorization_id="reconcile-auth", receipt=receipt,
            operator_approval={"approval_id": "operator-2"},
            receipt_verifier=lambda value: True,
            operator_approval_verifier=lambda value: True, now=104,
        )
        self.assertEqual(result["state"], "REAUTHORIZATION_REQUIRED")
        self.assertEqual(
            self.service.get_recovery_execution_state(
                authorization_id="reconcile-auth"
            )["state"], "REQUIRES_RECONCILIATION",
        )
        self.assertEqual(
            self.service.verify_recovery_execution_reconciliation_audit()["events_verified"],
            1,
        )

    def test_completion_cannot_be_called_without_start(self):
        self._consume()
        with self.assertRaisesRegex(PermissionError, "No matching started"):
            self.service.complete_recovery_execution(
                authorization_id="recovery-auth-1", bundle=self.bundle,
                result_digest="a" * 64, now=101,
            )


    def _valid_attestation(self, key_registry):
        import hashlib
        import json
        payload = {
            "schema_version": 1,
            "bundle_sha256": __import__(
                "ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service",
                fromlist=["_bundle_digest"],
            )._bundle_digest(self.bundle),
            "sequence": 9,
            "witnessed_at": 101,
            "nonce": "one-time-witness-nonce",
            "key_id": "witness-key",
            "key_version": 1,
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        return {
            **payload,
            "signature": base64.b64encode(b"x" * 64).decode(),
        }

    def test_protected_orchestrator_runs_all_gates_before_executor(self):
        self._consume()
        class Registry:
            def verify_checkpoint_signature(self, **kwargs):
                self.verified = kwargs
        registry = Registry()
        calls = []
        result = self.service.execute_protected_recovery(
            authorization_id="recovery-auth-1", bundle=self.bundle,
            idempotency_key="protected-idem", now=101,
            attestation=self._valid_attestation(registry),
            witness_key_registry=registry,
            external_checkpoint_verifier=lambda *args: calls.append("external") or True,
            tsa_freshness_verifier=lambda *args: calls.append("tsa") or True,
            joint_security_reconciliation_verifier=lambda *args: calls.append("joint") or {"status": "READY"},
            executor=lambda **kwargs: calls.append("executor") or {"restored": True},
        )
        self.assertEqual(result["state"], "EXECUTED")
        self.assertEqual(calls, ["external", "tsa", "joint", "executor"])
        self.assertEqual(
            self.service.get_recovery_execution_state(
                authorization_id="recovery-auth-1"
            )["state"], "EXECUTED",
        )


    def test_protected_orchestrator_blocks_executor_when_joint_reconciliation_is_not_ready(self):
        self._consume()
        class Registry:
            def verify_checkpoint_signature(self, **kwargs):
                return None
        executor_calls = []
        with self.assertRaisesRegex(PermissionError, "not READY"):
            self.service.execute_protected_recovery(
                authorization_id="recovery-auth-1", bundle=self.bundle,
                idempotency_key="joint-blocked-idem", now=101,
                attestation=self._valid_attestation(Registry()),
                witness_key_registry=Registry(),
                external_checkpoint_verifier=lambda *args: True,
                tsa_freshness_verifier=lambda *args: True,
                joint_security_reconciliation_verifier=lambda *args: {"status": "BLOCKED"},
                executor=lambda **kwargs: executor_calls.append(kwargs),
            )
        self.assertEqual(executor_calls, [])
        self.assertIsNone(self.service.get_recovery_execution_state(
            authorization_id="recovery-auth-1"
        ))


    def test_protected_orchestrator_blocks_executor_when_external_gate_fails(self):
        self._consume()
        class Registry:
            def verify_checkpoint_signature(self, **kwargs):
                return None
        executor_calls = []
        with self.assertRaisesRegex(PermissionError, "External recovery checkpoint"):
            self.service.execute_protected_recovery(
                authorization_id="recovery-auth-1", bundle=self.bundle,
                idempotency_key="blocked-idem", now=101,
                attestation=self._valid_attestation(Registry()),
                witness_key_registry=Registry(),
                external_checkpoint_verifier=lambda *args: False,
                tsa_freshness_verifier=lambda *args: True,
                joint_security_reconciliation_verifier=lambda *args: {"status": "READY"},
                executor=lambda **kwargs: executor_calls.append(kwargs),
            )
        self.assertEqual(executor_calls, [])
        self.assertIsNone(self.service.get_recovery_execution_state(
            authorization_id="recovery-auth-1"
        ))

    def test_protected_orchestrator_blocks_executor_when_tsa_gate_fails(self):
        self._consume()
        class Registry:
            def verify_checkpoint_signature(self, **kwargs):
                return None
        executor_calls = []
        with self.assertRaisesRegex(PermissionError, "TSA freshness"):
            self.service.execute_protected_recovery(
                authorization_id="recovery-auth-1", bundle=self.bundle,
                idempotency_key="tsa-blocked-idem", now=101,
                attestation=self._valid_attestation(Registry()),
                witness_key_registry=Registry(),
                external_checkpoint_verifier=lambda *args: True,
                tsa_freshness_verifier=lambda *args: False,
                joint_security_reconciliation_verifier=lambda *args: {"status": "READY"},
                executor=lambda **kwargs: executor_calls.append(kwargs),
            )
        self.assertEqual(executor_calls, [])
        self.assertIsNone(self.service.get_recovery_execution_state(
            authorization_id="recovery-auth-1"
        ))

    def test_protected_orchestrator_rejects_future_dated_witness_attestation(self):
        self._consume()
        class Registry:
            def verify_checkpoint_signature(self, **kwargs):
                return None
        attestation = self._valid_attestation(Registry())
        attestation["witnessed_at"] = 102
        executor_calls = []
        with self.assertRaisesRegex(PermissionError, "timestamp"):
            self.service.execute_protected_recovery(
                authorization_id="recovery-auth-1", bundle=self.bundle,
                idempotency_key="future-witness-idem", now=101,
                attestation=attestation, witness_key_registry=Registry(),
                external_checkpoint_verifier=lambda *args: True,
                tsa_freshness_verifier=lambda *args: True,
                joint_security_reconciliation_verifier=lambda *args: {"status": "READY"},
                executor=lambda **kwargs: executor_calls.append(kwargs),
            )
        self.assertEqual(executor_calls, [])
        self.assertIsNone(self.service.get_recovery_execution_state(
            authorization_id="recovery-auth-1"
        ))

    def test_protected_orchestrator_rejects_attestation_sequence_mismatch(self):
        self._consume()
        class Registry:
            def verify_checkpoint_signature(self, **kwargs):
                return None
        attestation = self._valid_attestation(Registry())
        attestation["sequence"] = 8
        executor_calls = []
        with self.assertRaisesRegex(PermissionError, "sequence"):
            self.service.execute_protected_recovery(
                authorization_id="recovery-auth-1", bundle=self.bundle,
                idempotency_key="sequence-mismatch-idem", now=101,
                attestation=attestation, witness_key_registry=Registry(),
                external_checkpoint_verifier=lambda *args: True,
                tsa_freshness_verifier=lambda *args: True,
                joint_security_reconciliation_verifier=lambda *args: {"status": "READY"},
                executor=lambda **kwargs: executor_calls.append(kwargs),
            )
        self.assertEqual(executor_calls, [])
        self.assertIsNone(self.service.get_recovery_execution_state(
            authorization_id="recovery-auth-1"
        ))

    def test_typed_protected_recovery_facade_requires_exact_request_type(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import (
            ProtectedRecoveryFacade, RecoveryExecutionRequest,
        )
        facade = ProtectedRecoveryFacade(
            witness_service=self.service,
            witness_key_registry=object(),
            external_checkpoint_verifier=lambda *args: True,
            tsa_freshness_verifier=lambda *args: True,
            joint_security_reconciliation_verifier=lambda *args: {"status": "READY"},
            restore_executor=lambda **kwargs: {"restored": True},
        )
        with self.assertRaisesRegex(TypeError, "RecoveryExecutionRequest"):
            facade.execute({"authorization_id": "not-typed"})
        self.assertTrue(RecoveryExecutionRequest.__dataclass_params__.frozen)

    def test_typed_protected_recovery_facade_delegates_only_through_witness(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import (
            ProtectedRecoveryFacade, RecoveryExecutionRequest,
        )
        self._consume()
        class Registry:
            def verify_checkpoint_signature(self, **kwargs):
                return None
        registry = Registry()
        facade = ProtectedRecoveryFacade(
            witness_service=self.service,
            witness_key_registry=registry,
            external_checkpoint_verifier=lambda *args: True,
            tsa_freshness_verifier=lambda *args: True,
            joint_security_reconciliation_verifier=lambda *args: {"status": "READY"},
            restore_executor=lambda **kwargs: {"restored": True},
        )
        result = facade.execute(RecoveryExecutionRequest(
            authorization_id="recovery-auth-1", bundle=self.bundle,
            idempotency_key="facade-idem", now=101,
            attestation=self._valid_attestation(registry),
        ))
        self.assertEqual(result["state"], "EXECUTED")

    def test_protected_orchestrator_quarantines_executor_failure(self):
        self._consume()
        class Registry:
            def verify_checkpoint_signature(self, **kwargs):
                return None
        with self.assertRaisesRegex(RuntimeError, "restore crashed"):
            self.service.execute_protected_recovery(
                authorization_id="recovery-auth-1", bundle=self.bundle,
                idempotency_key="crash-idem", now=101,
                attestation=self._valid_attestation(Registry()),
                witness_key_registry=Registry(),
                external_checkpoint_verifier=lambda *args: True,
                tsa_freshness_verifier=lambda *args: True,
                joint_security_reconciliation_verifier=lambda *args: {"status": "READY"},
                executor=lambda **kwargs: (_ for _ in ()).throw(RuntimeError("restore crashed")),
            )
        state = self.service.get_recovery_execution_state(
            authorization_id="recovery-auth-1"
        )
        self.assertEqual(state["state"], "REQUIRES_RECONCILIATION")

    def test_execution_state_survives_service_restart(self):
        self._consume()
        self.service.begin_recovery_execution(
            authorization_id="recovery-auth-1", bundle=self.bundle,
            idempotency_key="durable-idem-1", now=101,
        )
        database = self.service.database
        signing_key = self.service.signing_key
        self.service = IndependentWitnessService(
            database=database, key_id="recovery-state-test",
            signing_key=signing_key,
        )
        recovered = self.service.get_recovery_execution_state(
            authorization_id="recovery-auth-1"
        )
        self.assertIsNotNone(recovered)
        self.assertEqual(recovered["state"], "EXECUTION_STARTED")
        self.assertEqual(recovered["idempotency_key"], "durable-idem-1")

    def test_idempotency_key_is_unique_across_authorizations(self):
        self._consume("recovery-auth-1")
        self._consume("recovery-auth-2")
        self.service.begin_recovery_execution(
            authorization_id="recovery-auth-1", bundle=self.bundle,
            idempotency_key="globally-unique-idem", now=101,
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.service.begin_recovery_execution(
                authorization_id="recovery-auth-2", bundle=self.bundle,
                idempotency_key="globally-unique-idem", now=102,
            )


if __name__ == "__main__":
    unittest.main()


class DualControlPolicyAdministrationGatewayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.registry = SQLiteRecoveryAuthorizationPolicyRegistry(
            database=str(Path(self.temp.name) / "policy.sqlite3"))
        self.private = {
            "admin-a": Ed25519PrivateKey.generate(),
            "admin-b": Ed25519PrivateKey.generate(),
        }
        self.gateway = DualControlPolicyAdministrationGateway(
            policy_registry=self.registry,
            trusted_admin_public_keys={
                name:key.public_key().public_bytes(
                    encoding=serialization.Encoding.Raw,
                    format=serialization.PublicFormat.Raw)
                for name,key in self.private.items()
            },
            replay_database=str(Path(self.temp.name) / "admin-replay.sqlite3"))

    def _approvals(self, action, payload, ids=("approval-a", "approval-b")):
        digest = hashlib.sha256(_canonical(payload)).hexdigest()
        result = []
        for (admin_id, key), approval_id in zip(self.private.items(), ids):
            approval = {"admin_id":admin_id,"approval_id":approval_id,
                        "action":action,"payload_sha256":digest,
                        "issued_at":100,"expires_at":200}
            approval["signature"] = base64.b64encode(
                key.sign(_canonical(approval))).decode("ascii")
            result.append(approval)
        return result

    def test_policy_activation_requires_two_distinct_signed_admins(self):
        payload = {"max_risk":"HIGH","expires_at":500,"now":120,
                   "reason":"dual approved policy"}
        policy = self.gateway.activate_policy(
            **payload, approvals=self._approvals("ACTIVATE_POLICY", payload))
        self.assertEqual(policy["version"], 1)
        self.assertTrue(self.registry.evaluate(
            version=1, risk_level="HIGH", now=130)["allowed"])

    def test_policy_admin_approval_replay_is_rejected(self):
        payload = {"max_risk":"MEDIUM","expires_at":500,"now":120,
                   "reason":"first activation"}
        approvals = self._approvals("ACTIVATE_POLICY", payload)
        self.gateway.activate_policy(**payload, approvals=approvals)
        second = {"max_risk":"LOW","expires_at":600,"now":130,
                  "reason":"second activation"}
        with self.assertRaisesRegex(PermissionError, "replay"):
            self.gateway.activate_policy(
                **second, approvals=self._approvals(
                    "ACTIVATE_POLICY", second,
                    ids=("approval-a","approval-c")))

    def test_policy_admin_payload_tampering_is_rejected(self):
        payload = {"max_risk":"LOW","expires_at":500,"now":120,
                   "reason":"approved"}
        approvals = self._approvals("ACTIVATE_POLICY", payload)
        approvals[0]["payload_sha256"] = "0" * 64
        with self.assertRaises(PermissionError):
            self.gateway.activate_policy(**payload, approvals=approvals)

    def test_disable_and_emergency_stop_require_dual_control(self):
        payload = {"max_risk":"HIGH","expires_at":500,"now":120,"reason":"initial"}
        self.gateway.activate_policy(**payload,
            approvals=self._approvals("ACTIVATE_POLICY", payload))
        disable = {"version":1,"now":130,"reason":"retire policy"}
        self.assertTrue(self.gateway.disable_policy(**disable,
            approvals=self._approvals("DISABLE_POLICY", disable,
                ids=("disable-a","disable-b"))))
        stop = {"now":140,"reason":"incident response"}
        self.gateway.activate_emergency_stop(**stop,
            approvals=self._approvals("ACTIVATE_EMERGENCY_STOP", stop,
                ids=("stop-a","stop-b")))
        with self.assertRaises(PermissionError):
            self.registry.evaluate(version=1, risk_level="LOW", now=141)
        self.assertFalse(hasattr(self.gateway, "deactivate_emergency_stop"))

    def test_single_or_duplicate_administrator_is_rejected(self):
        payload = {"max_risk":"HIGH","expires_at":500,"now":120,"reason":"reject"}
        approvals = self._approvals("ACTIVATE_POLICY", payload)
        approvals[1] = dict(approvals[0], approval_id="different-id")
        with self.assertRaises(PermissionError):
            self.gateway.activate_policy(**payload, approvals=approvals)

    def test_policy_gateway_uses_active_operator_key_version(self):
        lifecycle = SQLiteOperatorKeyLifecycleRegistry(
            database=str(Path(self.temp.name) / "admin-key-lifecycle.sqlite3"))
        keypairs = dict(self.private)
        versions = {}
        for admin_id, key in keypairs.items():
            versions[admin_id] = lifecycle.register_operator_key(
                operator_id=admin_id,
                public_key=key.public_key().public_bytes(
                    encoding=serialization.Encoding.Raw,
                    format=serialization.PublicFormat.Raw),
                now=90)["key_version"]
        gateway = DualControlPolicyAdministrationGateway(
            policy_registry=self.registry, operator_key_registry=lifecycle,
            replay_database=str(Path(self.temp.name) / "lifecycle-replay.sqlite3"))
        payload = {"max_risk":"HIGH","expires_at":500,"now":120,
                   "reason":"lifecycle verified"}
        approvals = []
        for admin_id, key in keypairs.items():
            approval = {"admin_id":admin_id,"approval_id":"life-"+admin_id,
                        "action":"ACTIVATE_POLICY",
                        "payload_sha256":hashlib.sha256(_canonical(payload)).hexdigest(),
                        "issued_at":100,"expires_at":200,
                        "key_version":versions[admin_id]}
            approval["signature"] = base64.b64encode(key.sign(_canonical(approval))).decode("ascii")
            approvals.append(approval)
        policy = gateway.activate_policy(**payload, approvals=approvals)
        self.assertEqual(policy["version"], 1)
        self.assertEqual(lifecycle.verify_lifecycle_audit()["events_verified"], 2)

    def test_rotated_or_revoked_admin_key_rejects_old_approval(self):
        lifecycle = SQLiteOperatorKeyLifecycleRegistry(
            database=str(Path(self.temp.name) / "rotated-admin-keys.sqlite3"))
        old_key = Ed25519PrivateKey.generate()
        other_key = Ed25519PrivateKey.generate()
        lifecycle.register_operator_key(operator_id="admin-a",
            public_key=old_key.public_key().public_bytes(
                encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw), now=90)
        lifecycle.register_operator_key(operator_id="admin-b",
            public_key=other_key.public_key().public_bytes(
                encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw), now=90)
        gateway = DualControlPolicyAdministrationGateway(
            policy_registry=self.registry, operator_key_registry=lifecycle,
            replay_database=str(Path(self.temp.name) / "rotated-replay.sqlite3"))
        payload = {"max_risk":"HIGH","expires_at":500,"now":120,"reason":"old key"}
        approvals=[]
        for admin_id,key in (("admin-a",old_key),("admin-b",other_key)):
            approval={"admin_id":admin_id,"approval_id":"old-"+admin_id,
                      "action":"ACTIVATE_POLICY",
                      "payload_sha256":hashlib.sha256(_canonical(payload)).hexdigest(),
                      "issued_at":100,"expires_at":200,"key_version":1}
            approval["signature"]=base64.b64encode(key.sign(_canonical(approval))).decode("ascii")
            approvals.append(approval)
        replacement=Ed25519PrivateKey.generate()
        lifecycle.rotate_operator_key(operator_id="admin-a",
            public_key=replacement.public_key().public_bytes(
                encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw), now=125)
        with self.assertRaises(PermissionError):
            gateway.activate_policy(**payload, approvals=approvals)
        self.assertTrue(self.registry.verify_audit_chain())
        with sqlite3.connect(self.registry.database) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM recovery_authorization_policy_audit").fetchone()[0], 0)
        self.assertTrue(lifecycle.revoke_operator_key(
            operator_id="admin-b", key_version=1, now=126))
        with self.assertRaises(PermissionError):
            gateway.activate_policy(**payload, approvals=approvals)


    def test_concurrent_requests_consume_same_approvals_exactly_once(self):
        payload = {"max_risk":"HIGH","expires_at":500,"now":120,
                   "reason":"concurrent authorization"}
        approvals = self._approvals("ACTIVATE_POLICY", payload)
        barrier = threading.Barrier(2)

        def attempt():
            barrier.wait(timeout=5)
            try:
                return self.gateway.activate_policy(**payload, approvals=approvals)
            except PermissionError as error:
                return error

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: attempt(), range(2)))
        successes = [item for item in results if isinstance(item, dict)]
        rejected = [item for item in results if isinstance(item, PermissionError)]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(rejected), 1)
        self.assertRegex(str(rejected[0]), "replay")
        with sqlite3.connect(self.registry.database) as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM recovery_authorization_policies"
            ).fetchone()[0], 1)
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM consumed_policy_admin_approvals"
            ).fetchone()[0], 2)

    def test_policy_mutation_failure_rolls_back_approval_consumption(self):
        payload = {"max_risk":"HIGH","expires_at":500,"now":120,
                   "reason":"transaction rollback"}
        approvals = self._approvals("ACTIVATE_POLICY", payload)
        with sqlite3.connect(self.registry.database) as db:
            db.execute("""
                CREATE TRIGGER fail_policy_insert BEFORE INSERT
                ON recovery_authorization_policies
                BEGIN SELECT RAISE(ABORT, 'simulated mutation failure'); END
            """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "simulated mutation failure"):
            self.gateway.activate_policy(**payload, approvals=approvals)
        with sqlite3.connect(self.registry.database) as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM consumed_policy_admin_approvals"
            ).fetchone()[0], 0)
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM recovery_authorization_policies"
            ).fetchone()[0], 0)
        with sqlite3.connect(self.registry.database) as db:
            db.execute("DROP TRIGGER fail_policy_insert")
        result = self.gateway.activate_policy(**payload, approvals=approvals)
        self.assertEqual(result["version"], 1)
        with sqlite3.connect(self.registry.database) as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM consumed_policy_admin_approvals"
            ).fetchone()[0], 2)


class _TestSecurityEventLedger:
    def __init__(self):
        self.events = []
    def append(self, **event):
        self.events.append(event)
        return {"event_id": "test-event", "sequence": len(self.events)}
    def verify(self, *, correlation_id=None):
        return {"valid": True, "verified_events": len(self.events), "failures": []}


class ExecutionAuthorizedRecoveryIPCHandlerTests(unittest.TestCase):
    def setUp(self):
        self.payload = {
            "authorization_id": "auth-42",
            "bundle": {"checkpoint": {"sequence": 9}},
            "idempotency_key": "idem-42",
            "now": 500,
            "attestation": {"bundle_sha256": "b" * 64},
            "execution_grant": {"grant_id": "signed-grant"},
            "correlation_id": "recovery-test-42",
        }

    def test_grant_is_verified_before_facade_executor_runs(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import (
            ExecutionAuthorizedRecoveryIPCHandler,
        )
        calls = []
        class Auth:
            def verify_and_consume(inner, envelope, *, now):
                return {"principal": "operator-7", "payload": self.payload}
        class Facade:
            def execute(inner, request):
                calls.append(request)
                return {"state": "RESTORED"}
            def reconcile_on_startup(inner, *, now):
                return {"quarantined": 0}
        class Authority:
            def execute(inner, **kwargs):
                self.assertEqual(kwargs["operation"], "PROTECTED_RECOVERY_RESTORE")
                self.assertEqual(kwargs["authenticated_requester_id"], "operator-7")
                self.assertEqual(kwargs["grant"], {"grant_id": "signed-grant"})
                self.assertEqual(kwargs["payload"]["authorization_id"], "auth-42")
                result = kwargs["executor"](payload=kwargs["payload"])
                return {"status": "SUCCEEDED", "result": result,
                        "receipt": {"grant_id": "signed-grant", "signature": "sig"}}
        event_ledger = _TestSecurityEventLedger()
        handler = ExecutionAuthorizedRecoveryIPCHandler(
            authenticator=Auth(), facade=Facade(), execution_authority=Authority(),
            event_ledger=event_ledger)
        result = handler.handle({"signed": "ipc"}, now=500)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(result["principal"], "operator-7")
        self.assertEqual(result["result"], {"state": "RESTORED"})
        self.assertEqual(result["receipt"]["grant_id"], "signed-grant")
        self.assertEqual(
            [event["event_type"] for event in event_ledger.events],
            ["IPC_AUTHENTICATED", "GRANT_CONSUMED", "RESTORE_STARTED", "RESTORE_COMPLETED"],
        )
        self.assertTrue(all(event["correlation_id"] == "recovery-test-42"
                            for event in event_ledger.events))

    def test_missing_grant_schema_rejected_before_authority_or_facade(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import (
            ExecutionAuthorizedRecoveryIPCHandler,
        )
        payload = dict(self.payload)
        payload.pop("execution_grant")
        class Auth:
            def verify_and_consume(inner, envelope, *, now):
                return {"principal": "operator-7", "payload": payload}
        class Never:
            def execute(inner, **kwargs):
                self.fail("execution authority must not be called")
        handler = ExecutionAuthorizedRecoveryIPCHandler(
            authenticator=Auth(), facade=Never(), execution_authority=Never(), event_ledger=_TestSecurityEventLedger())
        with self.assertRaisesRegex(PermissionError, "payload schema"):
            handler.handle({}, now=500)

    def test_authenticated_principal_mismatch_rejected_by_execution_authority(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import (
            ExecutionAuthorizedRecoveryIPCHandler,
        )
        class Auth:
            def verify_and_consume(inner, envelope, *, now):
                return {"principal": "operator-attacker", "payload": self.payload}
        class Facade:
            def execute(inner, request):
                self.fail("facade must not run when grant identity check fails")
        class Authority:
            def execute(inner, **kwargs):
                self.assertEqual(kwargs["authenticated_requester_id"], "operator-attacker")
                raise PermissionError("grant requester mismatch")
        handler = ExecutionAuthorizedRecoveryIPCHandler(
            authenticator=Auth(), facade=Facade(), execution_authority=Authority(), event_ledger=_TestSecurityEventLedger())
        with self.assertRaisesRegex(PermissionError, "requester mismatch"):
            handler.handle({}, now=500)

    def test_restore_failure_is_recorded_with_same_correlation_id(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import (
            ExecutionAuthorizedRecoveryIPCHandler,
        )
        event_ledger = _TestSecurityEventLedger()
        class Auth:
            def verify_and_consume(inner, envelope, *, now):
                return {"principal": "operator-7", "payload": self.payload}
        class Facade:
            def execute(inner, request):
                raise OSError("restore target unavailable")
        class Authority:
            def execute(inner, **kwargs):
                with self.assertRaises(OSError):
                    kwargs["executor"](payload=kwargs["payload"])
                return {"status": "FAILED", "result": None,
                        "receipt": {"grant_id": "signed-grant", "signature": "sig"}}
        handler = ExecutionAuthorizedRecoveryIPCHandler(
            authenticator=Auth(), facade=Facade(), execution_authority=Authority(),
            event_ledger=event_ledger)
        result = handler.handle({}, now=500)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(
            [event["event_type"] for event in event_ledger.events],
            ["IPC_AUTHENTICATED", "GRANT_CONSUMED", "RESTORE_STARTED", "RESTORE_FAILED"],
        )
        self.assertTrue(all(event["correlation_id"] == "recovery-test-42"
                            for event in event_ledger.events))

    def test_request_clock_mismatch_rejected_before_authority(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import (
            ExecutionAuthorizedRecoveryIPCHandler,
        )
        payload = dict(self.payload, now=499)
        class Auth:
            def verify_and_consume(inner, envelope, *, now):
                return {"principal": "operator-7", "payload": payload}
        class Never:
            def execute(inner, **kwargs):
                self.fail("execution authority must not be called")
        handler = ExecutionAuthorizedRecoveryIPCHandler(
            authenticator=Auth(), facade=Never(), execution_authority=Never(), event_ledger=_TestSecurityEventLedger())
        with self.assertRaisesRegex(PermissionError, "clock"):
            handler.handle({}, now=500)


class VerifiedPrivilegedExecutionGrantGatewayTests(unittest.TestCase):
    def setUp(self):
        self.payload = {"restore_target": "vault-primary", "bundle_sha256": "a" * 64}
        self.receipt = {"authorization_id": "recovery-55", "receipt": "signed"}
        self.approvals = [
            {"approval": {"authorization_id": "recovery-55", "requester_id": "requester",
                          "approver_id": "operator-a", "signature": "sig-a"}},
            {"approval": {"authorization_id": "recovery-55", "requester_id": "requester",
                          "approver_id": "operator-b", "signature": "sig-b"}},
        ]

    def _gateway(self, *, receipt_ok=True, policy_error=None, trust_error=None):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import (
            VerifiedPrivilegedExecutionGrantGateway,
        )
        calls = {"approvals": [], "policy": [], "trust": [], "issued": []}
        class Authority:
            def issue(inner, **kwargs):
                calls["issued"].append(kwargs)
                return {"grant_id": "g" * 64, "signature": "signed-grant"}
        class ApprovalVerifier:
            def verify(inner, envelope, **kwargs):
                calls["approvals"].append((envelope, kwargs))
                return True
        class Policy:
            def evaluate(inner, **kwargs):
                calls["policy"].append(kwargs)
                if policy_error:
                    raise PermissionError("policy denied")
                return {"allowed": True}
        class Trust:
            def verify_and_consume(inner, **kwargs):
                calls["trust"].append(kwargs)
                if trust_error:
                    raise PermissionError("snapshot rejected")
                return {"verified": True, "snapshot_id": "c" * 64}
        gateway = VerifiedPrivilegedExecutionGrantGateway(
            execution_authority=Authority(),
            receipt_verifier=lambda receipt: receipt_ok,
            approval_verifier=ApprovalVerifier(),
            policy_registry=Policy(),
            risk_classifier=lambda **kwargs: "HIGH",
            trust_snapshot_authority=Trust(),
        )
        return gateway, calls

    def _issue(self, gateway, approvals=None, **overrides):
        args = {
            "operation": "PROTECTED_RECOVERY_RESTORE",
            "payload": self.payload,
            "authenticated_requester_id": "requester",
            "receipt": self.receipt,
            "approvals": self.approvals if approvals is None else approvals,
            "policy_version": 3,
            "trust_snapshot": {"snapshot_id": "snapshot"},
            "now": 100,
        }
        args.update(overrides)
        return gateway.issue(**args)

    def test_grant_issued_only_after_receipt_two_signatures_policy_and_snapshot(self):
        gateway, calls = self._gateway()
        grant = self._issue(gateway)
        self.assertEqual(grant["signature"], "signed-grant")
        self.assertEqual(len(calls["approvals"]), 2)
        self.assertEqual(calls["policy"], [{"version": 3, "risk_level": "HIGH", "now": 100}])
        self.assertEqual(len(calls["trust"]), 1)
        expected_context = calls["trust"][0]["expected_context"]
        self.assertEqual(expected_context, {
            "operation": "PROTECTED_RECOVERY_RESTORE",
            "authorization_id": "recovery-55",
            "requester_id": "requester",
            "payload_sha256": hashlib.sha256(
                json.dumps(self.payload, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
            "receipt_sha256": hashlib.sha256(
                json.dumps(self.receipt, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
            "approvals_sha256": hashlib.sha256(
                json.dumps(self.approvals, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
            "approver_ids": ["operator-a", "operator-b"],
            "policy_version": 3,
        })
        self.assertEqual(len(calls["issued"]), 1)
        issued = calls["issued"][0]
        self.assertEqual(issued["approver_ids"], ["operator-a", "operator-b"])
        self.assertEqual(issued["trust_snapshot_id"], "c" * 64)

    def test_invalid_receipt_stops_before_approval_policy_and_issuance(self):
        gateway, calls = self._gateway(receipt_ok=False)
        with self.assertRaisesRegex(PermissionError, "receipt verification"):
            self._issue(gateway)
        self.assertEqual(calls["approvals"], [])
        self.assertEqual(calls["issued"], [])

    def test_duplicate_approver_rejected(self):
        gateway, calls = self._gateway()
        duplicate = [self.approvals[0], self.approvals[0]]
        with self.assertRaisesRegex(PermissionError, "distinct"):
            self._issue(gateway, approvals=duplicate)
        self.assertEqual(calls["issued"], [])

    def test_policy_denial_prevents_trust_consumption_and_grant_issue(self):
        gateway, calls = self._gateway(policy_error=True)
        with self.assertRaisesRegex(PermissionError, "policy denied"):
            self._issue(gateway)
        self.assertEqual(calls["trust"], [])
        self.assertEqual(calls["issued"], [])

    def test_trust_snapshot_rejection_prevents_grant_issue(self):
        gateway, calls = self._gateway(trust_error=True)
        with self.assertRaisesRegex(PermissionError, "snapshot rejected"):
            self._issue(gateway)
        self.assertEqual(calls["issued"], [])

    def test_approvals_must_bind_same_recovery_authorization(self):
        gateway, calls = self._gateway()
        approvals = [self.approvals[0], {
            "approval": dict(self.approvals[1]["approval"], authorization_id="recovery-other")
        }]
        with self.assertRaisesRegex(PermissionError, "same recovery authorization"):
            self._issue(gateway, approvals=approvals)
        self.assertEqual(calls["issued"], [])


def _reconcile_quarantined_execution_in_process(database, grant_id, receipt, approval, barrier, result_queue):
    """Worker used to exercise reconciliation through an independent process/connection."""
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
    )
    authority = SingleUsePrivilegedExecutionAuthorization(
        signing_key=private, trusted_public_key=public, database=database,
        key_id="process-concurrency-test", key_version=1,
    )
    barrier.wait(timeout=10)
    try:
        result = authority.reconcile_quarantined_execution(
            grant_id=grant_id, external_receipt=receipt,
            operator_approval=approval,
            external_receipt_verifier=lambda value: True,
            dual_control_verifier=lambda value, **kwargs: True,
            now=160,
        )
        result_queue.put(result["state"])
    except PermissionError:
        result_queue.put("REJECTED")


class ExecutionGrantCrashJournalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.private = Ed25519PrivateKey.generate()
        self.public = self.private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
        )
        self.authority = SingleUsePrivilegedExecutionAuthorization(
            signing_key=self.private, trusted_public_key=self.public,
            database=Path(self.temp.name) / "grant-journal.sqlite3",
            key_id="journal-test", key_version=1,
        )
        self.payload = {"bundle_sha256": "d" * 64, "target": "vault"}
        self.grant = self.authority.issue(
            operation="RESTORE_BUNDLE", payload=self.payload,
            requester_id="requester", approver_ids=["admin-a", "admin-b"],
            policy_version=2, trust_snapshot_id="e" * 64, now=100,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_execution_journal_moves_from_started_to_receipt_created(self):
        result = self.authority.execute(
            grant=self.grant, operation="RESTORE_BUNDLE", payload=self.payload,
            authenticated_requester_id="requester", now=101,
            executor=lambda payload: {"restored": True},
        )
        state = self.authority.get_execution_state(self.grant["grant_id"])
        self.assertEqual(result["status"], "SUCCEEDED")
        self.assertEqual(state["state"], "RECEIPT_CREATED")
        self.assertEqual(state["outcome"], "SUCCEEDED")
        self.assertIsNone(state["quarantine_reason"])

    def test_incomplete_started_execution_is_quarantined_without_retry(self):
        with sqlite3.connect(self.authority._database) as db:
            db.execute(
                """INSERT INTO consumed_execution_grants
                   VALUES(?,?,?,?)""",
                (self.grant["grant_id"], 101, "requester",
                 hashlib.sha256(_canonical(self.payload)).hexdigest()),
            )
            db.execute(
                """INSERT INTO execution_grant_journal
                   (grant_id,state,started_at,updated_at,requester_id,payload_sha256,
                    outcome,quarantine_reason)
                   VALUES(?,?,?,?,?,?,NULL,NULL)""",
                (self.grant["grant_id"], "EXECUTION_STARTED", 101, 101,
                 "requester", hashlib.sha256(_canonical(self.payload)).hexdigest()),
            )
            digest = hashlib.sha256(_canonical(self.payload)).hexdigest()
            db.execute(
                """INSERT INTO recovery_execution_outbox
                   (grant_id,correlation_id,state,intent_json,outcome,result_sha256,created_at,updated_at)
                   VALUES(?,?, 'PENDING', ?,NULL,NULL,101,101)""",
                (self.grant["grant_id"], self.grant["grant_id"],
                 _canonical({"grant_id": self.grant["grant_id"], "operation": "RESTORE_BUNDLE",
                             "requester_id": "requester", "payload_sha256": digest,
                             "correlation_id": self.grant["grant_id"],
                             "idempotency_key": self.grant["grant_id"]}).decode("utf-8")),
            )
        result = self.authority.reconcile_incomplete(now=200)
        state = self.authority.get_execution_state(self.grant["grant_id"])
        self.assertEqual(result["quarantined_count"], 1)
        self.assertFalse(result["automatic_retry"])
        self.assertEqual(state["state"], "QUARANTINED")
        self.assertEqual(state["quarantine_reason"], "PROCESS_CRASH_OR_INCOMPLETE_RECEIPT")

    def test_completed_execution_is_not_quarantined_by_reconciliation(self):
        self.authority.execute(
            grant=self.grant, operation="RESTORE_BUNDLE", payload=self.payload,
            authenticated_requester_id="requester", now=101,
            executor=lambda payload: {"restored": True},
        )
        result = self.authority.reconcile_incomplete(now=200)
        self.assertEqual(result["quarantined_count"], 0)
        self.assertEqual(
            self.authority.get_execution_state(self.grant["grant_id"])["state"],
            "RECEIPT_CREATED",
        )

    def test_replay_remains_blocked_after_quarantine(self):
        with sqlite3.connect(self.authority._database) as db:
            db.execute(
                "INSERT INTO consumed_execution_grants VALUES(?,?,?,?)",
                (self.grant["grant_id"], 101, "requester",
                 hashlib.sha256(_canonical(self.payload)).hexdigest()),
            )
            db.execute(
                """INSERT INTO execution_grant_journal
                   (grant_id,state,started_at,updated_at,requester_id,payload_sha256,
                    outcome,quarantine_reason)
                   VALUES(?,?,?,?,?,?,NULL,NULL)""",
                (self.grant["grant_id"], "EXECUTION_STARTED", 101, 101,
                 "requester", hashlib.sha256(_canonical(self.payload)).hexdigest()),
            )
        self.authority.reconcile_incomplete(now=200)
        with self.assertRaisesRegex(PermissionError, "replay"):
            self.authority.execute(
                grant=self.grant, operation="RESTORE_BUNDLE", payload=self.payload,
                authenticated_requester_id="requester", now=120,
                executor=lambda payload: self.fail("quarantined grant must never retry"),
            )


    def test_concurrent_reconciliation_allows_exactly_one_state_transition(self):
        digest = hashlib.sha256(_canonical(self.payload)).hexdigest()
        with sqlite3.connect(self.authority._database) as db:
            db.execute(
                "INSERT INTO consumed_execution_grants VALUES(?,?,?,?)",
                (self.grant["grant_id"], 101, "requester", digest),
            )
            db.execute(
                """INSERT INTO execution_grant_journal
                   (grant_id,state,started_at,updated_at,requester_id,payload_sha256,
                    outcome,quarantine_reason)
                   VALUES(?,?,?,?,?,?,NULL,NULL)""",
                (self.grant["grant_id"], "EXECUTION_STARTED", 101, 101,
                 "requester", digest),
            )
            intent = {
                "grant_id": self.grant["grant_id"], "operation": "RESTORE_BUNDLE",
                "requester_id": "requester", "payload_sha256": digest,
                "correlation_id": self.grant["grant_id"],
                "idempotency_key": self.grant["grant_id"],
            }
            db.execute(
                """INSERT INTO recovery_execution_outbox
                   (grant_id,correlation_id,state,intent_json,outcome,result_sha256,created_at,updated_at)
                   VALUES(?,?, 'PENDING', ?,NULL,NULL,101,101)""",
                (self.grant["grant_id"], self.grant["grant_id"],
                 _canonical(intent).decode("utf-8")),
            )
        self.authority.reconcile_incomplete(now=120)
        receipt = {
            "grant_id": self.grant["grant_id"], "operation": "RESTORE_BUNDLE",
            "requester_id": "requester", "payload_sha256": digest,
            "outcome": "EXECUTED", "observed_at": 150,
            "result_sha256": "f" * 64,
        }
        approval = {"approval_id": "dual-control-approval"}
        barrier = threading.Barrier(2)

        def attempt():
            barrier.wait(timeout=5)
            try:
                return self.authority.reconcile_quarantined_execution(
                    grant_id=self.grant["grant_id"], external_receipt=receipt,
                    operator_approval=approval,
                    external_receipt_verifier=lambda value: True,
                    dual_control_verifier=lambda value, **kwargs: True,
                    now=160,
                )["state"]
            except PermissionError:
                return "REJECTED"

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: attempt(), range(2)))

        self.assertEqual(outcomes.count("RECONCILED_EXECUTED"), 1)
        self.assertEqual(outcomes.count("REJECTED"), 1)
        self.assertEqual(
            self.authority.get_outbox_state(self.grant["grant_id"])["state"],
            "RECONCILED_EXECUTED",
        )
        self.assertTrue(self.authority.verify_reconciliation_chain()["valid"])
        self.assertEqual(
            self.authority.verify_reconciliation_chain()["checked_events"], 1,
        )



    def test_process_concurrent_reconciliation_allows_exactly_one_state_transition(self):
        digest = hashlib.sha256(_canonical(self.payload)).hexdigest()
        with sqlite3.connect(self.authority._database) as db:
            db.execute(
                "INSERT INTO consumed_execution_grants VALUES(?,?,?,?)",
                (self.grant["grant_id"], 101, "requester", digest),
            )
            db.execute(
                """INSERT INTO execution_grant_journal
                   (grant_id,state,started_at,updated_at,requester_id,payload_sha256,
                    outcome,quarantine_reason)
                   VALUES(?,?,?,?,?,?,NULL,NULL)""",
                (self.grant["grant_id"], "EXECUTION_STARTED", 101, 101,
                 "requester", digest),
            )
            intent = {
                "grant_id": self.grant["grant_id"], "operation": "RESTORE_BUNDLE",
                "requester_id": "requester", "payload_sha256": digest,
                "correlation_id": self.grant["grant_id"],
                "idempotency_key": self.grant["grant_id"],
            }
            db.execute(
                """INSERT INTO recovery_execution_outbox
                   (grant_id,correlation_id,state,intent_json,outcome,result_sha256,created_at,updated_at)
                   VALUES(?,?, 'PENDING', ?,NULL,NULL,101,101)""",
                (self.grant["grant_id"], self.grant["grant_id"],
                 _canonical(intent).decode("utf-8")),
            )
        self.authority.reconcile_incomplete(now=120)
        receipt = {
            "grant_id": self.grant["grant_id"], "operation": "RESTORE_BUNDLE",
            "requester_id": "requester", "payload_sha256": digest,
            "outcome": "EXECUTED", "observed_at": 150,
            "result_sha256": "f" * 64,
        }
        context = multiprocessing.get_context("spawn")
        barrier = context.Barrier(2)
        result_queue = context.Queue()
        processes = [
            context.Process(
                target=_reconcile_quarantined_execution_in_process,
                args=(self.authority._database, self.grant["grant_id"], receipt,
                      {"approval_id": "dual-control-approval"}, barrier, result_queue),
            )
            for _ in range(2)
        ]
        for process in processes:
            process.start()
        outcomes = [result_queue.get(timeout=30) for _ in processes]
        for process in processes:
            process.join(timeout=30)
            self.assertFalse(process.is_alive(), "reconciliation worker did not exit")
            self.assertEqual(process.exitcode, 0)
        result_queue.close()
        result_queue.join_thread()

        self.assertEqual(outcomes.count("RECONCILED_EXECUTED"), 1)
        self.assertEqual(outcomes.count("REJECTED"), 1)
        self.assertEqual(
            self.authority.get_outbox_state(self.grant["grant_id"])["state"],
            "RECONCILED_EXECUTED",
        )
        verification = self.authority.verify_reconciliation_chain()
        self.assertTrue(verification["valid"])
        self.assertEqual(verification["checked_events"], 1)
        consistency = self.authority.verify_journal_consistency()
        self.assertTrue(consistency["valid"], consistency["failures"])
        self.assertEqual(consistency["checked_journal_entries"], 1)


class RecoveryStartupSecurityReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.private = Ed25519PrivateKey.generate()
        self.public = self.private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
        )
        self.authority = SingleUsePrivilegedExecutionAuthorization(
            signing_key=self.private, trusted_public_key=self.public,
            database=Path(self.temp.name) / "startup.sqlite3",
            key_id="startup-test", key_version=1,
        )
        self.payload = {"checkpoint": "f" * 64}
        self.grant = self.authority.issue(
            operation="RESTORE", payload=self.payload, requester_id="requester",
            approver_ids=["admin-a", "admin-b"], policy_version=1,
            trust_snapshot_id="a" * 64, now=10,
        )

    def tearDown(self):
        self.temp.cleanup()

    def _journal_started(self):
        digest = hashlib.sha256(_canonical(self.payload)).hexdigest()
        with sqlite3.connect(self.authority._database) as db:
            db.execute("INSERT INTO consumed_execution_grants VALUES(?,?,?,?)",
                       (self.grant["grant_id"], 11, "requester", digest))
            db.execute(
                """INSERT INTO execution_grant_journal
                   (grant_id,state,started_at,updated_at,requester_id,payload_sha256,
                    outcome,quarantine_reason) VALUES(?,?,?,?,?,?,NULL,NULL)""",
                (self.grant["grant_id"], "EXECUTION_STARTED", 11, 11, "requester", digest),
            )
            db.execute(
                """INSERT INTO recovery_execution_outbox
                   (grant_id,correlation_id,state,intent_json,outcome,result_sha256,created_at,updated_at)
                   VALUES(?,?, 'PENDING', ?,NULL,NULL,11,11)""",
                (self.grant["grant_id"], self.grant["grant_id"],
                 _canonical({"grant_id": self.grant["grant_id"], "operation": "RESTORE",
                             "requester_id": "requester", "payload_sha256": digest,
                             "correlation_id": self.grant["grant_id"],
                             "idempotency_key": self.grant["grant_id"]}).decode("utf-8")),
            )

    def test_journal_consistency_detects_unreconciled_started_execution(self):
        self._journal_started()
        report = self.authority.verify_journal_consistency()
        self.assertFalse(report["valid"])
        self.assertEqual(report["failures"][0]["reason"], "INCOMPLETE_EXECUTION_NOT_RECONCILED")

    def test_quarantine_is_consistent_and_preserves_consumed_grant(self):
        self._journal_started()
        self.authority.reconcile_incomplete(now=20)
        report = self.authority.verify_journal_consistency()
        self.assertTrue(report["valid"])
        self.assertEqual(self.authority.get_execution_state(self.grant["grant_id"])["state"], "QUARANTINED")

    def test_completed_receipt_signature_is_verified_by_journal_check(self):
        self.authority.execute(
            grant=self.grant, operation="RESTORE", payload=self.payload,
            authenticated_requester_id="requester", now=11,
            executor=lambda payload: {"done": True},
        )
        self.assertTrue(self.authority.verify_journal_consistency()["valid"])
        with sqlite3.connect(self.authority._database) as db:
            db.execute(
                "UPDATE execution_grant_receipts SET receipt_signature=? WHERE grant_id=?",
                ("invalid-signature", self.grant["grant_id"]),
            )
        report = self.authority.verify_journal_consistency()
        self.assertFalse(report["valid"])
        self.assertEqual(
            report["failures"][0]["reason"],
            "RECEIPT_SIGNATURE_OR_CONTENT_INVALID",
        )

    def test_startup_handler_fails_closed_on_invalid_audit_or_journal(self):
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import (
            ExecutionAuthorizedRecoveryIPCHandler,
        )
        class Auth:
            def verify_and_consume(inner, *args, **kwargs):
                return {"valid": True}
            def verify_key_audit_chain(inner):
                return {"valid": False, "verified_events": 0}
        class Facade:
            def execute(inner, *args, **kwargs):
                return {"status": "ok"}
            def reconcile_on_startup(inner, *, now):
                return {"quarantined": 0}
        class Authority:
            def execute(inner, *args, **kwargs):
                return {"status": "ok"}
            def reconcile_incomplete(inner, *, now):
                return {"quarantined_count": 0, "automatic_retry": False}
            def verify_journal_consistency(inner):
                return {"valid": True, "checked_journal_entries": 0, "failures": []}
        handler = ExecutionAuthorizedRecoveryIPCHandler(
            authenticator=Auth(), facade=Facade(), execution_authority=Authority(), event_ledger=_TestSecurityEventLedger())
        with self.assertRaisesRegex(RuntimeError, "audit chain"):
            handler.reconcile_on_startup(now=20)


class SignedRecoverySecurityAuditReportTests(unittest.TestCase):
    def setUp(self):
        self.private = Ed25519PrivateKey.generate()
        self.public = self.private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        self.verification_calls = []
        class AuditSource:
            def verify_trust_state(inner):
                self.verification_calls.append("ipc")
                return {"valid": True, "head_hash": "a" * 64}
        class AuditSourceTwo:
            def verify_audit_chain(inner):
                self.verification_calls.append("grant")
                return True
        self.verifier = UnifiedAuditTrustVerifier(
            audit_sources={"ipc_key_lifecycle": AuditSource(),
                           "execution_grants": AuditSourceTwo()}
        )
        from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import (
            SignedRecoverySecurityAuditReport,
        )
        self.reporter = SignedRecoverySecurityAuditReport(
            audit_verifier=self.verifier, signing_key=self.private,
            trusted_public_key=self.public, key_id="audit-key", key_version=2,
        )

    def test_report_binds_correlation_and_verification_evidence(self):
        report = self.reporter.create_report(now=900, correlation_id="recovery-op-77")
        self.assertTrue(SignedRecoverySecurityAuditReport.verify_report(
            report, trusted_public_key=self.public))
        self.assertEqual(report["report"]["correlation_id"], "recovery-op-77")
        self.assertEqual(report["report"]["verified_sources"],
                         ["execution_grants", "ipc_key_lifecycle"])
        self.assertEqual(self.verification_calls, ["ipc", "grant"])

    def test_report_tampering_is_detected(self):
        report = self.reporter.create_report(now=900, correlation_id="recovery-op-77")
        altered = json.loads(json.dumps(report))
        altered["report"]["evidence"]["ipc_key_lifecycle"]["head_hash"] = "b" * 64
        self.assertFalse(SignedRecoverySecurityAuditReport.verify_report(
            altered, trusted_public_key=self.public))

    def test_report_rejects_wrong_public_key(self):
        report = self.reporter.create_report(now=900, correlation_id="recovery-op-77")
        wrong = Ed25519PrivateKey.generate().public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        self.assertFalse(SignedRecoverySecurityAuditReport.verify_report(
            report, trusted_public_key=wrong))

    def test_invalid_source_prevents_report_creation(self):
        class InvalidSource:
            def verify_audit_chain(inner):
                return False
        verifier = UnifiedAuditTrustVerifier(audit_sources={"tampered": InvalidSource()})
        reporter = SignedRecoverySecurityAuditReport(
            audit_verifier=verifier, signing_key=self.private,
            trusted_public_key=self.public, key_id="audit-key", key_version=2,
        )
        with self.assertRaisesRegex(PermissionError, "verification failed"):
            reporter.create_report(now=900, correlation_id="recovery-op-77")

    def test_report_rejects_invalid_correlation_and_clock(self):
        with self.assertRaises(ValueError):
            self.reporter.create_report(now=True, correlation_id="recovery-op-77")
        with self.assertRaises(ValueError):
            self.reporter.create_report(now=900, correlation_id=" ")


class SecurityEventCorrelationLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ledger = SecurityEventCorrelationLedger(
            database=Path(self.temp.name) / "security-events.sqlite3"
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_appends_ordered_events_and_verifies_correlation_chain(self):
        first = self.ledger.append(
            correlation_id="recovery-100", event_type="APPROVAL_VERIFIED",
            source="approval-gateway", occurred_at=100,
            payload={"approver": "admin-a"},
        )
        second = self.ledger.append(
            correlation_id="recovery-100", event_type="GRANT_CONSUMED",
            source="execution-authority", occurred_at=101,
            payload={"grant_id": "g" * 64},
        )
        self.assertEqual(first["sequence"], 1)
        self.assertEqual(second["sequence"], 2)
        self.assertTrue(self.ledger.verify(correlation_id="recovery-100")["valid"])
        self.assertEqual(len(self.ledger.events(correlation_id="recovery-100")), 2)

    def test_same_event_id_same_content_is_idempotent(self):
        args = dict(
            correlation_id="recovery-101", event_type="RESTORE_STARTED",
            source="recovery-daemon", occurred_at=200,
            payload={"target": "vault"}, event_id="event-fixed-1",
        )
        first = self.ledger.append(**args)
        replay = self.ledger.append(**args)
        self.assertFalse(first["idempotent_replay"])
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(first["event_hash"], replay["event_hash"])

    def test_event_id_cannot_be_reused_with_different_content(self):
        self.ledger.append(
            correlation_id="recovery-102", event_type="APPROVAL_VERIFIED",
            source="approval-gateway", occurred_at=300,
            payload={"approver": "admin-a"}, event_id="event-fixed-2",
        )
        with self.assertRaisesRegex(PermissionError, "reused"):
            self.ledger.append(
                correlation_id="recovery-102", event_type="APPROVAL_VERIFIED",
                source="approval-gateway", occurred_at=300,
                payload={"approver": "admin-b"}, event_id="event-fixed-2",
            )

    def test_timestamp_regression_is_rejected(self):
        self.ledger.append(
            correlation_id="recovery-103", event_type="FIRST",
            source="test", occurred_at=400, payload={},
        )
        with self.assertRaisesRegex(PermissionError, "timestamp regressed"):
            self.ledger.append(
                correlation_id="recovery-103", event_type="SECOND",
                source="test", occurred_at=399, payload={},
            )

    def test_hash_chain_tampering_is_detected(self):
        self.ledger.append(
            correlation_id="recovery-104", event_type="APPROVAL_VERIFIED",
            source="approval-gateway", occurred_at=500,
            payload={"approver": "admin-a"},
        )
        with sqlite3.connect(self.ledger._database) as db:
            db.execute(
                "UPDATE security_correlated_events SET event_type=? WHERE correlation_id=?",
                ("APPROVAL_BYPASSED", "recovery-104"),
            )
        report = self.ledger.verify(correlation_id="recovery-104")
        self.assertFalse(report["valid"])
        self.assertEqual(report["failures"][0]["reason"], "EVENT_CHAIN_INTEGRITY_FAILURE")

    def test_invalid_inputs_are_rejected(self):
        with self.assertRaises(ValueError):
            self.ledger.append(correlation_id=" ", event_type="EVENT",
                               source="test", occurred_at=1, payload={})
        with self.assertRaises(ValueError):
            self.ledger.append(correlation_id="valid", event_type="EVENT",
                               source="test", occurred_at=True, payload={})


class ExternalRecoveryEvidenceAdapterTests(unittest.TestCase):
    def setUp(self):
        self.intent = {
            "grant_id": "a" * 64, "operation": "PROTECTED_RECOVERY_RESTORE",
            "requester_id": "recovery-daemon", "payload_sha256": "b" * 64,
            "correlation_id": "corr-1", "idempotency_key": "idem-123",
        }
        self.receipt = {
            "schema_version": 1, "target_id": "vault-east",
            "idempotency_key": "idem-123", "grant_id": self.intent["grant_id"],
            "operation": self.intent["operation"], "requester_id": self.intent["requester_id"],
            "payload_sha256": self.intent["payload_sha256"], "outcome": "EXECUTED",
            "observed_at": 120, "result_sha256": "c" * 64,
            "key_id": "vault-key-1", "key_version": 1, "signature": "test-signature",
        }

    def test_observe_returns_verified_read_only_evidence(self):
        calls = []
        adapter = ExternalRecoveryEvidenceAdapter(
            query_status=lambda **kwargs: (calls.append(kwargs) or self.receipt),
            verify_receipt=lambda receipt, *, target_id: target_id == "vault-east",
            trusted_target_ids={"vault-east"},
        )
        result = adapter.observe(intent=self.intent, target_id="vault-east",
                                 idempotency_key="idem-123", now=121)
        self.assertTrue(result["verified"])
        self.assertFalse(result["automatic_retry"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["grant_id"], self.intent["grant_id"])

    def test_rejects_untrusted_target_before_query(self):
        queried = []
        adapter = ExternalRecoveryEvidenceAdapter(
            query_status=lambda **kwargs: queried.append(kwargs),
            verify_receipt=lambda *args, **kwargs: True,
            trusted_target_ids={"vault-east"},
        )
        with self.assertRaises(PermissionError):
            adapter.observe(intent=self.intent, target_id="unknown",
                            idempotency_key="idem-123", now=121)
        self.assertEqual(queried, [])

    def test_rejects_receipt_not_bound_to_exact_intent(self):
        receipt = dict(self.receipt, payload_sha256="d" * 64)
        adapter = ExternalRecoveryEvidenceAdapter(
            query_status=lambda **kwargs: receipt,
            verify_receipt=lambda *args, **kwargs: True,
            trusted_target_ids={"vault-east"},
        )
        with self.assertRaises(PermissionError):
            adapter.observe(intent=self.intent, target_id="vault-east",
                            idempotency_key="idem-123", now=121)

    def test_rejects_receipt_target_grant_operation_requester_and_idempotency_substitution(self):
        substitutions = (
            ("target_id", "vault-west"),
            ("grant_id", "f" * 64),
            ("operation", "DELETE_BACKUP"),
            ("requester_id", "attacker"),
            ("idempotency_key", "attacker-idem"),
        )
        for field, replacement in substitutions:
            with self.subTest(field=field):
                receipt = dict(self.receipt, **{field: replacement})
                adapter = ExternalRecoveryEvidenceAdapter(
                    query_status=lambda **kwargs: receipt,
                    verify_receipt=lambda value, *, target_id: True,
                    trusted_target_ids={"vault-east"},
                )
                with self.assertRaisesRegex(PermissionError, "exact recovery intent"):
                    adapter.observe(
                        intent=self.intent, target_id="vault-east",
                        idempotency_key="idem-123", now=121,
                    )

    def test_rejects_call_idempotency_key_different_from_durable_intent(self):
        queried = []
        adapter = ExternalRecoveryEvidenceAdapter(
            query_status=lambda **kwargs: queried.append(kwargs),
            verify_receipt=lambda *args, **kwargs: True,
            trusted_target_ids={"vault-east"},
        )
        with self.assertRaisesRegex(ValueError, "Idempotency key"):
            adapter.observe(
                intent=self.intent, target_id="vault-east",
                idempotency_key="substituted-idem", now=121,
            )
        self.assertEqual(queried, [])

    def test_observe_verifies_real_ed25519_receipt_signature(self):
        private_key = Ed25519PrivateKey.generate()
        public_key = private_key.public_key()

        unsigned_receipt = dict(self.receipt)
        unsigned_receipt.pop("signature")
        signed_receipt = dict(
            unsigned_receipt,
            signature=base64.b64encode(
                private_key.sign(_canonical(unsigned_receipt))
            ).decode("ascii"),
        )

        def verify_ed25519(receipt, *, target_id):
            if target_id != "vault-east":
                return False
            signature = base64.b64decode(receipt["signature"], validate=True)
            body = dict(receipt)
            body.pop("signature")
            try:
                public_key.verify(signature, _canonical(body))
                return True
            except InvalidSignature:
                return False

        adapter = ExternalRecoveryEvidenceAdapter(
            query_status=lambda **kwargs: signed_receipt,
            verify_receipt=verify_ed25519,
            trusted_target_ids={"vault-east"},
        )
        result = adapter.observe(
            intent=self.intent, target_id="vault-east",
            idempotency_key="idem-123", now=121,
        )
        self.assertTrue(result["verified"])

        tampered_receipt = dict(signed_receipt, outcome="NOT_EXECUTED")
        tampered_adapter = ExternalRecoveryEvidenceAdapter(
            query_status=lambda **kwargs: tampered_receipt,
            verify_receipt=verify_ed25519,
            trusted_target_ids={"vault-east"},
        )
        with self.assertRaisesRegex(PermissionError, "signature"):
            tampered_adapter.observe(
                intent=self.intent, target_id="vault-east",
                idempotency_key="idem-123", now=121,
            )

    def test_real_ed25519_receipt_rejects_wrong_trusted_public_key(self):
        signer = Ed25519PrivateKey.generate()
        wrong_public_key = Ed25519PrivateKey.generate().public_key()
        body = dict(self.receipt)
        body.pop("signature")
        receipt = dict(
            body,
            signature=base64.b64encode(signer.sign(_canonical(body))).decode("ascii"),
        )

        def verify_with_wrong_key(value, *, target_id):
            signature = base64.b64decode(value["signature"], validate=True)
            signed_body = {key: item for key, item in value.items() if key != "signature"}
            try:
                wrong_public_key.verify(signature, _canonical(signed_body))
                return True
            except InvalidSignature:
                return False

        adapter = ExternalRecoveryEvidenceAdapter(
            query_status=lambda **kwargs: receipt,
            verify_receipt=verify_with_wrong_key,
            trusted_target_ids={"vault-east"},
        )
        with self.assertRaisesRegex(PermissionError, "signature"):
            adapter.observe(
                intent=self.intent, target_id="vault-east",
                idempotency_key="idem-123", now=121,
            )

    def test_rejects_invalid_signature(self):
        adapter = ExternalRecoveryEvidenceAdapter(
            query_status=lambda **kwargs: self.receipt,
            verify_receipt=lambda *args, **kwargs: False,
            trusted_target_ids={"vault-east"},
        )
        with self.assertRaises(PermissionError):
            adapter.observe(intent=self.intent, target_id="vault-east",
                            idempotency_key="idem-123", now=121)

    def test_rejects_future_or_ambiguous_observation(self):
        future = dict(self.receipt, observed_at=999)
        adapter = ExternalRecoveryEvidenceAdapter(
            query_status=lambda **kwargs: future,
            verify_receipt=lambda *args, **kwargs: True,
            trusted_target_ids={"vault-east"},
        )
        with self.assertRaises(PermissionError):
            adapter.observe(intent=self.intent, target_id="vault-east",
                            idempotency_key="idem-123", now=121)


    def test_reconcile_passes_verified_receipt_to_authority(self):
        class FakeAuthority:
            def __init__(self, intent):
                self.intent = intent
                self.received = None
            def get_outbox_state(self, grant_id):
                return {"state": "QUARANTINED", "intent": self.intent}
            def reconcile_quarantined_execution(self, **kwargs):
                self.received = kwargs
                self.assertion = kwargs["external_receipt_verifier"](kwargs["external_receipt"])
                return {"grant_id": kwargs["grant_id"], "state": "RECONCILED_EXECUTED",
                        "outcome": kwargs["external_receipt"]["outcome"],
                        "automatic_retry": False}
        authority = FakeAuthority(self.intent)
        adapter = ExternalRecoveryEvidenceAdapter(
            query_status=lambda **kwargs: self.receipt,
            verify_receipt=lambda receipt, *, target_id: target_id == "vault-east",
            trusted_target_ids={"vault-east"},
        )
        result = adapter.reconcile(
            authority=authority, grant_id=self.intent["grant_id"],
            target_id="vault-east", operator_approval={"approval": "opaque"},
            dual_control_verifier=lambda approval, **kwargs: True, now=121,
        )
        self.assertEqual(result["state"], "RECONCILED_EXECUTED")
        self.assertTrue(authority.assertion)
        self.assertEqual(authority.received["external_receipt"]["idempotency_key"], "idem-123")

    def test_reconcile_refuses_non_quarantined_outbox(self):
        class FakeAuthority:
            def get_outbox_state(self, grant_id):
                return {"state": "COMPLETED", "intent": self_intent}
            def reconcile_quarantined_execution(self, **kwargs):
                raise AssertionError("Non-quarantined execution must never reach reconciliation.")
        self_intent = self.intent
        adapter = ExternalRecoveryEvidenceAdapter(
            query_status=lambda **kwargs: self.receipt,
            verify_receipt=lambda *args, **kwargs: True,
            trusted_target_ids={"vault-east"},
        )
        with self.assertRaises(PermissionError):
            adapter.reconcile(
                authority=FakeAuthority(), grant_id=self.intent["grant_id"],
                target_id="vault-east", operator_approval={},
                dual_control_verifier=lambda *args, **kwargs: True, now=121,
            )
