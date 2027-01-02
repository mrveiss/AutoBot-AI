# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A JSON array where an object is needed is treated like unparsable text (#17274)."""

from services.research.extractor import _parse_claims_payload
from services.research.planner import _parse_subquestions
from services.research.synthesizer import _parse_synthesis_payload

_LIST_REPLY = '[{"content": "x"}]'


def test_extractor_and_synthesizer_treat_a_list_as_no_reply():
    assert _parse_claims_payload(_LIST_REPLY) == []
    assert _parse_synthesis_payload(_LIST_REPLY) == {}


def test_planner_uses_the_fallback_question():
    assert [s.text for s in _parse_subquestions(_LIST_REPLY, "the question")] == ["the question"]
