"""Runtime/SAEL protected facade for scientific validation history."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable


@dataclass(frozen=True, slots=True)
class ScientificHistoryAccessAudit:
    principal_id: str
    action: str
    resource: str
    allowed: bool
    reason: str
    timestamp: datetime


class SQLiteScientificHistoryAccessAuditStore:
    """Durable audit sink; failure prevents the protected operation."""

    def __init__(self, database: str | Path) -> None:
        self.database = str(database)
        with sqlite3.connect(self.database) as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS scientific_history_access_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    principal_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    resource TEXT NOT NULL,
                    allowed INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    timestamp TEXT NOT NULL
                )
            """)

    def __call__(self, record: ScientificHistoryAccessAudit) -> None:
        if not isinstance(record, ScientificHistoryAccessAudit):
            raise TypeError("record must be ScientificHistoryAccessAudit")
        with sqlite3.connect(self.database) as connection:
            connection.execute("""
                INSERT INTO scientific_history_access_audit
                (principal_id, action, resource, allowed, reason, timestamp)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (record.principal_id, record.action, record.resource,
                  int(record.allowed), record.reason, record.timestamp.isoformat()))

    def list_records(self, *, principal_id: str | None = None):
        query = ("SELECT principal_id, action, resource, allowed, reason, timestamp "
                 "FROM scientific_history_access_audit")
        params: tuple[Any, ...] = ()
        if principal_id is not None:
            if not isinstance(principal_id, str) or not principal_id.strip():
                raise ValueError("principal_id must be non-empty")
            query += " WHERE principal_id=?"
            params = (principal_id,)
        query += " ORDER BY id"
        with sqlite3.connect(self.database) as connection:
            rows = connection.execute(query, params).fetchall()
        return [ScientificHistoryAccessAudit(
            principal_id=row[0], action=row[1], resource=row[2],
            allowed=bool(row[3]), reason=row[4],
            timestamp=datetime.fromisoformat(row[5]),
        ) for row in rows]


class AuthorizedScientificValidationHistory:
    """Policy-gated history facade; never exposes the underlying store."""

    def __init__(self, *, history: Any, principal_id: str,
                 authorizer: Callable[..., Any], audit_sink: Callable[..., None]) -> None:
        if history is None or not isinstance(principal_id, str) or not principal_id.strip():
            raise TypeError("history and a non-empty trusted principal_id are required")
        if not callable(authorizer) or not callable(audit_sink):
            raise TypeError("authorizer and durable audit_sink are required")
        for method in ("append_report", "get_event", "list_events", "verify_chain"):
            if not callable(getattr(history, method, None)):
                raise TypeError(f"history must implement {method}()")
        self.__history = history
        self.__principal_id = principal_id
        self.__authorizer = authorizer
        self.__audit_sink = audit_sink

    def _invoke(self, method: str, *, action: str, resource: str, args: tuple,
                kwargs: dict | None = None):
        try:
            decision = self.__authorizer(
                principal_id=self.__principal_id, action=action, resource=resource
            )
            allowed = getattr(decision, "allowed", decision) is True
            reason = getattr(decision, "reason",
                             "explicit_allow" if allowed else "authorization_denied")
        except Exception:
            allowed, reason = False, "authorization_exception"
        record = ScientificHistoryAccessAudit(
            principal_id=self.__principal_id, action=action, resource=resource,
            allowed=allowed, reason=str(reason), timestamp=datetime.now(timezone.utc),
        )
        # Do not disclose data or mutate the history unless the decision itself
        # has been durably recorded.
        try:
            self.__audit_sink(record)
        except Exception as exc:
            raise PermissionError("Scientific history audit sink unavailable") from exc
        if not allowed:
            raise PermissionError(f"SAEL denied {action} on {resource}")
        return getattr(self.__history, method)(*args, **(kwargs or {}))

    def append_report(self, report, *, event_id: str):
        model_id = report.get("model_id") if isinstance(report, dict) else None
        if not isinstance(model_id, str) or not model_id.strip():
            raise ValueError("report.model_id must be a non-empty string")
        return self._invoke(
            "append_report", action="scientific_validation.history.append",
            resource=f"scientific-validation/model/{model_id}/event/{event_id}",
            args=(report,), kwargs={"event_id": event_id},
        )

    def get_event(self, event_id: str):
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("event_id must be non-empty")
        return self._invoke(
            "get_event", action="scientific_validation.history.read",
            resource=f"scientific-validation/event/{event_id}", args=(event_id,),
        )

    def list_events(self, model_id: str):
        if not isinstance(model_id, str) or not model_id.strip():
            raise ValueError("model_id must be non-empty")
        return self._invoke(
            "list_events", action="scientific_validation.history.read",
            resource=f"scientific-validation/model/{model_id}/history", args=(model_id,),
        )

    def verify_chain(self, model_id: str):
        if not isinstance(model_id, str) or not model_id.strip():
            raise ValueError("model_id must be non-empty")
        return self._invoke(
            "verify_chain", action="scientific_validation.history.verify",
            resource=f"scientific-validation/model/{model_id}/integrity",
            args=(model_id,),
        )
