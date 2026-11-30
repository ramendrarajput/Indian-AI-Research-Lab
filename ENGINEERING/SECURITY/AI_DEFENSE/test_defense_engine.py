import unittest

from defense_engine import (
    DefensiveThreatMonitor, RecommendedResponse, SecuritySignal, Severity, SignalKind
)


class DefensiveThreatMonitorTests(unittest.TestCase):
    def setUp(self):
        self.monitor = DefensiveThreatMonitor()

    def signal(self, kind, confidence=1.0, source="agent:test", resource="runtime:tools"):
        return SecuritySignal(
            kind=kind, source_id=source, resource=resource,
            detail="test telemetry", confidence=confidence
        )

    def test_empty_input_returns_no_assessments(self):
        self.assertEqual(self.monitor.assess([]), ())

    def test_low_risk_signal_is_observe_only(self):
        result = self.monitor.assess([self.signal(SignalKind.AUTH_FAILURE)])
        self.assertEqual(result[0].severity, Severity.LOW)
        self.assertEqual(result[0].recommended_response, RecommendedResponse.OBSERVE)

    def test_correlated_signals_raise_severity(self):
        result = self.monitor.assess([
            self.signal(SignalKind.PROMPT_INJECTION),
            self.signal(SignalKind.TOOL_SCOPE_VIOLATION),
            self.signal(SignalKind.INTEGRITY_MISMATCH),
        ])[0]
        self.assertEqual(result.severity, Severity.CRITICAL)
        self.assertEqual(result.recommended_response,
                         RecommendedResponse.ISOLATE_COMPONENT_PENDING_APPROVAL)

    def test_duplicate_kind_does_not_inflate_score(self):
        one = self.monitor.assess([self.signal(SignalKind.POLICY_DENIAL)])[0]
        many = self.monitor.assess([
            self.signal(SignalKind.POLICY_DENIAL) for _ in range(50)
        ])[0]
        self.assertEqual(one.score, many.score)

    def test_signals_are_grouped_by_source_and_resource(self):
        result = self.monitor.assess([
            self.signal(SignalKind.PROMPT_INJECTION, source="agent:a"),
            self.signal(SignalKind.INTEGRITY_MISMATCH, source="agent:b"),
        ])
        self.assertEqual(len(result), 2)

    def test_confidence_is_validated(self):
        with self.assertRaises(ValueError):
            self.signal(SignalKind.AUTH_FAILURE, confidence=1.5)

    def test_thresholds_are_validated(self):
        with self.assertRaises(ValueError):
            DefensiveThreatMonitor(medium_threshold=60, high_threshold=50)


if __name__ == "__main__":
    unittest.main()
