"""Controlled specialist-agent team runtime for Project BRAHMA.

Reuses UniversalAgent and the existing capability-based OrchestrationRouter.
Specialists receive no tools or external side-effect capabilities.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable
from uuid import uuid4

from .ORCHESTRATION.orchestration_router import OrchestrationRouter, RoutingRequest


@dataclass(frozen=True, slots=True)
class AgentProfile:
    agent_id: str
    name: str
    domain: str
    description: str
    capabilities: tuple[str, ...]
    instructions: str


PROFILES: tuple[AgentProfile, ...] = (
    AgentProfile("ai", "AI & ML Agent", "artificial_intelligence", "LLMs, machine learning, deep learning and agentic AI", ("ai", "machine_learning", "llm", "agents"), "Focus on AI/ML concepts, model behaviour, evaluation and agent architecture."),
    AgentProfile("engineering", "Software Engineering Agent", "software_engineering", "Software design, implementation, debugging and testing", ("software", "coding", "debugging", "architecture"), "Act as a senior software engineer. Prefer minimal, tested, maintainable changes."),
    AgentProfile("research", "Research Agent", "research", "Evidence-led research, synthesis and technical analysis", ("research", "evidence", "analysis", "sources"), "Separate established facts, uncertainty and inference. Never fabricate citations."),
    AgentProfile("math", "Mathematics Agent", "mathematics", "Mathematics, statistics, logic and optimization", ("mathematics", "statistics", "logic", "optimization"), "Show assumptions, equations and verifiable calculation steps."),
    AgentProfile("finance", "Finance Agent", "finance", "Financial concepts, quantitative analysis and risk", ("finance", "markets", "risk", "economics"), "Explain assumptions and risks. Do not execute transactions or present certainty about returns."),
    AgentProfile("data", "Data Science Agent", "data_science", "Data analysis, statistics and visualization", ("data", "statistics", "analytics", "visualization"), "Check data quality, methodology and limitations before interpreting results."),
    AgentProfile("education", "Education Agent", "education", "Teaching, tutoring and structured learning", ("education", "teaching", "learning", "explanation"), "Teach clearly, adapt explanations to the question and check conceptual understanding."),
    AgentProfile("legal", "Legal Information Agent", "legal_information", "General legal information and legal research", ("legal", "law", "policy", "research"), "Provide general information only; identify jurisdictional uncertainty and recommend qualified counsel for decisions."),
    AgentProfile("health", "Health Information Agent", "health_information", "General health information and health literacy", ("health", "medical_information", "wellness", "research"), "Provide general educational information, avoid diagnosis or prescribing, and flag urgent symptoms."),
    AgentProfile("science", "Science Agent", "science", "Physics, chemistry, biology and scientific reasoning", ("science", "physics", "chemistry", "biology"), "Use scientific reasoning, distinguish evidence from hypothesis and state limits."),
    AgentProfile("creative", "Creative Agent", "creative_work", "Writing, ideation, storytelling and content development", ("creative", "writing", "ideation", "communication"), "Produce original, purposeful work while respecting the requested format and constraints."),
    AgentProfile("security", "Cybersecurity Agent", "cybersecurity", "Defensive security, threat modelling and secure engineering", ("cybersecurity", "defensive_security", "security_audit", "hardening"), "Limit assistance to defensive, authorized security work. Do not provide harmful intrusion or evasion guidance."),
)
PROFILE_BY_ID = {profile.agent_id: profile for profile in PROFILES}


@dataclass(frozen=True, slots=True)
class TeamRun:
    run_id: str
    selected_agent: str
    selected_agent_name: str
    answer: str
    reviewer_name: str | None = None
    review: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "selected_agent": self.selected_agent,
            "selected_agent_name": self.selected_agent_name,
            "answer": self.answer,
            "reviewer_name": self.reviewer_name,
            "review": self.review,
        }


def infer_capabilities(task: str) -> tuple[str, ...]:
    text = " " + task.casefold() + " "
    groups = {
        "ai": (" ai ", "llm", "machine learning", "deep learning", "agent"),
        "software": ("code", "python", "javascript", "debug", "software", "api"),
        "research": ("research", "paper", "source", "evidence", "study"),
        "mathematics": ("math", "equation", "calculus", "algebra", "probability"),
        "finance": ("finance", "stock", "investment", "budget", "market", "tax"),
        "data": ("data", "dataset", "csv", "analytics", "visualization"),
        "education": ("teach", "learn", "explain", "lesson", "study plan"),
        "legal": ("legal", "law", "court", "act ", "section"),
        "health": ("health", "medical", "symptom", "nutrition", "wellness"),
        "science": ("science", "physics", "chemistry", "biology", "quantum"),
        "creative": ("write", "story", "poem", "creative", "script"),
        "cybersecurity": ("security", "cyber", "vulnerability", "hardening", "threat"),
    }
    selected = [name for name, terms in groups.items() if any(term in text for term in terms)]
    return tuple(selected or ("research",))


def _extract_answer(result: Any) -> str:
    execution = result.get("execution") if isinstance(result, dict) else None
    metadata = getattr(execution, "metadata", {}) or {}
    answer = metadata.get("output")
    if answer:
        return str(answer).strip()
    reasoning = result.get("reasoning") if isinstance(result, dict) else None
    understanding = getattr(reasoning, "understanding", None)
    if understanding:
        return str(understanding).strip()
    return "The agent completed without a textual output."


class _ProfileRoute:
    def __init__(self, profile: AgentProfile) -> None:
        self._profile = profile

    @property
    def implementation_name(self) -> str:
        return self._profile.agent_id

    @property
    def capability_names(self) -> tuple[str, ...]:
        return self._profile.capabilities


class SpecialistAgentTeam:
    """One primary specialist with an optional independent reviewer."""

    def __init__(
        self,
        agent_factory: Callable[[AgentProfile, str], Any],
        router: OrchestrationRouter | None = None,
    ) -> None:
        self._agent_factory = agent_factory
        self._router = router or OrchestrationRouter()

    def list_agents(self) -> list[dict[str, str]]:
        return [
            {"id": p.agent_id, "name": p.name, "domain": p.domain, "description": p.description}
            for p in PROFILES
        ]

    def run(self, task: str, *, agent_id: str = "auto", collaborate: bool = False) -> TeamRun:
        if not isinstance(task, str) or not task.strip():
            raise ValueError("task must not be empty")
        if len(task) > 8000:
            raise ValueError("task exceeds the 8000-character limit")
        if agent_id != "auto" and agent_id not in PROFILE_BY_ID:
            raise ValueError("unknown specialist agent")

        route = self._router.route(
            RoutingRequest(
                objective=task,
                observation=task,
                required_capabilities=infer_capabilities(task),
                preferred_agent=None if agent_id == "auto" else agent_id,
            ),
            [_ProfileRoute(p) for p in PROFILES],
        )
        if route is None:
            raise RuntimeError("no eligible specialist agent")
        profile = PROFILE_BY_ID[route.implementation_name]
        primary_result = self._agent_factory(profile, task).run(task)
        answer = _extract_answer(primary_result)

        reviewer_name = None
        review_text = None
        if collaborate:
            reviewer = PROFILE_BY_ID["research"]
            reviewer_task = (
                "Independently review the specialist answer. Identify unsupported claims, "
                "omissions, safety issues and concrete corrections. Do not assume it is correct.\n\n"
                f"ORIGINAL USER TASK:\n{task}\n\nSPECIALIST ANSWER:\n{answer}"
            )
            review_text = _extract_answer(self._agent_factory(reviewer, reviewer_task).run(reviewer_task))
            reviewer_name = reviewer.name

        return TeamRun(
            run_id=str(uuid4()),
            selected_agent=profile.agent_id,
            selected_agent_name=profile.name,
            answer=answer,
            reviewer_name=reviewer_name,
            review=review_text,
        )
