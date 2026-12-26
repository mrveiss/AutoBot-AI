# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No first-wave ci.yml job asks for an ``autobot-heavy`` runner (#23723).

A first-wave job is one every later job needs: each job that is neither it nor one of its own ancestors has it in
its transitive ``needs``, and there is at least one such job (a job nothing waits for holds nothing back). It holds
the whole run, and the heavy runners are the scarce tier a running stack fills with its shards, so a first-wave job
on that label makes a second stack wait for all of them while the light-only runners idle. Every self-hosted runner
carries ``autobot-light``, so ``changes`` ("Detect changed paths") asks for that label.

What a job asks for is its ``runs-on`` (a reusable-workflow call: its ``runner`` input) as text, whatever its form,
plus, for each ``needs.<job>.outputs.<name>`` it reads, the script lines of the producing step that set that name:
an assignment that starts a shell statement (the route step's ``runner='["self-hosted","autobot-heavy"]'``, #22975),
or an ``echo``/``printf`` at the start of a statement whose first argument starts with ``name=``. Text inside quotes
is neither, so the route step's summary line, which prints ``runner=${runner} gate_runner=${gate_runner}``, adds
nothing to either output.

Out of reach:

- A label one shell variable further away: a matrix entry (``matrix.runner``, #23081;
  ci_sidepiece_every_job_22975_test allows that form for python-shard and provision-packages alone), or a helper
  variable that an assignment copies (``label='[...]'; runner="${label}"``).
- A job that nearly every later job needs. On 2026-12-24 that is ``short-check``: ``run-precommit`` and
  ``verify-precommit-config`` do not need it, so it is not first wave. With ``run-precommit`` it is the second wave,
  the jobs that start once ``changes`` ends, and both route on ``runner``, the heavy label. So while another stack
  holds every heavy runner, a second stack's ``changes`` starts on a light runner but its short-check waits for a
  heavy one. #23723 tracks that wait; this guard does not fail on it.
- The wave is read from the whole graph, so a new job that does not need ``changes`` (a hosted pre-flight on
  ``needs: [live]``, or a job with no ``needs``) takes ``changes`` out of it. The real-workflow test then fails and
  names that job, so a changed graph is not reported as a heavy runner.
"""

from __future__ import annotations

import re

import pytest
from repo_tests._ci_shards import ci_document, job_needs, one_line

_HEAVY = "autobot-heavy"
_HEAVY_LABELS = ["self-hosted", _HEAVY]
#: A read of another job's output inside a runner expression, and the step output a job's ``outputs:`` value names.
_NEEDS_OUTPUT = re.compile(r"needs\.([\w-]+)\.outputs\.([\w-]+)")
_STEP_OUTPUT = re.compile(r"steps\.([\w-]+)\.outputs\.([\w-]+)")
#: Where a shell statement starts (the line start, after ``;``, ``&``, ``|``, ``(`` or ``{``, or after ``then``,
#: ``do`` or ``else``), plus an optional declaring builtin before the name.
_STATEMENT = r"(?:^|[;&|({]|\b(?:then|do|else)\b)\s*(?:(?:export|local|readonly|declare|typeset)\s+(?:-\w+\s+)*)?"
#: The command of an emit, with its options; its first argument follows.
_EMIT = r"(?:echo|printf)\s+(?:-\w+\s+)*"
#: A quoted span: a double-quoted one may hold escapes, a single-quoted one cannot.
_QUOTED = re.compile(r"\"(?:[^\"\\]|\\.)*\"|'[^']*'")


def _ancestors(jobs: dict) -> dict[str, set[str]]:
    """Every job's transitive ``needs``: the jobs that finish before it starts."""
    closure: dict[str, set[str]] = {}

    def visit(name: str) -> set[str]:
        if name not in closure:
            closure[name] = set()  # GitHub refuses a cycle; this only keeps one from recursing for ever
            for parent in job_needs(jobs.get(name) or {}):
                closure[name] |= {parent} | visit(parent)
        return closure[name]

    for name in jobs:
        visit(name)
    return closure


def _later(jobs: dict, closure: dict[str, set[str]], name: str) -> list[str]:
    """The jobs after ``name``: every job that is neither it nor one of its ancestors."""
    return [other for other in jobs if other != name and other not in closure[name]]


def first_wave(jobs: dict) -> set[str]:
    """The jobs every later job needs, as the module docstring defines them."""
    closure = _ancestors(jobs)
    wave: set[str] = set()
    for name in jobs:
        later = _later(jobs, closure, name)
        if later and all(name in closure[other] for other in later):
            wave.add(name)
    return wave


def not_waiting_for(jobs: dict, name: str) -> list[str]:
    """The later jobs that do not need ``name``, sorted: each one keeps ``name`` out of the first wave."""
    closure = _ancestors(jobs)
    return sorted(other for other in _later(jobs, closure, name) if name not in closure[other])


def _masked(line: str) -> str:
    """``line`` with the inside of every quoted span blanked, at the same length, so positions still match it."""
    return _QUOTED.sub(lambda span: span.group(0)[0] + " " * (len(span.group(0)) - 2) + span.group(0)[-1], line)


def sets_output(line: str, key: str) -> bool:
    """True when the script line assigns ``key`` or emits ``key=``, as the module docstring defines both."""
    masked = _masked(line)
    if re.search(_STATEMENT + re.escape(key) + "=", masked):
        return True
    first_argument = re.compile(rf"[\"']?{re.escape(key)}=")
    return any(first_argument.match(line, emit.end()) for emit in re.finditer(_STATEMENT + _EMIT, masked))


def _producing_lines(job: dict, step_id: str, key: str) -> list[str]:
    """The lines of step ``step_id``'s script that set ``key``: what that step output can carry."""
    for step in job.get("steps") or []:
        if step.get("id") == step_id:
            return [line for line in str(step.get("run", "")).splitlines() if sets_output(line, key)]
    return []


def _resolved(text: str, jobs: dict) -> str:
    """``text`` plus, for every ``needs.<job>.outputs.<name>`` it reads, the script lines that produce that output."""
    parts = [text]
    for job_name, output in _NEEDS_OUTPUT.findall(text):
        producer = jobs.get(job_name) or {}
        value = str((producer.get("outputs") or {}).get(output, ""))
        for step_id, key in _STEP_OUTPUT.findall(value):
            parts.extend(_producing_lines(producer, step_id, key))
    return one_line(" ".join(parts))


def _runner_text(job: dict) -> str | None:
    """What a job's runner is chosen from: ``runs-on``, else a reusable-workflow call's ``runner`` input. None when
    the job names neither (a call whose workflow keeps its own runner)."""
    if "runs-on" in job:
        return one_line(job["runs-on"])
    runner = (job.get("with") or {}).get("runner")
    return None if runner is None else one_line(runner)


def asks_for_heavy(job: dict, jobs: dict) -> bool:
    """True when the job's runner names ``autobot-heavy``, itself or through an output it reads."""
    text = _runner_text(job)
    return text is not None and _HEAVY in _resolved(text, jobs)


def heavy_first_wave(jobs: dict) -> list[str]:
    """The detector (#23723): the first-wave jobs that ask for ``autobot-heavy``, sorted."""
    return sorted(name for name in first_wave(jobs) if asks_for_heavy(jobs[name] or {}, jobs))


def _jobs() -> dict:
    return ci_document()["jobs"]


def test_no_first_wave_job_of_ci_asks_for_a_heavy_runner() -> None:
    """(c) The real workflow: ``changes`` is first wave, its own runner is checked directly, and none is heavy."""
    jobs = _jobs()
    wave = first_wave(jobs)
    outside = not_waiting_for(jobs, "changes")
    assert "changes" in wave, f"`changes` left the first wave, so no runner was checked; not needing it: {outside}"
    runner = _runner_text(jobs["changes"]) or ""
    assert runner.endswith("fromJSON('[\"self-hosted\",\"autobot-light\"]') || 'ubuntu-latest' }}"), runner
    assert not asks_for_heavy(jobs["changes"], jobs), "`changes` asks for autobot-heavy: a second stack waits"
    found = heavy_first_wave(jobs)
    assert found == [], f"first-wave jobs asking for autobot-heavy: {found}"


def test_output_resolution_reaches_the_real_route_step() -> None:
    """A known positive before the clean verdict: a job on ``changes.outputs.runner`` asks for the heavy pool and one
    on ``gate_runner`` does not (#22975, #23074), so the detector sees through the real route step."""
    jobs = _jobs()
    assert asks_for_heavy({"runs-on": "${{ fromJSON(needs.changes.outputs.runner) }}"}, jobs)
    assert not asks_for_heavy({"runs-on": "${{ fromJSON(needs.changes.outputs.gate_runner) }}"}, jobs)


def _run(first_runs_on: object) -> dict:
    """A synthetic run: every later job needs ``first``; only ``suite`` needs the heavy ``shard``; ``call`` is a
    reusable-workflow call that passes no runner."""
    return {
        "first": {"runs-on": first_runs_on},
        "shard": {"needs": "first", "runs-on": _HEAVY_LABELS},
        "suite": {"needs": ["first", "shard"], "runs-on": "ubuntu-latest"},
        "call": {"needs": ["first"], "uses": "./.github/workflows/_body.yml"},
    }


def test_first_wave_is_read_from_the_needs_graph() -> None:
    """``needs`` as a string or a list; the ``uses:`` call stays in the graph, and ``shard`` misses it, so is out."""
    assert first_wave(_run("ubuntu-latest")) == {"first"}


def test_a_job_nothing_waits_for_is_not_first_wave() -> None:
    """A sink needs every other job and gates none, so its runner holds no later job back."""
    run = {"first": {"runs-on": "ubuntu-latest"}, "sink": {"needs": "first", "runs-on": _HEAVY_LABELS}}
    assert first_wave(run) == {"first"}
    assert heavy_first_wave(run) == []


def test_a_job_that_does_not_need_first_takes_it_out_of_the_wave_and_is_named() -> None:
    """A pre-flight beside ``first`` empties the wave; ``not_waiting_for`` names it, which is what the real-workflow
    test reports instead of a runner."""
    run = {**_run("ubuntu-latest"), "pre": {"runs-on": "ubuntu-latest"}}
    assert first_wave(run) == set()
    assert not_waiting_for(run, "first") == ["pre"]
    assert not_waiting_for(_run("ubuntu-latest"), "first") == []


@pytest.mark.parametrize(
    ("first_runs_on", "expected"),
    [
        (_HEAVY_LABELS, ["first"]),  # a label list
        (_HEAVY, ["first"]),  # a bare label
        ("${{ x == 'on' && fromJSON('[\"self-hosted\",\"autobot-heavy\"]') || 'ubuntu-latest' }}", ["first"]),
        ({"group": "pool", "labels": [_HEAVY]}, ["first"]),  # a runner-group mapping
        (["self-hosted", "autobot-light"], []),
        ("ubuntu-latest", []),
    ],
)
def test_heavy_first_wave_detector_contrast(first_runs_on: object, expected: list[str]) -> None:
    """(a) A first-wave job asking for autobot-heavy is reported in every form; (b) the heavy ``shard``, which only
    ``suite`` needs, never is, though the detector sees its label."""
    run = _run(first_runs_on)
    assert asks_for_heavy(run["shard"], run)
    assert heavy_first_wave(run) == expected


#: A step-summary line in the route step's shape: prose that quotes both names with ``=``.
_SUMMARY = 'echo "hosted=1; runner=${runner} gate_runner=${gate_runner}" >> "$GITHUB_STEP_SUMMARY"'


@pytest.mark.parametrize(
    ("line", "key", "expected"),
    [
        ('runner=\'["self-hosted","autobot-heavy"]\'', "runner", True),  # an assignment at the line start
        ('if [ "${X}" = "true" ]; then runner=y; fi', "runner", True),  # after `then`
        ('[ "${X}" = "true" ] && runner=y', "runner", True),  # after `&&`
        ("local runner=y", "runner", True),  # a declaring builtin
        ('echo "runner=${runner}" >> "$GITHUB_OUTPUT"', "runner", True),  # an emit
        ('echo \'runner=["self-hosted","autobot-heavy"]\' >> "$GITHUB_OUTPUT"', "runner", True),  # a literal one
        ('{ echo "a=1"; echo "runner=y"; } >> "$GITHUB_OUTPUT"', "runner", True),  # the second emit of a group
        (_SUMMARY, "runner", False),
        (_SUMMARY, "gate_runner", False),
        ('echo "a \\" b; runner=${runner}" >> "$GITHUB_STEP_SUMMARY"', "runner", False),  # an escaped quote
        ("gate_runner=y", "runner", False),  # a longer name
        ('echo "gate_runner=${gate_runner}"', "runner", False),
    ],
)
def test_a_script_line_sets_an_output_only_by_assignment_or_emit(line: str, key: str, expected: bool) -> None:
    """Prose that quotes ``key=`` (a step summary, even past an escaped quote) sets nothing; an assignment or an
    emit does."""
    assert sets_output(line, key) is expected


_ROUTE_SCRIPT = """\
runner='"ubuntu-latest"'
if [ "${HEAVY}" = "true" ]; then runner='["self-hosted","autobot-heavy"]'; fi
if [ "${HEAVY}" = "true" ]; then gate_runner='["self-hosted","autobot-light"]'; fi
echo "runner=${runner}" >> "$GITHUB_OUTPUT"
echo "gate_runner=${gate_runner}" >> "$GITHUB_OUTPUT"
echo "routing: autobot-heavy online=1; runner=${runner} gate_runner=${gate_runner}" >> "$GITHUB_STEP_SUMMARY"
"""


def _routed_run(output: str, call: bool) -> dict:
    """``decide`` picks the runner in a script, as ci.yml's route step does, and its summary line names
    autobot-heavy; ``next``, which every later job needs, runs on one of its outputs, as a direct job or as a
    reusable-workflow call's ``runner`` input."""
    ref = f"needs.decide.outputs.{output}"
    if call:
        nxt = {"needs": "decide", "uses": "./.github/workflows/_body.yml", "with": {"runner": f"${{{{ {ref} }}}}"}}
    else:
        nxt = {"needs": "decide", "runs-on": f"${{{{ fromJSON({ref}) }}}}"}
    decide = {
        "runs-on": "ubuntu-latest",
        "outputs": {key: f"${{{{ steps.route.outputs.{key} }}}}" for key in ("runner", "gate_runner")},
        "steps": [{"id": "route", "run": _ROUTE_SCRIPT}],
    }
    return {"decide": decide, "next": nxt, "work": {"needs": ["decide", "next"], "runs-on": "ubuntu-latest"}}


@pytest.mark.parametrize(
    ("output", "call", "expected"),
    [("runner", False, ["next"]), ("runner", True, ["next"]), ("gate_runner", False, []), ("gate_runner", True, [])],
)
def test_a_first_wave_job_on_a_heavy_route_output_is_reported(output: str, call: bool, expected: list[str]) -> None:
    """A first-wave job reading the heavy routing output is reported, as a direct job or as a call's input; the
    summary line that names autobot-heavy does not make ``gate_runner`` heavy."""
    assert heavy_first_wave(_routed_run(output, call)) == expected
