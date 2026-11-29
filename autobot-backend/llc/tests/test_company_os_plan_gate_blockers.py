# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every Workflow Planner gate blocker carries a stable code and its params, and a translation (#20396)."""

from __future__ import annotations

import json
import re
import string
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from llc.services.company_os import plan_convert, plan_gate
from llc.services.company_os.plan_gate import BLOCKER_TEXT, blocker
from llc.services.company_os.plan_types import Label, SubStepState

_ROOT = Path(__file__).resolve().parents[3]
_LOCALES = _ROOT / "autobot-frontend" / "src" / "i18n" / "locales"
_CODE = re.compile(r'(?<![\w.])blocker\(\s*"([a-z0-9_]+)"|_blocked_g6\(\s*"([a-z0-9_]+)"')


def _fields(text: str) -> set:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def _en_blockers() -> dict:
    en = json.loads((_LOCALES / "en.json").read_text(encoding="utf-8"))
    return en["llc"]["workflowPlanner"]["gate"]["blockers"]


def test_blocker_carries_code_params_gate_and_the_english_fallback():
    m = blocker("g2_step_no_metric", "s1", step_key="s1")
    assert (m.gate, m.code, m.params, m.step) == ("G2", "g2_step_no_metric", {"step_key": "s1"}, "s1")
    assert m.message == "step 's1' has no metric"
    assert blocker("converted_not_committed").gate == "converted"


def test_every_code_used_in_the_gate_code_is_declared():
    used = set()
    for module in (plan_gate, plan_convert):
        for a, b in _CODE.findall(Path(module.__file__).read_text(encoding="utf-8")):
            used.add(a or b)
    assert used and used <= set(BLOCKER_TEXT), used - set(BLOCKER_TEXT)
    assert set(BLOCKER_TEXT) - used == set()  # a declared code nobody raises is unwired


@pytest.mark.parametrize("code", sorted(BLOCKER_TEXT))
def test_every_code_has_an_english_key_with_the_same_params(code):
    keys = _en_blockers()
    assert code in keys, f"{code} has no llc.workflowPlanner.gate.blockers key in en.json"
    assert {f.strip("{}") for f in re.findall(r"\{\w+\}", keys[code])} == _fields(BLOCKER_TEXT[code])


def test_every_locale_has_every_code():
    for path in sorted(_LOCALES.glob("*.json")):
        got = json.loads(path.read_text(encoding="utf-8"))["llc"]["workflowPlanner"]["gate"]["blockers"]
        assert set(BLOCKER_TEXT) <= set(got), (path.name, set(BLOCKER_TEXT) - set(got))


def test_each_gate_function_emits_a_code_and_its_params():
    plan = NS(steps=[NS(key="s1")], step_metrics=[], one_number=None, sub_steps=[], edge_cases=[])
    got = {m.code: m.params for m in plan_gate._g2_measured(plan)}
    assert got == {"g2_step_no_metric": {"step_key": "s1"}, "g2_no_one_number": {}}
    assert [m.code for m in plan_gate._g3_broken_down(plan)] == ["g3_no_one_number"]
    assert [m.code for m in plan_gate._g4_labeled(plan)] == ["g4_no_one_number"]
    assert [m.code for m in plan_gate._g7_approved(NS(approved_at=None, approved_by=None))] == ["g7_not_approved"]
    assert [m.code for m in plan_gate._g_converted(NS(conversion=None))] == ["converted_not_committed"]
    assert [m.code for m in plan_gate._g6_preview(NS(conversion=None, one_number=None))] == ["g6_no_preview"]


def test_sub_step_gates_name_the_sub_step_in_params():
    one = NS(step_key="s1")
    sub = NS(key="a", step_key="s1", state=SubStepState.PROPOSED, classification=Label.AI, replaces=[])
    plan = NS(one_number=one, sub_steps=[sub], edge_cases=[], approval_policies=[], by_hand_acknowledged_at=None)
    assert [(m.code, m.params, m.step) for m in plan_gate._g5_people_safe(plan)] == [
        ("g5_ai_sub_step_no_policy", {"sub_step": "a"}, "s1")
    ]
    gaps = plan_gate._preview_sub_step_gaps(plan, NS(processes=[], documentation_only=[]))
    assert [(m.code, m.params) for m in gaps] == [("g6_not_a_process_node", {"label": "ai", "sub_step": "a"})]
