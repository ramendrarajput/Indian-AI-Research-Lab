"""
===============================================================================
Project BRAHMA
Gemini Learning

File:
    gemini_learning.py

Purpose:
    Google Gemini implementation of the Universal AgentLearning.

Description:
    GeminiLearning transforms reflection into reusable knowledge.

            ReflectionResult
                    ↓
            Prompt Adapter
                    ↓
            Google Gemini
                    ↓
            Response Adapter
                    ↓
            LearningResult

Author:
    Project BRAHMA
===============================================================================
"""

from __future__ import annotations

from math import isfinite
import hashlib
import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from google import genai

from ...CORE.agent_learning import (
    AgentLearning,
    LearningResult,
    LearningStatus,
)
from ....CORE.IMPLEMENTATION.security_manager import AuthorizationRequest, Principal


from ...CORE.agent_reflection import ReflectionResult

from .gemini_configuration import GeminiConfiguration
from .gemini_prompt_adapter import GeminiPromptAdapter
from .gemini_response_adapter import GeminiResponseAdapter


# =============================================================================
# Gemini Learning
# =============================================================================

class GeminiLearning(AgentLearning):
    """
    Google Gemini implementation of AgentLearning.
    """

    # -------------------------------------------------------------------------

    def __init__(
        self,
        client: genai.Client,
        configuration: GeminiConfiguration,
    ) -> None:

        self.client = client

        self.configuration = configuration

        self.prompt_adapter = GeminiPromptAdapter()

        self.response_adapter = GeminiResponseAdapter()

    # =========================================================================

    @property
    def learning_engine(self) -> str:

        return "Gemini Learning"

    # -------------------------------------------------------------------------

    @property
    def learning_strategy(self) -> str:

        return "llm"

    # =========================================================================

    def learn(
        self,
        *,
        reflection: ReflectionResult,
        memory=None,
        context=None,
    ) -> LearningResult:
        """
        Transform reflection into reusable knowledge.
        """

        prompt = self.prompt_adapter.build_learning_prompt(

            reflection=reflection,
        )

        response = self.client.models.generate_content(

            model=self.configuration.default_model.value,

            contents=prompt.user,

            config={

                "system_instruction": prompt.system,

                "temperature":
                    self.configuration.generation.temperature,

                "top_p":
                    self.configuration.generation.top_p,

                "top_k":
                    self.configuration.generation.top_k,

                "max_output_tokens":
                    self.configuration.generation.max_output_tokens,
            },
        )

        gemini_response = self.response_adapter.extract_text(
            response
        )

        return self.response_adapter.to_learning(
            gemini_response
        )

    # =========================================================================

    def validate(
        self,
        learning: LearningResult,
    ) -> bool:
        """Validate a learning proposal before it can be reviewed."""

        if not isinstance(learning, LearningResult):
            return False

        confidence = learning.confidence
        if (
            isinstance(confidence, bool)
            or not isinstance(confidence, (int, float))
            or not isfinite(confidence)
            or not 0.0 <= confidence <= 1.0
        ):
            return False

        if learning.status is not LearningStatus.CREATED:
            return False

        proposal_fields = (
            learning.knowledge,
            learning.improvements,
            learning.updated_capabilities,
            learning.updated_constraints,
        )
        if any(not isinstance(items, list) for items in proposal_fields):
            return False

        # Reject malformed entries instead of coercing model output.
        if any(
            not isinstance(item, str) or not item.strip()
            for items in proposal_fields
            for item in items
        ):
            return False

        return any(proposal_fields)

    def knowledge_promotion_resource(self, learning: LearningResult) -> str:
        """Return a stable resource identifier bound to this exact proposal.

        Only the knowledge-only subset is eligible for this approval path.
        Capability, constraint, executable, and behavioural changes are
        deliberately excluded and require a separate stronger policy.
        """
        if not self.validate(learning):
            raise ValueError("learning proposal failed validation")
        if (
            learning.improvements
            or learning.updated_capabilities
            or learning.updated_constraints
            or not learning.knowledge
        ):
            raise ValueError("only knowledge-only proposals can use this approval path")
        payload = {
            "uid": learning.uid,
            "status": learning.status.value,
            "knowledge": learning.knowledge,
            "confidence": learning.confidence,
        }
        canonical = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
        digest = hashlib.sha256(canonical).hexdigest()
        return f"learning-proposal:sha256:{digest}"

    def authorize_knowledge_promotion(
        self,
        learning: LearningResult,
        *,
        security_manager,
        principal: Principal,
        approval_reference: str,
    ) -> bool:
        """Check a human approval bound to the exact knowledge proposal.

        This method authorizes review/promotion eligibility only; it does not
        mutate memory, Agent capabilities, constraints, or Runtime behaviour.
        """
        try:
            resource = self.knowledge_promotion_resource(learning)
            if not isinstance(principal, Principal):
                return False
            if not isinstance(approval_reference, str) or not approval_reference.strip():
                return False
            decision = security_manager.authorize(AuthorizationRequest(
                principal=principal,
                action="agent.learning.promote.knowledge",
                resource=resource,
                approval_reference=approval_reference,
            ))
            return decision.allowed is True
        except Exception:
            return False

    # =========================================================================
    # Apply Learning
    # =========================================================================

    def apply(
        self,
        learning: LearningResult,
        *,
        memory=None,
    ) -> bool:
        """Refuse implicit self-modification until approval is implemented.

        Model-generated learning is a proposal. It must not mutate Agent or
        Runtime behaviour merely because an LLM returned a response.
        """

        return False
