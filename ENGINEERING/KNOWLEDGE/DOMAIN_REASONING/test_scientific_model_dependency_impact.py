import unittest

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_model_dependency_impact import (
    resolve_scientific_model_dependencies,
)


class TestScientificModelDependencyImpact(unittest.TestCase):
    def setUp(self):
        self.models = {
            "model-A": {
                "model_id": "model-A",
                "provenance": [{
                    "record_id": "eq-A",
                    "evidence_refs": [{"evidence_id": "e-1", "source_id": "s-1"}],
                }],
                "depends_on_models": [],
            },
            "model-B": {
                "model_id": "model-B",
                "provenance": [],
                "depends_on_models": ["model-A"],
            },
            "model-C": {
                "model_id": "model-C",
                "provenance": [],
                "depends_on_models": ["model-B"],
            },
            "model-D": {
                "model_id": "model-D",
                "provenance": [],
                "depends_on_models": [],
            },
        }

    def test_direct_and_transitive_impact_ordered_by_dependency_distance(self):
        result = resolve_scientific_model_dependencies(
            self.models,
            changed_evidence_refs=[{"evidence_id": "e-1", "source_id": "s-1"}],
        )
        self.assertEqual(result["affected_model_ids"], ["model-A", "model-B", "model-C"])
        self.assertEqual([item["priority"] for item in result["revalidation_plan"]], [0, 1, 2])
        self.assertEqual(result["revalidation_plan"][0]["impact_type"], "direct_evidence")
        self.assertEqual(result["revalidation_plan"][1]["impact_type"], "transitive_dependency")
        self.assertFalse(result["execution_started"])
        self.assertTrue(all(not item["execution_authorized"] for item in result["revalidation_plan"]))

    def test_no_matching_evidence_returns_empty_plan(self):
        result = resolve_scientific_model_dependencies(
            self.models,
            changed_evidence_refs=[{"evidence_id": "unknown", "source_id": "s-1"}],
        )
        self.assertEqual(result["status"], "no_affected_models")
        self.assertEqual(result["revalidation_plan"], [])

    def test_multiple_roots_propagate_causes(self):
        models = dict(self.models)
        models["model-D"] = {
            "model_id": "model-D",
            "provenance": [{
                "record_id": "eq-D",
                "evidence_refs": [{"evidence_id": "e-1", "source_id": "s-1"}],
            }],
            "depends_on_models": [],
        }
        result = resolve_scientific_model_dependencies(
            models,
            changed_evidence_refs=[{"evidence_id": "e-1", "source_id": "s-1"}],
        )
        self.assertEqual(result["affected_model_ids"], ["model-A", "model-D", "model-B", "model-C"])
        # Independent evidence roots remain independent: model-D is not an
        # upstream dependency of model-A, so it must not be attributed as a
        # cause of model-B or model-C.
        self.assertEqual(
            result["revalidation_plan"][1]["impacted_by_model_ids"],
            ["model-D"],
        )
        self.assertEqual(
            result["revalidation_plan"][2]["impacted_by_model_ids"],
            ["model-A"],
        )
        self.assertEqual(
            result["revalidation_plan"][3]["impacted_by_model_ids"],
            ["model-A"],
        )

    def test_unknown_model_dependency_is_rejected(self):
        models = {"model-A": {"model_id": "model-A", "depends_on_models": ["missing"]}}
        with self.assertRaises(ValueError):
            resolve_scientific_model_dependencies(models, changed_evidence_refs=[])

    def test_cycle_is_bounded_and_reported(self):
        models = {
            "model-A": {
                "model_id": "model-A",
                "provenance": [{
                    "record_id": "eq-A",
                    "evidence_refs": [{"evidence_id": "e-1", "source_id": "s-1"}],
                }],
                "depends_on_models": ["model-B"],
            },
            "model-B": {
                "model_id": "model-B",
                "provenance": [],
                "depends_on_models": ["model-A"],
            },
        }
        result = resolve_scientific_model_dependencies(
            models, changed_evidence_refs=[{"evidence_id": "e-1", "source_id": "s-1"}]
        )
        self.assertEqual(result["affected_model_ids"], ["model-A", "model-B"])
        self.assertTrue(result["cycle_edges"])

    def test_safety_bound_and_bad_references(self):
        with self.assertRaises(ValueError):
            resolve_scientific_model_dependencies(
                self.models,
                changed_evidence_refs=[],
                max_models=0,
            )
        with self.assertRaises(ValueError):
            resolve_scientific_model_dependencies(
                self.models,
                changed_evidence_refs=[{"evidence_id": "", "source_id": "s-1"}],
            )


if __name__ == "__main__":
    unittest.main()
