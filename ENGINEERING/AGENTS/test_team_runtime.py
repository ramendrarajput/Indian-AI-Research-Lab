import unittest

from ENGINEERING.AGENTS.team_runtime import PROFILE_BY_ID, SpecialistAgentTeam, infer_capabilities


class FakeAgent:
    def __init__(self, profile, task):
        self.profile = profile
        self.task = task

    def run(self, observation):
        return {
            "execution": type(
                "Execution",
                (),
                {"metadata": {"output": f"{self.profile.name}: {observation}"}},
            )()
        }


class SpecialistAgentTeamTests(unittest.TestCase):
    def setUp(self):
        self.created = []

        def factory(profile, task):
            agent = FakeAgent(profile, task)
            self.created.append(agent)
            return agent

        self.team = SpecialistAgentTeam(factory)

    def test_auto_routes_software_task(self):
        result = self.team.run("Debug this Python API error")
        self.assertEqual(result.selected_agent, "engineering")
        self.assertIn("Software Engineering Agent", result.answer)

    def test_manual_selection_overrides_auto_route(self):
        result = self.team.run("Explain a quantum circuit", agent_id="creative")
        self.assertEqual(result.selected_agent, "creative")

    def test_optional_reviewer_runs_as_second_agent(self):
        result = self.team.run("Research this topic", collaborate=True)
        self.assertEqual(len(self.created), 2)
        self.assertEqual(result.reviewer_name, PROFILE_BY_ID["research"].name)
        self.assertTrue(result.review)

    def test_unknown_agent_is_rejected(self):
        with self.assertRaises(ValueError):
            self.team.run("Do a task", agent_id="unknown")

    def test_empty_task_is_rejected(self):
        with self.assertRaises(ValueError):
            self.team.run("   ")

    def test_task_length_is_bounded(self):
        with self.assertRaises(ValueError):
            self.team.run("x" * 8001)

    def test_capability_inference(self):
        self.assertEqual(infer_capabilities("Write Python code"), ("coding",))

    def test_quantum_explanation_routes_to_science_not_education(self):
        self.assertEqual(infer_capabilities("Explain a quantum circuit"), ("science",))

    def test_hindi_python_question_routes_to_engineering(self):
        self.assertEqual(infer_capabilities("Python code me bug ko debug karo"), ("coding",))

    def test_finance_question_routes_to_finance(self):
        self.assertEqual(infer_capabilities("Compare mutual fund investment and tax"), ("finance",))

    def test_health_question_routes_to_health(self):
        self.assertEqual(infer_capabilities("What do these symptoms mean?"), ("health",))

    def test_generic_question_defaults_to_research(self):
        self.assertEqual(infer_capabilities("Can you help me with this?"), ("research",))


if __name__ == "__main__":
    unittest.main()
