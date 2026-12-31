"""Crash-restart reconciliation for durable Emergency Stop work."""
from __future__ import annotations
from typing import Any, Callable

class EmergencyStopReconciliationError(RuntimeError):
    """Raised when pending work cannot be safely reconciled."""

class EmergencyStopReconciler:
    """Reconcile durable revocations and dispatch leases without replaying work.

    The provider verifier must return an explicit outcome plus an evidence
    reference. A verified not_executed result permits a separately authorized
    retry decision, but this reconciler never re-dispatches the operation.
    """
    def __init__(
        self, *, durable_store: Any, budget_ledger: Any,
        outcome_verifier: Callable[..., dict[str, str]] | None = None,
    ):
        required_store = (
            "pending_budget_revocations", "mark_budget_revocation_completed",
            "mark_budget_revocation_failed", "unresolved_dispatches",
            "finish_dispatch", "record_dispatch_reconciliation",
        )
        if any(not callable(getattr(durable_store, name, None)) for name in required_store):
            raise TypeError("durable_store lacks required reconciliation APIs")
        if not callable(getattr(budget_ledger, "revoke_subtree", None)):
            raise TypeError("budget_ledger must expose revoke_subtree()")
        if outcome_verifier is not None and not callable(outcome_verifier):
            raise TypeError("outcome_verifier must be callable")
        self._store = durable_store
        self._ledger = budget_ledger
        self._verify_outcome = outcome_verifier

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

        leases = self._store.unresolved_dispatches()
        dispatch_results: list[dict[str, str]] = []
        if self._verify_outcome is None:
            dispatch_results = [
                {"execution_id": str(x["execution_id"]), "outcome": "verification_required"}
                for x in leases
            ]
        else:
            for lease in leases:
                execution_id = lease.get("execution_id")
                if not isinstance(execution_id, str) or not execution_id.strip():
                    raise EmergencyStopReconciliationError("lease contains invalid execution identity")
                try:
                    verdict = self._verify_outcome(
                        execution_id=execution_id,
                        scopes_json=lease.get("scopes_json"),
                        admitted_at=lease.get("admitted_at"),
                    )
                    if not isinstance(verdict, dict):
                        raise EmergencyStopReconciliationError("provider verifier returned no structured evidence")
                    outcome = verdict.get("outcome")
                    evidence_ref = verdict.get("evidence_ref")
                    if outcome not in ("completed", "not_executed", "unknown"):
                        raise EmergencyStopReconciliationError("provider outcome is not explicitly verified")
                    if not isinstance(evidence_ref, str) or not evidence_ref.strip():
                        raise EmergencyStopReconciliationError("provider evidence reference is missing")
                    self._store.finish_dispatch(
                        execution_id=execution_id,
                        status="returned" if outcome == "completed" else "uncertain",
                    )
                    self._store.record_dispatch_reconciliation(
                        execution_id=execution_id,
                        outcome=outcome,
                        evidence_ref=evidence_ref,
                    )
                    dispatch_results.append({
                        "execution_id": execution_id,
                        "outcome": outcome,
                        "retry_permitted": "true" if outcome == "not_executed" else "false",
                    })
                except Exception as exc:
                    failed.append({
                        "execution_id": execution_id,
                        "error": f"{type(exc).__name__}: {exc}"[:1000],
                    })
        return {
            "examined": len(pending),
            "completed": completed,
            "failed": failed,
            "dispatch_leases_examined": len(leases),
            "dispatch_results": dispatch_results,
        }
