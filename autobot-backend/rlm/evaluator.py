# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Response Quality Evaluator — core RLM primitive.

The evaluator asks the LLM to judge its own response against the
original user query, producing a quality score and critique.  When
the score falls below the configured threshold the graph loops back
to generate_response with the critique as a refinement hint.

Issue #1373: Initial RLM prototype.
"""

from autobot_shared.logging_manager import get_logger
from llm_shared.quality_judgment import clamp_score, judge_validated, meets_threshold
from llm_shared.validated_llm import Completer
from rlm.types import ReflectionResult, ReflectionVerdict, RLMConfig

logger = get_logger(__name__)

# -----------------------------------------------------------------------
# Evaluation prompt
# -----------------------------------------------------------------------

_EVAL_PROMPT = """\
You are an impartial response-quality evaluator.

## Task
Given the USER QUERY and the ASSISTANT RESPONSE below, evaluate \
whether the response adequately answers the query.

## Scoring (0.0 – 1.0)
- 1.0 = comprehensive, accurate, well-structured
- 0.7 = acceptable but could be improved
- 0.4 = partially answers, significant gaps
- 0.0 = irrelevant or harmful

## USER QUERY
{query}

## ASSISTANT RESPONSE
{response}

## Instructions
Return a JSON object with `score` (0.0-1.0), `critique` (one paragraph on the
deficiencies, empty when the score is high) and `hint` (one sentence on what
the next attempt should focus on, empty when the score is high).
"""


#: JSON Schema the evaluator reply must satisfy (#17307).
#: ``_extract_float`` used to return ``0.5`` when the SCORE line was missing,
#: and that number was compared against ``quality_threshold`` -- the same "a
#: parse miss decides by arithmetic" defect #17306 found in the pre-action
#: verifier. An unreadable reply now retries against this schema and then
#: fails into the INDETERMINATE path, which already exists to mean "the
#: evaluator broke" rather than "the response scored 0.5".
_EVAL_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "score": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "critique": {"type": "string"},
        "hint": {"type": "string"},
    },
    "required": ["score"],
}


#: Asked of the model when the evaluator could not read its answer (#21845).
EVALUATOR_FAILED_HINT = "Your answer could not be verified. Re-check it and answer directly in plain text."


def _unparsed_tool_call_result(response: str, iteration: int) -> ReflectionResult | None:
    """REFINE verdict when *response* is raw TOOL_CALL markup that never ran, else None. (#21845)

    Such a reply is a non-answer; it must never reach the user because the
    evaluator timed out or scored the markup as prose.
    """
    from chat_workflow.tool_call_args import tool_call_parse_error

    if tool_call_parse_error(response) is None:
        return None
    return ReflectionResult(
        verdict=ReflectionVerdict.REFINE,
        quality_score=0.0,
        critique="Response contains an unexecuted TOOL_CALL instead of an answer",
        refinement_hint="Answer in plain text, or re-issue the tool call with params as strict JSON.",
        iteration=iteration,
    )


async def generate_with_rlm_config(config: RLMConfig, prompt: str) -> str:
    """One Ollama generate call with the RLM settings; returns the raw text."""
    from autobot_shared.ssot_config import get_config
    from llm_shared.ollama_helpers import call_ollama_generate

    return await call_ollama_generate(
        prompt=prompt,
        model=config.model,
        base_url=get_config().ollama_url,
        temperature=config.temperature,
        max_tokens=config.max_eval_tokens,
        timeout_ms=config.timeout_ms,
    )


class ResponseQualityEvaluator:
    """Evaluates LLM responses and decides whether to recurse.

    Uses a lightweight LLM call to score the response.  The evaluator
    is intentionally simple — it parses a fixed three-line format so
    that even small models can produce valid output.
    """

    def __init__(self, config: RLMConfig | None = None):
        self.config = config or RLMConfig()

    async def evaluate(
        self,
        query: str,
        response: str,
        iteration: int = 1,
    ) -> ReflectionResult:
        """Score *response* against *query* and return a verdict.

        Args:
            query: The original user message.
            response: The LLM-generated answer to evaluate.
            iteration: Current reflection pass (1-based).

        Returns:
            ReflectionResult with verdict, score, and optional critique.
        """
        if not response or not response.strip():
            return ReflectionResult(
                verdict=ReflectionVerdict.REFINE,
                quality_score=0.0,
                critique="Empty response",
                refinement_hint="Generate a substantive answer.",
                iteration=iteration,
            )

        if (unanswered := _unparsed_tool_call_result(response, iteration)) is not None:
            return unanswered

        prompt = _EVAL_PROMPT.format(query=query, response=response)

        try:
            data = await judge_validated(
                "",
                prompt,
                _EVAL_SCHEMA,
                completer=self._completer(),
                label="rlm.evaluator",
            )
            return self._result_from_payload(data, iteration)
        except Exception as exc:
            # #6697: previous log claimed "accepting response" while returning
            # verdict=FAIL with empty exception text when exc.__str__ was
            # empty (e.g. ConnectionError()). Now log type+repr+traceback and
            # use INDETERMINATE so callers can tell evaluator-broke from a
            # genuine FAIL. The graph does not accept it (#21845): `evaluator_failed`
            # asks the evaluator once more, then keeps a plain-text reply unverified (reflection_gate).
            logger.warning(
                "RLM evaluator failed (%s: %r) — verdict INDETERMINATE, no reading, response is not accepted",
                type(exc).__name__,
                exc,
                exc_info=True,
            )
            return ReflectionResult(
                verdict=ReflectionVerdict.INDETERMINATE,
                # #21845: a failed evaluation (timeout, transport, unreadable reply) is NO reading: it carries
                # no score at all (a made-up 0.7 cleared the threshold; a made-up 0.0 reads as a real failing grade).
                quality_score=None,
                critique=f"Evaluation error ({type(exc).__name__}): {exc!r}",
                refinement_hint=EVALUATOR_FAILED_HINT,
                iteration=iteration,
                evaluator_failed=True,
            )

    # ------------------------------------------------------------------
    # LLM transport
    # ------------------------------------------------------------------

    async def _call_llm(self, prompt: str) -> str:
        """Send *prompt* to Ollama and return the raw text response."""
        return await generate_with_rlm_config(self.config, prompt)

    # ------------------------------------------------------------------
    # Response parsing
    # ------------------------------------------------------------------

    def _completer(self) -> Completer:
        """Return the completer the validated loop calls (#17307).

        The transport is unchanged -- a direct local Ollama call, not
        ``llm_service``, because this evaluator is deliberately local and
        cheap. The loop only adds the retry and the schema check around it.
        """

        async def _complete(system_prompt: str, user_prompt: str) -> str:
            combined = f"{system_prompt}\n\n{user_prompt}" if system_prompt else user_prompt
            return await self._call_llm(combined)

        return _complete

    def _result_from_payload(self, payload: dict, iteration: int) -> ReflectionResult:
        """Turn a schema-valid evaluator reply into a ReflectionResult.

        ``score`` is required by the schema, so the threshold compare below
        always acts on a number the evaluator actually produced.
        """
        score = clamp_score(payload["score"])
        critique = str(payload.get("critique") or "").strip()
        hint = str(payload.get("hint") or "").strip()
        if critique.lower() == "none":
            critique = ""
        if hint.lower() == "none":
            hint = ""

        verdict = (
            ReflectionVerdict.ACCEPT
            if meets_threshold(score, self.config.quality_threshold)
            else ReflectionVerdict.REFINE
        )
        return ReflectionResult(
            verdict=verdict,
            quality_score=score,
            critique=critique,
            refinement_hint=hint,
            iteration=iteration,
        )
