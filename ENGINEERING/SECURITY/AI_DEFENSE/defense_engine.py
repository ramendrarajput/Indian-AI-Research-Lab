"""
Project BRAHMA — Defensive AI Threat Monitoring (initial foundation).

This module analyzes defensive telemetry supplied by trusted host systems.
It does not scan or access third-party systems, exploit vulnerabilities, execute
countermeasures, or block network traffic. It emits explainable alerts and
recommended response levels for an authorized incident-response controller.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Iterable, Optional


class SignalKind(str, Enum):
    AUTH_FAILURE = "auth_failure"
    POLICY_DENIAL = "policy_denial"
    RATE_ANOMALY = "rate_anomaly"
    PROMPT_INJECTION = "prompt_injection"
    TOOL_SCOPE_VIOLATION = "tool_scope_violation"
    INTEGRITY_MISMATCH = "integrity_mismatch"
    UNEXPECTED_EGRESS = "unexpected_egress"
    MODEL_BEHAVIOR_ANOMALY = "model_behavior_anomaly"
    PRIVILEGE_CHANGE = "privilege_change"


class Severity(str, Enum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class RecommendedResponse(str, Enum):
    OBSERVE = "observe"
    REVIEW = "human_review"
    RESTRICT_CAPABILITY = "restrict_capability_pending_approval"
    ISOLATE_COMPONENT_PENDING_APPROVAL = "isolate_component_pending_authorized_response"


@dataclass(frozen=True, slots=True)
class SecuritySignal:
    kind: SignalKind
    source_id: str
    resource: str
    detail: str = ""
    confidence: float = 1.0
    observed_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    correlation_id: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.source_id.strip() or not self.resource.strip():
            raise ValueError("source_id and resource must not be empty")
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError("confidence must be between 0.0 and 1.0")


@dataclass(frozen=True, slots=True)
class ThreatAssessment:
    source_id: str
    resource: str
    score: int
    severity: Severity
    signals: tuple[SignalKind, ...]
    reasons: tuple[str, ...]
    recommended_response: RecommendedResponse
    assessed_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


_WEIGHTS = {
    SignalKind.AUTH_FAILURE: 8,
    SignalKind.POLICY_DENIAL: 10,
    SignalKind.RATE_ANOMALY: 18,
    SignalKind.PROMPT_INJECTION: 22,
    SignalKind.TOOL_SCOPE_VIOLATION: 28,
    SignalKind.INTEGRITY_MISMATCH: 35,
    SignalKind.UNEXPECTED_EGRESS: 30,
    SignalKind.MODEL_BEHAVIOR_ANOMALY: 18,
    SignalKind.PRIVILEGE_CHANGE: 32,
}


class DefensiveThreatMonitor:
    """
    Explainable, deterministic first-pass threat scorer.

    Signals must come from trusted telemetry adapters. The monitor deliberately
    recommends responses rather than executing disruptive containment itself.
    """

    def __init__(self, *, medium_threshold: int = 25,
                 high_threshold: int = 50, critical_threshold: int = 75):
        if not 0 < medium_threshold < high_threshold < critical_threshold <= 100:
            raise ValueError("thresholds must satisfy 0 < medium < high < critical <= 100")
        self.medium_threshold = medium_threshold
        self.high_threshold = high_threshold
        self.critical_threshold = critical_threshold

    def assess(self, signals: Iterable[SecuritySignal]) -> tuple[ThreatAssessment, ...]:
        grouped: dict[tuple[str, str], list[SecuritySignal]] = {}
        for signal in signals:
            grouped.setdefault((signal.source_id, signal.resource), []).append(signal)

        assessments = []
        for (source_id, resource), group in grouped.items():
            # Count each distinct signal kind once per assessment to avoid
            # unbounded score inflation from duplicated telemetry.
            unique: dict[SignalKind, SecuritySignal] = {}
            for signal in group:
                current = unique.get(signal.kind)
                if current is None or signal.confidence > current.confidence:
                    unique[signal.kind] = signal

            score = min(100, sum(
                round(_WEIGHTS[kind] * signal.confidence)
                for kind, signal in unique.items()
            ))
            if score >= self.critical_threshold:
                severity = Severity.CRITICAL
                response = RecommendedResponse.ISOLATE_COMPONENT_PENDING_APPROVAL
            elif score >= self.high_threshold:
                severity = Severity.HIGH
                response = RecommendedResponse.RESTRICT_CAPABILITY
            elif score >= self.medium_threshold:
                severity = Severity.MEDIUM
                response = RecommendedResponse.REVIEW
            elif score > 0:
                severity = Severity.LOW
                response = RecommendedResponse.OBSERVE
            else:
                severity = Severity.INFO
                response = RecommendedResponse.OBSERVE

            reasons = tuple(
                f"{kind.value}: {signal.detail or 'signal observed'} "
                f"(confidence={signal.confidence:.2f})"
                for kind, signal in sorted(unique.items(), key=lambda item: item[0].value)
            )
            assessments.append(ThreatAssessment(
                source_id=source_id,
                resource=resource,
                score=score,
                severity=severity,
                signals=tuple(sorted(unique.keys(), key=lambda item: item.value)),
                reasons=reasons,
                recommended_response=response,
            ))
        return tuple(sorted(assessments, key=lambda item: item.score, reverse=True))
