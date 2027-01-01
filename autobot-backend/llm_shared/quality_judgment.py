# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
The one seam through which an LLM scores quality (#16133).

"Ask an LLM for a 0.0-1.0 score and a critique, compare it with a
threshold" was written twice: the RLM ``ResponseQualityEvaluator`` and the
``BaseLLMJudge`` family each called ``complete_validated`` and then
unwrapped the reply with their own copy of the same line. They answer
different questions and keep their own prompts, schemas, scales and
thresholds; what they share lives here:

* :func:`judge_validated` -- the single call that returns a schema-valid
  reply as a plain dict.
* :class:`QualityVerdict` and :data:`SCORE_SCHEMA` -- the one verdict vocabulary and the one score scale.
* :class:`QualityAssessment` -- the common (score, critique, hint, verdict, threshold
  outcome) view both result types project onto. It is a *view*: the serialized
  ``ReflectionResult`` / ``JudgmentResult`` shapes are unchanged.
* :func:`finite_score` / :func:`clamp_score` / :func:`meets_threshold` -- the score
  arithmetic; a NaN/inf score raises, which every caller already treats as a judge failure.
"""

import math
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict

from llm_shared.validated_llm import Completer, Schema, complete_validated

#: The one scale every judge scores on, and its JSON Schema form.
SCORE_MIN = 0.0
SCORE_MAX = 1.0
SCORE_SCHEMA: Dict[str, Any] = {"type": "number", "minimum": SCORE_MIN, "maximum": SCORE_MAX}


class QualityVerdict(str, Enum):
    """What a judge says about an output; the values are the strings already stored in judgment results."""

    APPROVE = "APPROVE"
    REJECT = "REJECT"
    CONDITIONAL = "CONDITIONAL"
    REVISE = "REVISE"


#: The verdicts that let a gated action go ahead.
APPROVING_VERDICTS = frozenset({QualityVerdict.APPROVE.value, QualityVerdict.CONDITIONAL.value})


async def judge_validated(
    system_prompt: str,
    user_prompt: str,
    schema: Schema,
    *,
    completer: Completer,
    label: str,
) -> Dict[str, Any]:
    """Return a schema-valid judge reply as a dict, or raise ``ValidatedLLMError``."""
    payload = await complete_validated(system_prompt, user_prompt, schema, completer=completer, label=label)
    return payload if isinstance(payload, dict) else payload.model_dump()


def finite_score(score: float) -> float:
    """Return *score* as a float, or raise ``ValueError`` for NaN/inf.

    A non-finite score is a judge failure, not a judgment: NaN would slip past
    every comparison and ``min``/``max`` clamp, and inf would clamp to a score
    the judge never gave.
    """
    value = float(score)
    if not math.isfinite(value):
        raise ValueError(f"judge returned a non-finite score: {value!r}")
    return value


def clamp_score(score: float) -> float:
    """Clamp a judge-supplied score into the scale; a non-finite score raises ``ValueError``."""
    return max(SCORE_MIN, min(SCORE_MAX, finite_score(score)))


def meets_threshold(score: float, threshold: float) -> bool:
    """True when *score* is at or above *threshold* (inclusive, as RLM always was)."""
    return score >= threshold


@dataclass(frozen=True)
class QualityAssessment:
    """Common view of an LLM quality judgment: score, critique, verdict, threshold outcome."""

    score: float | None
    critique: str = ""
    hint: str = ""
    threshold: float | None = None
    #: ``None`` when nothing was judged, or the stored word is not one of the vocabulary.
    verdict: QualityVerdict | None = None

    @property
    def passed(self) -> bool | None:
        """Threshold outcome, ``None`` when no threshold applies, ``False`` when there is no score to meet it."""
        if self.threshold is None:
            return None
        return self.score is not None and meets_threshold(self.score, self.threshold)
