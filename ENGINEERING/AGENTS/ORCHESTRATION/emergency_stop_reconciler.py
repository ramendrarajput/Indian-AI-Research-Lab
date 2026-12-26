"""Crash-restart reconciliation for durable Emergency Stop budget revocations."""
from __future__ import annotations
from typing import Any

class EmergencyStopReconciliationError(RuntimeError):
    """Raised when pending revocation work cannot be safely reconciled."""

class EmergencyStopReconciler:
    """Replay durable revocation outbox entries using idempotent ledger revocation."""
    def __init__(self, *, durable_store: Any, budget_ledger: Any):
        if not callable(getattr(durable_store, "pending_budget_revocations", None)):
            raise TypeError("durable_store must expose pending_budget_revocations()")
        if not callable(getattr(durable_store, "mark_budget_revocation_completed", None)):
            raise TypeError("durable_store must expose mark_budget_revocation_completed()")
        if not callable(getattr(durable_store, "mark_budget_revocation_failed", None)):
            raise TypeError("durable_store must expose mark_budget_revocation_failed()")
        if not callable(getattr(budget_ledger, "revoke_subtree", None)):
            raise TypeError("budget_ledger must expose revoke_subtree()")
        self._store = durable_store
        self._ledger = budget_ledger

    def reconcile(self) -> dict[str, object]:
        completed: list[str] = []
        failed: list[dict[str, str]] = []
        pending = self._store.pending_budget_revocations()
        for item in pending:
            grant_id = item.get("grant_id")
            if not isinstance(grant_id, str) or not grant_id.strip():
                raise EmergencyStopReconciliationError("outbox contains invalid grant identity")
            try:
                self._ledger.revoke_subtree(grant_id=grant_id)
                self._store.mark_budget_revocation_completed(grant_id=grant_id)
                completed.append(grant_id)
            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"[:1000]
                self._store.mark_budget_revocation_failed(grant_id=grant_id, error=message)
                failed.append({"grant_id": grant_id, "error": message})
        return {"examined": len(pending), "completed": completed, "failed": failed}
