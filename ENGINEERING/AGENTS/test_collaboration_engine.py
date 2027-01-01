import unittest

from ENGINEERING.AGENTS.collaboration_engine import (
    CollaborationPlanError,
    MultiAgentCollaborationEngine,
)


class CollaborationEngineTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        def planner(task):
            return (
                '{"goal":"Prepare a safe project plan","subtasks":['
                '{"title":"Architecture","agent_id":"ai","task":"Review the AI architecture"},'
                '{"title":"Security","agent_id":"security","task":"Review defensive security"}]}'
            )
        def executor(agent_id, task):
            self.calls.append((agent_id, task))
            return f"{agent_id} completed analysis"
        def reviewer(task, evidence):
            self.calls.append(("reviewer", evidence))
            return '{"decision":"accept","rationale":"Reviewed: no unsupported action claims."}'
        self.engine = MultiAgentCollaborationEngine(planner, executor, reviewer)

    def test_executes_bounded_subtasks_sequentially_then_reviews(self):
        result = self.engine.run("Create a safe AI project plan")
        self.assertEqual([x.agent_id for x in result.steps], ["ai", "security"])
        self.assertEqual([x[0] for x in self.calls], ["ai", "security", "reviewer"])
        self.assertIn("Reviewed", result.final_review)
        self.assertFalse(result.revision_used)
        self.assertEqual(result.review_status, "accepted")
        payload = result.to_dict()
        self.assertEqual(payload["execution_policy"], "bounded_sequential_text_only")
        self.assertEqual(payload["verification"]["status"], "reviewed_not_independently_verified")
        self.assertFalse(payload["verification"]["external_sources_checked"])
        evidence = payload["steps"][0]["evidence"]
        self.assertEqual(evidence["source"], "specialist_model_output")
        self.assertFalse(evidence["externally_verified"])
        self.assertEqual(len(evidence["sha256"]), 64)

    def test_rejects_more_than_three_subtasks(self):
        engine = MultiAgentCollaborationEngine(
            lambda _: '{"goal":"x","subtasks":[' + ",".join(
                '{"title":"t","agent_id":"ai","task":"x"}' for _ in range(4)
            ) + ']}',
            lambda _a, _t: "ok",
            lambda _t, _e: "review",
        )
        with self.assertRaises(CollaborationPlanError):
            engine.run("Plan")

    def test_rejects_unknown_agent(self):
        engine = MultiAgentCollaborationEngine(
            lambda _: '{"goal":"x","subtasks":[{"title":"t","agent_id":"shell","task":"run command"},{"title":"t2","agent_id":"ai","task":"review"}]}',
            lambda _a, _t: "ok",
            lambda _t, _e: "review",
        )
        with self.assertRaises(CollaborationPlanError):
            engine.run("Plan")

    def test_rejects_malformed_plan(self):
        engine = MultiAgentCollaborationEngine(lambda _: "not JSON", lambda _a, _t: "ok", lambda _t, _e: "review")
        with self.assertRaises(CollaborationPlanError):
            engine.run("Plan")

    def test_rejects_duplicate_subtask_tasks_case_insensitively(self):
        raw = (
            '{"goal":"x","subtasks":['
            '{"title":"First","agent_id":"ai","task":"Review system safety"},'
            '{"title":"Second","agent_id":"security","task":"  review   SYSTEM safety  "}]}'
        )
        engine = MultiAgentCollaborationEngine(lambda _: raw, lambda _a, _t: "ok", lambda _t, _e: "review")
        with self.assertRaises(CollaborationPlanError):
            engine.run("Plan")

    def test_rejects_duplicate_subtask_titles(self):
        raw = (
            '{"goal":"x","subtasks":['
            '{"title":"Architecture","agent_id":"ai","task":"Review model design"},'
            '{"title":" architecture ","agent_id":"security","task":"Review access controls"}]}'
        )
        engine = MultiAgentCollaborationEngine(lambda _: raw, lambda _a, _t: "ok", lambda _t, _e: "review")
        with self.assertRaises(CollaborationPlanError):
            engine.run("Plan")

    def test_rejects_excessive_combined_subtask_text(self):
        raw = (
            '{"goal":"x","subtasks":['
            '{"title":"One","agent_id":"ai","task":"' + ("a" * 3000) + '"},'
            '{"title":"Two","agent_id":"security","task":"' + ("b" * 3000) + '"},'
            '{"title":"Three","agent_id":"research","task":"c"}]}'
        )
        engine = MultiAgentCollaborationEngine(lambda _: raw, lambda _a, _t: "ok", lambda _t, _e: "review")
        with self.assertRaises(CollaborationPlanError):
            engine.run("Plan")

    def test_rejects_oversized_planner_output(self):
        engine = MultiAgentCollaborationEngine(lambda _: " " * 12001, lambda _a, _t: "ok", lambda _t, _e: "review")
        with self.assertRaises(CollaborationPlanError):
            engine.run("Plan")

    def test_runs_one_targeted_revision_then_accepts(self):
        decisions = [
            '{"decision":"revise","rationale":"Need a security check.","agent_id":"security","revision_task":"Check access boundary controls."}',
            '{"decision":"accept","rationale":"The revision addresses the gap."}',
        ]
        calls = []
        def executor(agent_id, task):
            calls.append((agent_id, task))
            return "Focused security review completed."
        engine = MultiAgentCollaborationEngine(
            lambda _: '{"goal":"x","subtasks":[{"title":"One","agent_id":"ai","task":"Analyze design"},{"title":"Two","agent_id":"research","task":"Review evidence"}]}',
            executor,
            lambda _task, _evidence: decisions.pop(0),
        )
        result = engine.run("Build a safe system")
        self.assertTrue(result.revision_used)
        self.assertEqual(result.review_status, "accepted")
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[-1][0], "security")
        self.assertEqual(len(result.steps), 3)

    def test_stops_after_one_revision_if_reviewer_still_requests_revision(self):
        decisions = [
            '{"decision":"revise","rationale":"First gap.","agent_id":"security","revision_task":"Check access controls."}',
            '{"decision":"revise","rationale":"Another gap.","agent_id":"research","revision_task":"Check source quality."}',
        ]
        calls = []
        def executor(agent_id, task):
            calls.append(agent_id)
            return "Checked."
        engine = MultiAgentCollaborationEngine(
            lambda _: '{"goal":"x","subtasks":[{"title":"One","agent_id":"ai","task":"Analyze design"},{"title":"Two","agent_id":"research","task":"Review research"}]}',
            executor,
            lambda _task, _evidence: decisions.pop(0),
        )
        result = engine.run("Build a safe system")
        self.assertEqual(result.review_status, "revision_limit_reached")
        self.assertEqual(len(calls), 3)

    def test_rejects_unknown_revision_specialist(self):
        with self.assertRaises(RuntimeError):
            MultiAgentCollaborationEngine._parse_review('{"decision":"revise","rationale":"Need more.","agent_id":"shell","revision_task":"Run a shell command."}')

    def test_rejects_unstructured_reviewer_output(self):
        with self.assertRaises(RuntimeError):
            MultiAgentCollaborationEngine._parse_review("looks good")

    def test_rejects_empty_task(self):
        with self.assertRaises(ValueError):
            self.engine.run("  ")


if __name__ == "__main__":
    unittest.main()
