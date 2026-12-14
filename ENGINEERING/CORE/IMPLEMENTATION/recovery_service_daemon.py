"""Systemd-friendly entrypoint for the isolated Linux recovery IPC process.

The factory named by BRAHMA_RECOVERY_FACTORY must be supplied by a trusted,
root-owned deployment package and return a configured ProtectedRecoveryIPCHandler.
Secrets and private signing keys must be loaded by that factory from an approved
secret provider; this module never accepts secret material through command-line args.
"""
from __future__ import annotations

import importlib
import os
import signal
import threading
import time
from collections.abc import Callable

from ENGINEERING.CORE.IMPLEMENTATION.independent_witness_service import (
    UnixRecoveryIPCServer,
)


def _required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Required environment variable {name} is missing.")
    return value


def load_handler_factory(spec: str) -> Callable[[], object]:
    """Resolve a trusted 'python.module:callable' factory reference."""
    if not isinstance(spec, str) or spec.count(":") != 1:
        raise ValueError("Factory must use the module:callable form.")
    module_name, attribute = (part.strip() for part in spec.split(":", 1))
    if not module_name or not attribute or not all(
        part.isidentifier() for part in module_name.split(".")
    ) or not attribute.isidentifier():
        raise ValueError("Factory module and callable must be valid Python identifiers.")
    factory = getattr(importlib.import_module(module_name), attribute, None)
    if not callable(factory):
        raise TypeError("Configured recovery factory is not callable.")
    return factory


def create_server_from_environment(*, factory_loader=load_handler_factory):
    """Build the IPC listener from root-managed deployment configuration."""
    socket_path = _required_env("BRAHMA_RECOVERY_SOCKET")
    factory_spec = _required_env("BRAHMA_RECOVERY_FACTORY")
    allowed_raw = _required_env("BRAHMA_RECOVERY_ALLOWED_UIDS")
    try:
        allowed_uids = {int(item.strip(), 10) for item in allowed_raw.split(",")}
    except ValueError as error:
        raise ValueError("Allowed peer UIDs must be comma-separated integers.") from error
    if not allowed_uids or any(uid < 0 for uid in allowed_uids):
        raise ValueError("At least one non-negative allowed peer UID is required.")
    handler = factory_loader(factory_spec)()
    reconcile = getattr(handler, "reconcile_on_startup", None)
    if not callable(reconcile):
        raise RuntimeError("Recovery handler lacks mandatory startup reconciliation.")
    startup_result = reconcile(now=int(time.time()))
    if not isinstance(startup_result, dict) or not isinstance(startup_result.get("quarantined_count"), int):
        raise RuntimeError("Recovery startup reconciliation returned an invalid result.")
    return UnixRecoveryIPCServer(
        socket_path=socket_path,
        request_handler=handler,
        allowed_uids=allowed_uids,
        max_request_bytes=int(os.environ.get("BRAHMA_RECOVERY_MAX_REQUEST_BYTES", "1048576")),
        client_timeout_seconds=float(os.environ.get("BRAHMA_RECOVERY_CLIENT_TIMEOUT", "5")),
        max_concurrent_clients=int(os.environ.get("BRAHMA_RECOVERY_MAX_CLIENTS", "8")),
        socket_mode=int(os.environ.get("BRAHMA_RECOVERY_SOCKET_MODE", "0600"), 8),
    )


def run(server=None) -> None:
    """Serve until SIGTERM/SIGINT, then drain in-flight requests and close."""
    server = server or create_server_from_environment()

    def request_shutdown(_signum, _frame):
        # socketserver.shutdown() must run outside the serve_forever thread.
        threading.Thread(target=server.shutdown, name="recovery-shutdown", daemon=True).start()

    previous = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        previous[sig] = signal.signal(sig, request_shutdown)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        for sig, handler in previous.items():
            signal.signal(sig, handler)


if __name__ == "__main__":
    run()
