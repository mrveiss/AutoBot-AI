# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every Workflow Planner gate blocker carries a stable code and its params, and a translation (#20396)."""

from __future__ import annotations

import json
import re
import string
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from llc.services.company_os import plan_convert, plan_gate
from llc.services.company_os.plan_gate import BLOCKER_TEXT, blocker, derive_handoffs, evaluate_plan_gate
from llc.services.company_os.plan_types import (
    CompanyWorkflowPlan,
    Direction,
    Edge,
    EdgeCase,
    EntryPoint,
    HolderKind,
    Label,
    Lane,
    Measurement,
    MetricSource,
    OneNumber,
    PlanConversion,
    ProcessDraft,
    ProcessExecutor,
    ReturnKind,
    Step,
    StepMetric,
    SubStep,
    SubStepState,
    Unit,
)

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
    assert m.message == 'Step "s1" has no metric'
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


def test_a_locale_carries_only_real_translations_of_declared_codes():
    """A non-en locale omits a key it has not translated (falls back to en, #22746); a key it has keeps its params."""
    en = _en_blockers()
    for path in sorted(_LOCALES.glob("*.json")):
        if path.name == "en.json":
            continue
        got = json.loads(path.read_text(encoding="utf-8"))["llc"]["workflowPlanner"].get("gate", {}).get("blockers", {})
        assert set(got) <= set(BLOCKER_TEXT), (path.name, set(got) - set(BLOCKER_TEXT))
        for code, text in got.items():
            assert text != en[code], (path.name, code, "English copy: omit the key instead")
            assert _fields(text) == _fields(en[code]), (path.name, code)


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


_NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _measure(unit: Unit) -> Measurement:
    return Measurement(value=1, unit=unit, source=MetricSource.SELF_REPORTED, recorded_at=_NOW)


def _sub(key: str, state: SubStepState, label=None, replaces=()) -> SubStep:
    return SubStep(
        key=key, step_key="s1", label=key, lane_key="a", state=state, classification=label, replaces=list(replaces)
    )


def _plan(**over) -> CompanyWorkflowPlan:
    """A real, valid plan that passes G1-G2 (``s1`` in lane ``a`` hands off to ``s2`` in lane ``b``)."""
    steps = [Step(key="s1", lane_key="a", label="one"), Step(key="s2", lane_key="b", label="two")]
    edges = [Edge(from_step="s1", to_step="s2")]
    fields = dict(
        key="p",
        name="n",
        entry_point=EntryPoint.ORG_CHART,
        starts_at="x",
        ends_at="y",
        lanes=[
            Lane(key="a", name="A", holder_kind=HolderKind.CUSTOMER),
            Lane(key="b", name="B", holder_kind=HolderKind.EXTERNAL),
        ],
        steps=steps,
        edges=edges,
        handoffs=derive_handoffs(steps, edges),
        step_metrics=[
            StepMetric(step_key=s.key, frequency=_measure(Unit.PER_WEEK), duration=_measure(Unit.HOURS)) for s in steps
        ],
        one_number=OneNumber(
            title="t",
            step_key="s1",
            return_kind=ReturnKind.HOURS_BACK,
            direction=Direction.UP,
            unit=Unit.COUNT,
            baseline=_measure(Unit.COUNT),
        ),
    )
    return CompanyWorkflowPlan(**{**fields, **over})


def _coded(plan: CompanyWorkflowPlan) -> dict:
    return {(m.code, tuple(sorted(m.params.items()))): m for m in evaluate_plan_gate(plan).missing}


def test_a_valid_map_passes_g1_and_a_map_with_no_edge_carries_the_detail():
    assert evaluate_plan_gate(_plan()).missing[0].gate != "G1"
    bad = _plan(edges=[], handoffs=[])
    got = {m.code: m for m in evaluate_plan_gate(bad).missing}
    assert got["g1_map_error"].params == {"detail": "a plan needs at least 1 edge"}
    assert got["g1_map_error"].message == "a plan needs at least 1 edge" and got["g1_map_error"].gate == "G1"
    assert "g1_handoffs_mismatch" not in got  # no edge, so no handoff to derive


def test_g1_handoffs_mismatch_is_coded_without_params():
    got = _coded(_plan(handoffs=[]))
    assert ("g1_handoffs_mismatch", ()) in got
    assert got[("g1_handoffs_mismatch", ())].message.startswith("Handoffs mismatch")


def test_g3_replaces_a_sub_step_that_is_not_current():
    plan = _plan(sub_steps=[_sub("c1", SubStepState.CURRENT), _sub("p1", SubStepState.PROPOSED, replaces=["ghost"])])
    got = _coded(plan)
    key = ("g3_replaces_not_current", (("replaced", "ghost"), ("sub_step", "p1")))
    assert key in got and got[key].step == "s1" and got[key].gate == "G3"
    assert got[key].message == 'Sub-step "p1" replaces "ghost", which is not current'


def test_g6_by_hand_and_treatment_blockers_from_a_real_plan():
    subs = [
        _sub("c1", SubStepState.CURRENT),
        _sub("unplaced", SubStepState.PROPOSED, Label.BY_HAND, ["c1"]),
        _sub("agent", SubStepState.PROPOSED, Label.BY_HAND),
    ]
    case = EdgeCase(key="e1", step_key="s1", description="d", classification=Label.BY_HAND, handling="h")
    proc = ProcessDraft(
        process_key="pr", name="n", owner_lane_key="a", sub_step_key="agent", executor=ProcessExecutor.ROLE
    )
    got = _coded(_plan(sub_steps=subs, edge_cases=[case], conversion=PlanConversion(processes=[proc])))
    assert [(m.gate, m.step) for m in got.values() if m.code.startswith("g6_")] == [("G6", "s1")] * 4
    assert ("g6_by_hand_unplaced", (("sub_step", "unplaced"),)) in got
    assert ("g6_by_hand_agent_executed", (("sub_step", "agent"),)) in got
    assert ("g6_handoff_no_treatment", (("handoff", "s1->s2"),)) in got
    assert ("g6_edge_case_no_treatment", (("edge_case", "e1"),)) in got
    assert got[("g6_handoff_no_treatment", (("handoff", "s1->s2"),))].message == 'Handoff "s1->s2" has no treatment'


def _sample_params(code: str) -> dict:
    return {name: f"<{name}>" for name in _fields(BLOCKER_TEXT[code])}


@pytest.mark.parametrize("code", sorted(BLOCKER_TEXT))
def test_the_english_fallback_is_the_en_json_text(code):
    params = _sample_params(code)
    template = _en_blockers()[code]
    rendered = re.sub(r"\{(\w+)\}", lambda m: params[m.group(1)], template)
    assert blocker(code, **params).message == rendered
