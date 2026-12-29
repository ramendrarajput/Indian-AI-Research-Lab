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
    """Return the strongest domain capability using weighted intent signals.

    Specific domain terms outweigh generic verbs such as "explain" or "help".
    This avoids first-match routing (for example, "explain a quantum circuit"
    must route to Science rather than Education).
    """
    text = task.casefold()
    rules: dict[str, tuple[tuple[str, int], ...]] = {
        "ai": (("machine learning", 5), ("deep learning", 5), ("large language model", 5),
               ("llm", 4), ("agentic", 4), ("artificial intelligence", 4),
               ("neural network", 4), ("gemini", 3), ("model training", 3), (" ai ", 2)),
        "coding": (("debug", 5), ("python", 4), ("javascript", 4), ("typescript", 4),
                   ("api", 3), ("code", 3), ("programming", 4), ("software", 3),
                   ("repository", 2), ("bug", 3), ("कोड", 4), ("प्रोग्राम", 4),
                   ("सॉफ्टवेयर", 3), ("डीबग", 4)),
        "research": (("literature review", 5), ("research paper", 4), ("citation", 4),
                     ("references", 3), ("evidence", 3), ("research", 2), ("शोध", 3),
                     ("अनुसंधान", 3), ("स्रोत", 2)),
        "mathematics": (("calculus", 5), ("equation", 4), ("algebra", 4), ("probability", 4),
                        ("statistics", 3), ("optimization", 3), ("mathematics", 4),
                        ("गणित", 4), ("समीकरण", 4), ("प्रायिकता", 4)),
        "finance": (("investment", 5), ("stock market", 5), ("portfolio", 5), ("tax", 4),
                    ("loan", 3), ("budget", 3), ("finance", 4), ("financial", 4),
                    ("वित्त", 4), ("निवेश", 5), ("बजट", 3), ("शेयर", 4)),
        "data": (("data analysis", 5), ("dataset", 5), ("csv", 4), ("spreadsheet", 4),
                 ("analytics", 4), ("visualization", 3), ("data science", 4),
                 ("डेटा", 4), ("आंकड़े", 3), ("विश्लेषण", 2)),
        "education": (("teach me", 4), ("lesson plan", 5), ("study plan", 5),
                      ("tutorial", 4), ("course", 3), ("learn", 3), ("teaching", 4),
                      ("शिक्षा", 4), ("पढ़ाओ", 4), ("सीखना", 3), ("पाठ योजना", 5),
                      ("समझाओ", 1), ("explain", 1)),
        "legal": (("legal advice", 5), ("court", 4), ("statute", 4), ("law", 3),
                  ("legal", 4), ("act ", 2), ("section", 2), ("कानून", 4),
                  ("अधिनियम", 4), ("धारा", 3)),
        "health": (("symptom", 5), ("diagnosis", 5), ("medicine", 4), ("medical", 4),
                   ("health", 4), ("nutrition", 3), ("स्वास्थ्य", 4), ("लक्षण", 5),
                   ("दवा", 4), ("बीमारी", 4)),
        "science": (("quantum", 5), ("physics", 5), ("chemistry", 5), ("biology", 5),
                    ("scientific", 3), ("science", 4), ("experiment", 3),
                    ("विज्ञान", 4), ("भौतिक", 5), ("रसायन", 5), ("जीव विज्ञान", 5)),
        "creative": (("poem", 5), ("story", 4), ("screenplay", 5), ("creative writing", 5),
                     ("write a", 3), ("script", 3), ("कहानी", 4), ("कविता", 5),
                     ("रचनात्मक", 4), ("स्क्रिप्ट", 3)),
        "cybersecurity": (("cybersecurity", 5), ("vulnerability", 5), ("penetration test", 5),
                          ("malware", 5), ("firewall", 4), ("encryption", 3),
                          ("security audit", 5), ("cyber", 4), ("साइबर", 5),
                          ("सुरक्षा", 2), ("कमजोरी", 3)),
    }
    scores: dict[str, int] = {}
    for domain, terms in rules.items():
        score = 0
        for term, weight in terms:
            if term in text:
                score += weight
        if score:
            scores[domain] = score

    if not scores:
        return ("research",)

    # Stable tie-break: domain priority is explicit and deterministic.
    priority = (
        "cybersecurity", "engineering", "ai", "health", "legal", "finance",
        "data", "mathematics", "science", "education", "creative", "research",
    )
    best = max(priority, key=lambda domain: (scores.get(domain, 0), -priority.index(domain)))
    return ({
        "ai": "ai", "engineering": "coding", "research": "research",
        "mathematics": "mathematics", "finance": "finance", "data": "data",
        "education": "education", "legal": "legal", "health": "health",
        "science": "science", "creative": "creative", "cybersecurity": "cybersecurity",
    }[best],)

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
