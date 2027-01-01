# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The duplication guard must name WHICH scope failed (#16163).

The step this covers used to say, in its own output, that it could not tell:

    A duplication scope exceeded its baseline. There are TWO,
    and this step cannot tell which failed -- read the step above.

A correct verdict the reader cannot attribute costs the same investigation as a
wrong one. These tests run the step's real shell with each outcome in turn,
rather than reasoning about which branch would be taken -- the reasoning is what
produced the original defect.

#16319: the pins are absolute duplicated-line counts, and the gate steps and
this step read jscpd's report through one parser, ``scripts/duplication_gate.py``.
"""

from __future__ import annotations

import importlib.util
import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
import yaml
from repo_tests._paths import repo_root

WORKFLOW = Path(".github/workflows/duplication-guard.yml")

MAIN_SCOPE = "autobot-backend + autobot-frontend/src"
SLM_SCOPE = "autobot_shared + autobot-slm-backend + autobot-slm-frontend/src"


def _explain_step() -> dict:
    """The `Explain failure` step, located by name rather than by index."""
    document = yaml.safe_load((repo_root() / WORKFLOW).read_text(encoding="utf-8"))
    job = document["jobs"]["duplication-guard"]  # not the first job: #20825 put pr-context ahead of it
    for step in job["steps"]:
        if step.get("name") == "Explain failure":
            return step
    raise AssertionError("no step named 'Explain failure' in duplication-guard.yml")


def _job() -> dict:
    document = yaml.safe_load((repo_root() / WORKFLOW).read_text(encoding="utf-8"))
    return document["jobs"]["duplication-guard"]  # not the first job: #20825 put pr-context ahead of it


def _step(step_id: str) -> dict:
    for step in _job()["steps"]:
        if step.get("id") == step_id:
            return step
    raise AssertionError(f"no step with id {step_id!r} in duplication-guard.yml")


def _scope_dirs_env() -> dict[str, str]:
    """The ``*_SCOPE_DIRS`` the explain step reads, taken from the job's own ``env:`` so they stay single-sourced."""
    scopes = {k: str(v) for k, v in _job().get("env", {}).items() if k.endswith("_SCOPE_DIRS")}
    assert len(scopes) == 5, f"expected five *_SCOPE_DIRS in the job env, found {sorted(scopes)}"
    return scopes


def _run_explain(main_outcome: str, slm_outcome: str, **extra_env: str) -> str:
    """Execute the step's real script with the two step outcomes injected.

    Run from the repository root, as in CI: the step calls
    ``scripts/duplication_gate.py`` by relative path.
    """
    bash = shutil.which("bash")
    if bash is None:  # pragma: no cover - every CI image has bash
        pytest.skip("bash unavailable")
    with tempfile.TemporaryDirectory() as scratch:
        result = subprocess.run(
            [bash, "-c", _explain_step()["run"]],
            capture_output=True,
            text=True,
            cwd=repo_root(),
            env={
                "PATH": "/usr/bin:/bin",
                **_scope_dirs_env(),
                "MAIN_OUTCOME": main_outcome,
                "SLM_OUTCOME": slm_outcome,
                "MAX_DUP_LINES": "11723",
                "SLM_MAX_DUP_LINES": "4729",
                "TOOLING_OUTCOME": "success",
                "CROSS_GUI_OUTCOME": "success",
                "CROSS_BACKEND_OUTCOME": "success",
                "TOOLING_MAX_DUP_LINES": "230",
                "CROSS_GUI_MAX_DUP_LINES": "9616",
                "CROSS_BACKEND_MAX_DUP_LINES": "4107",
                # The fixture overrides every ``*_LOG`` path with a file in its own empty directory
                # (#17377); a test that wants the step's default path passes ``MAIN_LOG=""``, and one that
                # wants a log passes it in ``extra_env``, which wins.
                "MAIN_LOG": str(Path(scratch) / "main-dup.log"),
                "SLM_LOG": str(Path(scratch) / "slm-gate.log"),
                "TOOLING_LOG": str(Path(scratch) / "tooling-gate.log"),
                "CROSS_GUI_LOG": str(Path(scratch) / "cross-gui-gate.log"),
                "CROSS_BACKEND_LOG": str(Path(scratch) / "cross-backend-gate.log"),
                **extra_env,
            },
        )
    return result.stdout + result.stderr


def test_without_the_job_scope_dirs_the_named_scope_comes_out_empty(monkeypatch) -> None:
    """Contrast: the harness must feed the job-level env; with it absent the scope is blank, which the tests detect."""
    monkeypatch.setattr(sys.modules[__name__], "_scope_dirs_env", lambda: {})
    output = _run_explain(main_outcome="failure", slm_outcome="success")
    assert MAIN_SCOPE not in output


def test_both_gating_steps_carry_an_id() -> None:
    """Attribution depends on the ids; without them the step cannot tell."""
    document = yaml.safe_load((repo_root() / WORKFLOW).read_text(encoding="utf-8"))
    job = document["jobs"]["duplication-guard"]  # not the first job: #20825 put pr-context ahead of it
    ids = {step.get("id") for step in job["steps"]}
    assert {"main_scope", "slm_scope"} <= ids, f"gating step ids missing, found {sorted(i for i in ids if i)}"


def test_the_step_no_longer_says_it_cannot_tell_which_failed() -> None:
    """The admission of blindness must go once the blindness is fixed.

    Leaving it in is worse than harmless: a reader who sees it stops looking for
    the attribution that is now right there.
    """
    body = _explain_step()["run"]
    assert "cannot tell which failed" not in body
    assert "read the step above" not in body


def test_only_the_failing_scope_is_named_when_main_fails() -> None:
    """#16163 AC: a scope passing while the other fails names ONLY the failing one."""
    output = _run_explain(main_outcome="failure", slm_outcome="success")
    assert MAIN_SCOPE in output
    assert SLM_SCOPE not in output, "named the passing scope -- the reader cannot tell which to fix"


def test_only_the_failing_scope_is_named_when_slm_fails() -> None:
    """The same, in the other direction.

    Run in turn rather than asserted once, because a script that names whichever
    scope it checks first passes a single-direction test.
    """
    output = _run_explain(main_outcome="success", slm_outcome="failure")
    assert SLM_SCOPE in output
    assert MAIN_SCOPE not in output, "named the passing scope -- the reader cannot tell which to fix"


@pytest.mark.parametrize(
    ("main_outcome", "slm_outcome", "named", "unnamed"),
    [
        ("failure", "success", "(env MAX_DUP_LINES)", "(env SLM_MAX_DUP_LINES)"),
        ("success", "failure", "(env SLM_MAX_DUP_LINES)", "(env MAX_DUP_LINES)"),
    ],
)
def test_the_failing_scope_names_its_own_env_var(main_outcome, slm_outcome, named, unnamed) -> None:
    """#16163 AC1: the value says how far over; the env var name says which knob.

    Matched as the whole `(env NAME)` token, because `MAX_DUP_LINES` is a
    substring of `SLM_MAX_DUP_LINES` and a bare substring check would pass either way.
    """
    output = _run_explain(main_outcome=main_outcome, slm_outcome=slm_outcome)
    assert named in output, f"the failing scope did not name {named}"
    assert unnamed not in output, f"named {unnamed}, the passing scope's knob"


@pytest.mark.parametrize(
    ("outcome_var", "label", "scope", "pin"),
    [
        (
            "TOOLING_OUTCOME",
            "The tooling duplication scope",
            "scripts + tools + pipeline-scripts",
            "TOOLING_MAX_DUP_LINES",
        ),
        (
            "CROSS_GUI_OUTCOME",
            "The cross-GUI duplication scope",
            "autobot-frontend/src + autobot-slm-frontend/src + autobot-plugins + libs/autobot-ui",
            "CROSS_GUI_MAX_DUP_LINES",
        ),
        (
            "CROSS_BACKEND_OUTCOME",
            "The cross-backend duplication scope",
            "autobot-backend + autobot-slm-backend + autobot_shared + plugins",
            "CROSS_BACKEND_MAX_DUP_LINES",
        ),
    ],
)
def test_each_18559_scope_names_itself_and_its_own_env_var(outcome_var, label, scope, pin) -> None:
    """#18559: the three added scopes are attributed like the first two.

    Each fails alone; its label, tree list and ``(env NAME)`` token must appear,
    and the two original scopes must not be blamed.
    """
    output = _run_explain("success", "success", **{outcome_var: "failure"})

    assert label in output
    assert scope in output
    assert f"(env {pin})" in output
    assert "outside every duplication gate" not in output
    assert MAIN_SCOPE not in output and SLM_SCOPE not in output


def test_both_are_named_when_both_fail() -> None:
    """Neither may be dropped when both exceeded."""
    output = _run_explain(main_outcome="failure", slm_outcome="failure")
    assert MAIN_SCOPE in output
    assert SLM_SCOPE in output


def test_a_failure_outside_both_gates_says_so_rather_than_blaming_duplication() -> None:
    """`if: failure()` fires for ANY earlier failure -- checkout, node, npx.

    Reporting a duplication error then would be a guess, and it is the guess a
    reader would act on. The honest output names the outcomes and says the cause
    is elsewhere.
    """
    output = _run_explain(main_outcome="success", slm_outcome="success")
    assert "outside every duplication gate" in output
    assert MAIN_SCOPE not in output
    assert SLM_SCOPE not in output


def test_a_missing_log_reports_no_figure_rather_than_a_guessed_one() -> None:
    """With no captured log there is no measurement, and none is invented.

    The tests above run without the jscpd logs present, so this is the path they
    all take -- asserted explicitly so a future change that starts printing a
    default or a zero is caught here rather than believed in a PR comment.
    """
    output = _run_explain(main_outcome="failure", slm_outcome="success")
    assert "no captured log" in output or "could not read jscpd totals" in output
    assert "OVER BY" not in output, "reported an overage with no log to measure from"


def _explain_with_default_log_dir(runner_temp: Path, job_dir: Path) -> str:
    """Run the step with ``MAIN_LOG`` unset (empty), so it falls back to its own default under ``DUP_LOG_DIR``.

    The pin sits one line under the stray row's 4729 duplicated lines: a log that is read shows an overage.
    """
    return _run_explain(
        main_outcome="failure",
        slm_outcome="success",
        MAIN_LOG="",
        MAX_DUP_LINES="4728",
        DUP_LOG_DIR=str(job_dir),
        RUNNER_TEMP=str(runner_temp),
        TMPDIR=str(runner_temp),
    )


def test_a_stray_tmp_log_cannot_change_the_verdict(tmp_path) -> None:
    """#17377, #23274: a leftover ``main-dup.log`` outside the job's own directory must not be read.

    ``tmp_path`` stands in for the runner temp root, where a persistent runner keeps files between
    jobs. The stray over-pin log sits directly in it, which is where a default regressed to
    ``${RUNNER_TEMP}/main-dup.log`` would look; the job's ``DUP_LOG_DIR`` is a fresh empty directory
    beneath it. Nothing touches the real ``/tmp``, so the test never skips on runner state.
    """
    (tmp_path / "main-dup.log").write_text(_REAL_JSCPD_TOTAL_ROW + "\n", encoding="utf-8")
    job_dir = tmp_path / "duplication-guard.fresh"
    job_dir.mkdir()

    output = _explain_with_default_log_dir(tmp_path, job_dir)

    assert "no captured log" in output
    assert "OVER BY" not in output, "the explain step read a stray log outside the job's directory"


def test_the_default_log_is_the_one_in_the_job_directory(tmp_path) -> None:
    """The control for the test above: a log placed IN ``DUP_LOG_DIR`` is read, so that directory is the default."""
    job_dir = tmp_path / "duplication-guard.fresh"
    job_dir.mkdir()
    (job_dir / "main-dup.log").write_text(_REAL_JSCPD_TOTAL_ROW + "\n", encoding="utf-8")

    output = _explain_with_default_log_dir(tmp_path, job_dir)

    assert "OVER BY:   1 lines" in output


#: A fixed temp path in any spelling: ``/tmp``, ``/var/tmp``, ``${RUNNER_TEMP:-/tmp}``, ``> /tmp``, ``"/tmp"``.
_FIXED_TMP = re.compile(r"(?<![\w.])/(?:var/)?tmp\b")


def _strip_comment(line: str) -> str:
    """Cut a line at the first ``#`` that opens a comment: outside quotes, at line start or after whitespace.

    Inside double quotes a backslash escapes the next character, so ``\\"`` does not close the string.
    """
    quote, escaped = "", False
    for index, char in enumerate(line):
        if escaped:
            escaped = False
        elif quote == '"' and char == "\\":
            escaped = True
        elif quote:
            quote = "" if char == quote else quote
        elif char in "\"'":
            quote = char
        elif char == "#" and (index == 0 or line[index - 1].isspace()):
            return line[:index]
    return line


def _without_comments(text: str) -> str:
    return "\n".join(_strip_comment(line) for line in text.splitlines())


@pytest.mark.parametrize(
    "workflow",
    [
        "duplication-guard.yml",
        "_gate-docker-smoke.yml",
        "co-located-smoke.yml",
    ],
)
def test_no_workflow_step_writes_a_fixed_tmp_path(workflow) -> None:
    """#23274: files under a fixed /tmp outlive the job on a persistent runner and are read by the next one."""
    code = _without_comments((repo_root() / ".github" / "workflows" / workflow).read_text(encoding="utf-8"))
    assert _FIXED_TMP.search(code) is None, f"{workflow} names a fixed /tmp path again"


@pytest.mark.parametrize("spelling", ["/tmp/x.log", '"/tmp"', "> /tmp", "${RUNNER_TEMP:-/tmp}", "/var/tmp/x"])
def test_the_fixed_tmp_matcher_sees_every_spelling(spelling) -> None:
    assert _FIXED_TMP.search(_without_comments(f"run: tee {spelling}")) is not None


def test_a_hash_inside_quotes_does_not_hide_a_tmp_path_but_a_comment_does() -> None:
    """The comment stripper keeps text after a quoted ``#`` (escaped quotes included) and drops a real comment."""
    assert _FIXED_TMP.search(_without_comments('echo "x #1 /tmp/y"')) is not None
    assert _FIXED_TMP.search(_without_comments("echo 'x #1 /tmp/y'")) is not None
    assert _FIXED_TMP.search(_without_comments('echo "a \\" #b /tmp"')) is not None
    assert _FIXED_TMP.search(_without_comments("echo ok  # not /tmp/y")) is None
    assert _FIXED_TMP.search(_without_comments("# /tmp/y")) is None


#: One real jscpd Total row, captured verbatim from run 34414434867 -- the run
#: whose 4729/259798 figures #16163 is written about. ANSI codes and U+2502 box
#: characters intact, because those are exactly what the first parser could not
#: read: it required an ASCII pipe, and real output contains none.
_REAL_JSCPD_TOTAL_ROW = (
    "\x1b[90m\u2502\x1b[39m \x1b[1mTotal:\x1b[22m     \x1b[90m\u2502\x1b[39m 759            "
    "\x1b[90m\u2502\x1b[39m 259798      \x1b[90m\u2502\x1b[39m 1227700      "
    "\x1b[90m\u2502\x1b[39m 135           \x1b[90m\u2502\x1b[39m 4729 (1.82%)   \x1b[90m\u2502\x1b[39m"
)


def _gate_module():
    """The parser the workflow runs, loaded from its file rather than re-implemented."""
    spec = importlib.util.spec_from_file_location("duplication_gate", repo_root() / "scripts" / "duplication_gate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_parser_reads_a_real_jscpd_row_not_a_synthetic_one() -> None:
    """#16163: the first parser passed its own fixtures and failed every real log.

    It matched on ASCII `|`. jscpd draws with U+2502 wrapped in ANSI colour, so
    there is not one ASCII pipe in real output. The fixture is therefore a
    captured production row, and since #16319 it is read by the workflow's own
    parser, not by a copy of it written here.

    Asserts the FIGURES, not that parsing succeeded: an off-by-one in the field
    split once read 1,227,700 tokens as the line count.
    """
    totals = _gate_module().parse_totals(_REAL_JSCPD_TOTAL_ROW + "\n")

    assert (totals.duplicated_lines, totals.lines, totals.clones) == (4729, 259798, 135)


def test_explain_reports_the_overage_in_lines_against_the_pin(tmp_path) -> None:
    """#16319 AC4: the failing scope's overage, in duplicated lines, against its pin."""
    log = tmp_path / "slm-gate.log"
    log.write_text(_REAL_JSCPD_TOTAL_ROW + "\n", encoding="utf-8")

    output = _run_explain("success", "failure", SLM_LOG=str(log), SLM_MAX_DUP_LINES="4728")

    assert "OVER BY:   1 lines" in output
    assert "(env SLM_MAX_DUP_LINES)" in output


#: jscpd options that take the next word, so that word is not a scanned path.
_JSCPD_VALUE_OPTIONS = frozenset({"-k", "-l", "-f", "-i", "-r"})
_ARRAY_READ = re.compile(r'^\s*read -r -a (\w+) <<< "\$\{(\w+)\}"\s*$', re.MULTILINE)


def _scanned_operands(run: str) -> list[str]:
    """The path operands of the step's one jscpd call."""
    calls = [line for line in run.replace("\\\n", " ").splitlines() if "jscpd@" in line]
    assert len(calls) == 1, f"expected one jscpd call, found {len(calls)}"
    words = iter(shlex.split(calls[0].split("|")[0]))
    assert any("jscpd@" in word for word in words)  # consumes the words up to the package
    operands = []
    for word in words:
        if word in _JSCPD_VALUE_OPTIONS:
            next(words, None)
        elif not word.startswith("-") and word != "2>&1":
            operands.append(word)
    return operands


def _scans_the_scope(run: str, dirs_var: str) -> bool:
    """jscpd scans exactly the array read from *dirs_var*, which nothing else in the script assigns."""
    reads = _ARRAY_READ.findall(run)
    if [var for _, var in reads] != [dirs_var]:
        return False
    array = reads[0][0]
    if re.search(rf"(?:^|[\s;]){array}(?:\+?=|\[)|\b{dirs_var}=", run, re.MULTILINE):
        return False
    return _scanned_operands(run) == [f"${{{array}[@]}}"]


_GATES = [
    ("main_scope", "autobot-backend autobot-frontend/src", "main-dup.log", "MAX_DUP_LINES"),
    ("slm_scope", "autobot_shared autobot-slm-backend autobot-slm-frontend/src", "slm-gate.log", "SLM_MAX_DUP_LINES"),
    ("tooling_scope", "scripts tools pipeline-scripts", "tooling-gate.log", "TOOLING_MAX_DUP_LINES"),
    (
        "cross_gui_scope",
        "autobot-frontend/src autobot-slm-frontend/src autobot-plugins libs/autobot-ui",
        "cross-gui-gate.log",
        "CROSS_GUI_MAX_DUP_LINES",
    ),
    (
        "cross_backend_scope",
        "autobot-backend autobot-slm-backend autobot_shared plugins",
        "cross-backend-gate.log",
        "CROSS_BACKEND_MAX_DUP_LINES",
    ),
]


@pytest.mark.parametrize(("step_id", "trees", "log", "pin"), _GATES)
def test_each_gate_scans_its_declared_scope_and_applies_its_own_pin(step_id, trees, log, pin) -> None:
    """The boundary a reader meets in the env comments must be the one scanned (RATCHET_BASELINES rule 2).

    Also pins that the percentage gate is gone: jscpd's own ``--threshold`` must
    not come back beside the count.
    """
    step = _step(step_id)
    run = step["run"]

    dirs_var = step_id.upper() + "_DIRS"  # main_scope -> MAIN_SCOPE_DIRS, declared once in the job env
    assert _job()["env"][dirs_var] == trees
    assert dirs_var not in step.get("env", {}), "a step env would replace the declared scope"
    assert _scans_the_scope(run, dirs_var), "jscpd must scan the array built from the job-level scope"
    assert f'scripts/duplication_gate.py "${{DUP_LOG_DIR}}/{log}" "${{{pin}}}"' in run
    assert "--threshold" not in run


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('"${scope[@]}"', "autobot-backend"),  # a hardcoded folder, the variable still read
        ('"${scope[@]}"', '"${scope[@]}" autobot-backend'),
        ("${MAIN_SCOPE_DIRS}", "${SLM_SCOPE_DIRS}"),
        ('<<< "${MAIN_SCOPE_DIRS}"', '<<< "${MAIN_SCOPE_DIRS}"\nscope=(autobot-backend)'),
        ("read -r -a scope", "MAIN_SCOPE_DIRS=autobot-backend\nread -r -a scope"),
    ],
)
def test_a_gate_that_scans_something_else_fails_the_scope_check(old, new) -> None:
    run = _step("main_scope")["run"]
    changed = run.replace(old, new, 1)
    assert changed != run, f"the contrast no longer applies: {old!r} is not in the step"
    assert not _scans_the_scope(changed, "MAIN_SCOPE_DIRS")


def test_the_pins_are_duplicated_line_counts_not_percentages() -> None:
    # The pins moved to .github/duplication-pins.json (#16324); the job env carries none.
    env = _job()["env"]
    pins = json.loads((repo_root() / ".github" / "duplication-pins.json").read_text(encoding="utf-8"))

    assert isinstance(pins["MAX_DUP_LINES"], int) and isinstance(pins["SLM_MAX_DUP_LINES"], int)
    assert "THRESHOLD" not in env and "SLM_THRESHOLD" not in env
