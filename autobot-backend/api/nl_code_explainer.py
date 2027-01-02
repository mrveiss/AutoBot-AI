# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Explain a code snippet with the program's language model (#24381).

The model is reached through the shared ``LLMService`` (which picks the model for a task request and records
usage). When none answers there is no explanation: :class:`ExplanationUnavailable` is raised, and the caller
says so. What the code's text alone shows is offered separately as ``structural_concepts``.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Any, Dict, List

from autobot_shared.env_utils import env_float_clamped, env_int_clamped
from autobot_shared.llm_response_failure import response_failed
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_constants import CategoryDefaults, QueryDefaults
from llm_shared.provider_error_category import (
    ProviderErrorCategory,
    ProviderFailure,
    failure_from_exception,
    failure_from_response,
)
from llm_shared.types import LLMType
from services.llm_service import get_llm_service

logger = get_logger(__name__)

_FUNC_DEF_RE = re.compile(r"def\s+(\w+)")
_CLASS_DEF_RE = re.compile(r"class\s+(\w+)")
_ASYNC_FUNC_RE = re.compile(r"async\s+def\s+(\w+)")

NO_MODEL_NOTICE = "No language model is available, so no explanation was made."
NO_ANSWER_NOTICE = "The language model gave no explanation for this code."
NOT_EXPLAINED_NOTICE = "No explanation was made for this result: a search explains only its first few results."
TIMED_OUT_NOTICE = "The language model did not answer in time, so no explanation was made for this result."

#: How many results of one search are sent to the model, and how long all of them together may take.
EXPLAIN_LIMIT: int = env_int_clamped("AUTOBOT_NL_SEARCH_EXPLAIN_LIMIT", 3, 0, QueryDefaults.MAX_SEARCH_LIMIT)
EXPLAIN_BUDGET_SECONDS: float = env_float_clamped(
    "AUTOBOT_NL_SEARCH_EXPLAIN_BUDGET_SECONDS", default=20.0, positive_finite=True
)


def _about_this_snippet(failure: ProviderFailure) -> bool:
    """True when the model was reached and refused this request (content policy, context length, a 400).

    Every other failure means the model cannot be reached, so asking about the next result is pointless:
    no connection, an open circuit breaker, a bad key, a spent quota, an exhausted fallback chain, a
    missing model, or anything the shared classification does not know.
    """
    missing = failure.status == 404 or "not found" in failure.message.lower()
    return failure.category is ProviderErrorCategory.PERMANENT and not missing


@dataclass
class CodeExplanation:
    """LLM-generated explanation for code."""

    code_snippet: str
    file_path: str
    line_number: int
    summary: str  # One-line summary
    detailed_explanation: str  # Full explanation
    purpose: str  # What the code does
    key_concepts: List[str]  # Important concepts used
    related_code: List[str]  # Related files/functions


def _parse_llm_explanation_response(response: str) -> dict:
    """Parse LLM explanation response into structured dict. (Issue #315 - extracted)"""
    result = {"summary": "", "explanation": "", "purpose": "", "concepts": []}
    # Line prefix to result key mapping
    prefix_map = {
        "SUMMARY:": "summary",
        "EXPLANATION:": "explanation",
        "PURPOSE:": "purpose",
    }
    for line in response.split("\n"):
        for prefix, key in prefix_map.items():
            if line.startswith(prefix):
                result[key] = line.replace(prefix, "").strip()
                break
        if line.startswith("CONCEPTS:"):
            result["concepts"] = [c.strip() for c in line.replace("CONCEPTS:", "").split(",")]
    return result


class ExplanationUnavailable(Exception):
    """There is no explanation to give (#24381); ``model_down`` says the model could not be reached at all."""

    def __init__(self, model_down: bool):
        self.model_down = model_down
        self.notice = NO_MODEL_NOTICE if model_down else NO_ANSWER_NOTICE
        super().__init__(self.notice)


class CodeExplainer:
    """Generates explanations for code snippets."""

    def __init__(self):
        """``llm_available`` is the outcome of the last model call; None before the first."""
        self.llm_available: bool | None = None

    async def explain_code(
        self,
        code_snippet: str,
        file_path: str,
        line_number: int,
        context: str = "",
    ) -> CodeExplanation:
        """Explain a snippet with the language model; raise ExplanationUnavailable when none answers."""
        return await self._llm_explain(code_snippet, file_path, line_number, context)

    def structural_concepts(self, code: str, file_path: str, line_number: int) -> List[str]:
        """What the text of the code shows without a model: function, class, async and so on."""
        return self._heuristic_explain(code, file_path, line_number).key_concepts

    async def _ask_model(self, prompt: str) -> str:
        """The model's answer through the shared LLM service, or ExplanationUnavailable."""
        try:
            response = await get_llm_service().chat(
                [{"role": CategoryDefaults.ROLE_USER, "content": prompt}], llm_type=LLMType.TASK, max_tokens=500
            )
        except Exception as exc:
            logger.warning("Code explanation: LLM call failed", exc_info=True)
            raise self._refused(not _about_this_snippet(failure_from_exception(exc))) from exc
        if response_failed(response, what="code explanation"):
            raise self._refused(not _about_this_snippet(failure_from_response(response)))
        if not response.content.strip():
            raise self._refused(False)
        self.llm_available = True
        return response.content

    def _refused(self, model_down: bool) -> ExplanationUnavailable:
        """Record what the health probe reports, and build the refusal."""
        self.llm_available = not model_down
        return ExplanationUnavailable(model_down)

    async def _llm_explain(
        self,
        code: str,
        file_path: str,
        line_number: int,
        context: str,
    ) -> CodeExplanation:
        """Use LLM to explain code."""
        prompt = f"""Analyze this code snippet and provide a concise explanation.

File: {file_path}
Line: {line_number}

Code:
```
{code[:1000]}
```

{f'Context: {context}' if context else ''}

Provide:
1. A one-line summary (max 100 chars)
2. A detailed explanation (2-3 sentences)
3. The main purpose
4. Key concepts used (list 3-5)

Format your response as:
SUMMARY: <one-line summary>
EXPLANATION: <detailed explanation>
PURPOSE: <main purpose>
CONCEPTS: <comma-separated list>
"""

        response = await self._ask_model(prompt)

        # Parse response using extracted helper (Issue #315 - reduced depth)
        parsed = _parse_llm_explanation_response(response)
        if not (parsed["summary"] and parsed["explanation"]):
            logger.warning("Code explanation: the model's answer is not in the requested form")
            raise ExplanationUnavailable(False)

        return CodeExplanation(
            code_snippet=code[:500],
            file_path=file_path,
            line_number=line_number,
            summary=parsed["summary"],
            detailed_explanation=parsed["explanation"],
            purpose=parsed.get("purpose") or "Unknown purpose",
            key_concepts=parsed.get("concepts") or ["code"],
            related_code=[],
        )

    def _heuristic_explain(self, code: str, file_path: str, line_number: int) -> CodeExplanation:
        """Generate heuristic explanation without LLM."""
        summary = "Code snippet"
        purpose = "Implementation code"
        concepts = []

        # Analyze code structure
        if "def " in code:
            match = _FUNC_DEF_RE.search(code)
            if match:
                func_name = match.group(1)
                summary = f"Function definition: {func_name}"
                purpose = f"Defines the {func_name} function"
                concepts.append("function")

        elif "class " in code:
            match = _CLASS_DEF_RE.search(code)
            if match:
                class_name = match.group(1)
                summary = f"Class definition: {class_name}"
                purpose = f"Defines the {class_name} class"
                concepts.append("class")

        elif "async def " in code:
            match = _ASYNC_FUNC_RE.search(code)
            if match:
                func_name = match.group(1)
                summary = f"Async function: {func_name}"
                purpose = f"Defines asynchronous function {func_name}"
                concepts.extend(["async", "coroutine"])

        # Detect patterns
        if "try:" in code or "except" in code:
            concepts.append("error handling")
        if "await " in code:
            concepts.append("async/await")
        if "@" in code and "def" in code:
            concepts.append("decorator")
        if "import " in code or "from " in code:
            concepts.append("imports")
        if "return " in code:
            concepts.append("return statement")

        return CodeExplanation(
            code_snippet=code[:500],
            file_path=file_path,
            line_number=line_number,
            summary=summary,
            detailed_explanation=f"This code is located in {file_path} at line {line_number}.",
            purpose=purpose,
            key_concepts=concepts or ["code"],
            related_code=[],
        )


async def _explain_one(result: Dict[str, Any], explainer: CodeExplainer) -> bool:
    """Put the model's explanation, or why there is none, on one result; False when the model is down."""
    try:
        explanation = await explainer.explain_code(result["content"], result["file_path"], result["line_number"])
        result["summary"] = explanation.summary
        result["explanation"] = explanation.detailed_explanation
        result["key_concepts"] = explanation.key_concepts
    except ExplanationUnavailable as refusal:
        result["explanation"] = refusal.notice
        return not refusal.model_down
    except Exception:
        logger.warning("Explanation generation failed", exc_info=True)
        result["explanation"] = NO_ANSWER_NOTICE
    return True


async def explain_results(results: List[Dict[str, Any]], explainer: CodeExplainer) -> None:
    """Explain the first :data:`EXPLAIN_LIMIT` results within one time budget; each other one says why not."""
    for result in results:
        result["explanation"] = NOT_EXPLAINED_NOTICE
        result["key_concepts"] = explainer.structural_concepts(
            result["content"], result["file_path"], result["line_number"]
        )
    asked = results[:EXPLAIN_LIMIT]
    try:
        async with asyncio.timeout(EXPLAIN_BUDGET_SECONDS):
            for index, result in enumerate(asked):
                if not await _explain_one(result, explainer):
                    for unreached in asked[index:]:
                        unreached["explanation"] = NO_MODEL_NOTICE
                    return
    except TimeoutError:
        logger.warning("Code explanations stopped at the %.0fs budget", EXPLAIN_BUDGET_SECONDS)
        for result in asked:
            if result["explanation"] == NOT_EXPLAINED_NOTICE:
                result["explanation"] = TIMED_OUT_NOTICE
