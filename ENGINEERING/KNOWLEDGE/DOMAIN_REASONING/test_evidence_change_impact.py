import unittest

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.evidence_change_impact import (
    assess_evidence_change_impact,
)


def report(evaluated_at, rows):
    return {
        "model_id": "model-1",
        "policy": {"evaluated_at": evaluated_at},
        "references": rows,
    }


def ref(record="eq-1", evidence="e-1", source="s-1", freshness="fresh",
        hash_status="verified", findings=None):
    return {
        "record_id": record, "evidence_id": evidence, "source_id": source,
        "freshness_status": freshness, "content_hash_status": hash_status,
        "findings": findings or [],
    }


class TestEvidenceChangeImpact(unittest.TestCase):
    def test_detects_freshness_change_and_marks_record(self):
        result = assess_evidence_change_impact(
            report("t1", [ref()]),
            report("t2", [ref(freshness="stale", findings=["source_stale"])]),
        )
        self.assertEqual(result["status"], "revalidation_required")
        self.assertEqual(result["affected_record_ids"], ["eq-1"])
        self.assertEqual(result["records"][0]["changes"][0]["changed_fields"], [
            "freshness_status", "findings"
        ])

    def test_detects_added_and_removed_references(self):
        result = assess_evidence_change_impact(
            report("t1", [ref()]),
            report("t2", [ref(record="eq-2", evidence="e-2")]),
        )
        self.assertEqual(result["change_count"], 2)
        self.assertEqual(result["affected_record_ids"], ["eq-1", "eq-2"])

    def test_no_change_does_not_request_revalidation(self):
        result = assess_evidence_change_impact(report("t1", [ref()]), report("t2", [ref()]))
        self.assertEqual(result["status"], "no_evidence_change_detected")
        self.assertFalse(result["revalidation_required"])

    def test_detects_hash_verification_state_change(self):
        result = assess_evidence_change_impact(
            report("t1", [ref(hash_status="recorded_only")]),
            report("t2", [ref(hash_status="mismatch", findings=["source_content_hash_mismatch"])]),
        )
        self.assertEqual(result["records"][0]["changes"][0]["changed_fields"], [
            "content_hash_status", "findings"
        ])

    def test_detects_source_version_hash_change(self):
        result = assess_evidence_change_impact(
            report("t1", [dict(ref(), source_content_hash="a" * 64)]),
            report("t2", [dict(ref(), source_content_hash="b" * 64)]),
        )
        self.assertEqual(
            result["records"][0]["changes"][0]["changed_fields"],
            ["source_content_hash"],
        )

    def test_rejects_duplicate_snapshot_reference(self):
        with self.assertRaises(ValueError):
            assess_evidence_change_impact(report("t1", [ref(), ref()]), report("t2", []))


if __name__ == "__main__":
    unittest.main()
