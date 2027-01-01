"""Bounded, sequential multi-agent collaboration orchestration.

The planner and executors are injected so the orchestration policy is testable
without a live model. This module never grants tools or performs side effects.
"""
from __future__ import annotations

import json
import hashlib
from dataclasses import dataclass
from typing import Callable


ALLOWED_AGENT_IDS = frozenset({
    "ai", "engineering", "research", "math", "finance", "data",
    "education", "legal", "health", "science", "creative", "security",
})
MAX_SUBTASKS = 3
MAX_SUBTASK_CHARS = 3000
MAX_TOTAL_SUBTASK_CHARS = 6000
MAX_PLAN_CHARS = 12000


@dataclass(frozen=True, slots=True)
class CollaborationStep:
    index: int
    title: str
    agent_id: str
    task: str
    answer: str

    def to_dict(self) -> dict[str, object]:
        return {
            "index": self.index,
            "title": self.title,
            "agent_id": self.agent_id,
            "task": self.task,
            "answer": self.answer,
            "evidence": {
                "source": "specialist_model_output",
                "agent_id": self.agent_id,
                "sha256": hashlib.sha256(self.answer.encode("utf-8")).hexdigest(),
                "externally_verified": False,
            },
        }


@dataclass(frozen=True, slots=True)
class CollaborationResult:
    goal: str
    steps: tuple[CollaborationStep, ...]
    final_review: str

    def to_dict(self) -> dict[str, object]:
        return {
            "workflow": "multi_agent",
            "goal": self.goal,
            "steps": [step.to_dict() for step in self.steps],
            "final_review": self.final_review,
            "execution_policy": "bounded_sequential_text_only",
            "verification": {
                "reviewer_ran": bool(self.final_review),
                "status": "reviewed_not_independently_verified",
                "external_sources_checked": False,
                "note": "Reviewer output is a model assessment; evidence hashes provide integrity references, not proof of factual correctness.",
            },
        }


class CollaborationPlanError(ValueError):
    """Raised when a generated plan violates the bounded plan contract."""


class MultiAgentCollaborationEngine:
    """Plan up to three specialist subtasks, execute sequentially, then review."""

    def __init__(
        self,
        planner: Callable[[str], str],
        executor: Callable[[str, str], str],
        reviewer: Callable[[str, str], str],
    ) -> None:
        self._planner = planner
        self._executor = executor
        self._reviewer = reviewer

    @staticmethod
    def _parse_plan(raw: str) -> tuple[str, list[dict[str, str]]]:
        if not isinstance(raw, str) or not raw.strip():
            raise CollaborationPlanError("planner returned an empty plan")
        if len(raw) > MAX_PLAN_CHARS:
            raise CollaborationPlanError("planner output exceeds the 12000-character limit")
        start, end = raw.find("{"), raw.rfind("}")
        if start < 0 or end <= start:
            raise CollaborationPlanError("planner must return one JSON object")
        try:
            payload = json.loads(raw[start:end + 1])
        except json.JSONDecodeError as exc:
            raise CollaborationPlanError("planner returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise CollaborationPlanError("plan must be a JSON object")
        goal = payload.get("goal")
        tasks = payload.get("subtasks")
        if not isinstance(goal, str) or not goal.strip() or len(goal) > 500:
            raise CollaborationPlanError("plan goal must be 1-500 characters")
        if not isinstance(tasks, list) or not 2 <= len(tasks) <= MAX_SUBTASKS:
            raise CollaborationPlanError(f"plan must contain 2-{MAX_SUBTASKS} subtasks")
        validated: list[dict[str, str]] = []
        seen_titles: set[str] = set()
        seen_tasks: set[str] = set()
        total_task_chars = 0
        for item in tasks:
            if not isinstance(item, dict):
                raise CollaborationPlanError("each subtask must be an object")
            title, agent_id, task = item.get("title"), item.get("agent_id"), item.get("task")
            if not isinstance(title, str) or not title.strip() or len(title) > 120:
                raise CollaborationPlanError("subtask title must be 1-120 characters")
            if not isinstance(agent_id, str) or agent_id not in ALLOWED_AGENT_IDS:
                raise CollaborationPlanError("subtask requested an unknown specialist")
            if not isinstance(task, str) or not task.strip() or len(task) > MAX_SUBTASK_CHARS:
                raise CollaborationPlanError("subtask must be 1-3000 characters")
            normalized_title = " ".join(title.casefold().split())
            normalized_task = " ".join(task.casefold().split())
            if normalized_title in seen_titles:
                raise CollaborationPlanError("subtask titles must be unique")
            if normalized_task in seen_tasks:
                raise CollaborationPlanError("subtask tasks must be distinct")
            seen_titles.add(normalized_title)
            seen_tasks.add(normalized_task)
            total_task_chars += len(task.strip())
            if total_task_chars > MAX_TOTAL_SUBTASK_CHARS:
                raise CollaborationPlanError("combined subtask text exceeds the 6000-character limit")
            validated.append({"title": title.strip(), "agent_id": agent_id, "task": task.strip()})
        return goal.strip(), validated

    def run(self, task: str) -> CollaborationResult:
        if not isinstance(task, str) or not task.strip():
            raise ValueError("task must not be empty")
        if len(task) > 8000:
            raise ValueError("task exceeds the 8000-character limit")

        goal, plan = self._parse_plan(self._planner(task))
        steps: list[CollaborationStep] = []
        for index, item in enumerate(plan, start=1):
            # Sequential by design: no unbounded fan-out or hidden parallel spend.
            answer = self._executor(item["agent_id"], item["task"])
            if not isinstance(answer, str) or not answer.strip():
                raise RuntimeError(f"specialist {item['agent_id']} returned no answer")
            steps.append(CollaborationStep(
                index=index,
                title=item["title"],
                agent_id=item["agent_id"],
                task=item["task"],
                answer=answer.strip(),
            ))

        evidence = "\n\n".join(
            f"SUBTASK {step.index} — {step.title} ({step.agent_id})\n{step.answer}"
            for step in steps
        )
        final_review = self._reviewer(task, evidence)
        if not isinstance(final_review, str) or not final_review.strip():
            raise RuntimeError("independent reviewer returned no review")
        return CollaborationResult(goal=goal, steps=tuple(steps), final_review=final_review.strip())
