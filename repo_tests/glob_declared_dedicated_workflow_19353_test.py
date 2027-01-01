# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every dedicated-workflow entry is a route that exists (#17930, #19353).

``GLOB_RUN_BY_A_DEDICATED_WORKFLOW`` says a guard runs although the python filter misses its tree. This
module reads that claim against the workflow and its path set. Split out of
``glob_declared_reads_15900_test.py`` at the file-size ceiling.
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404  # runs the selection script ci.yml itself holds
from pathlib import Path

import pytest
import yaml
from repo_tests._glob_declared_uncovered import GLOB_RUN_BY_A_DEDICATED_WORKFLOW
from repo_tests._glob_prefix_reads import glob_probe_path
from repo_tests._paths import repo_root
from repo_tests.glob_declared_reads_15900_test import _declared
from repo_tests.python_filter_covers_its_guards_test import _filter_patterns, _is_covered

REPO_ROOT = repo_root()


def workflow_triggers(document: dict) -> dict:
    """A workflow's ``on:`` block.

    PyYAML reads a bare ``on`` key as the BOOLEAN ``True`` (YAML 1.1's
    yes/no/on/off), so ``document["on"]`` is ``KeyError`` on every GitHub Actions
    file written the normal way. Both spellings are accepted rather than one, because
    a quoted ``"on":`` is also legal and the difference is invisible in the diff.
    """
    for key in (True, "on"):
        value = document.get(key)
        if value:
            return value
    return {}


def run_step_bodies(document: dict) -> list[str]:
    """Every ``run:`` script in the workflow -- what the job will actually EXECUTE.

    Parsed from the YAML rather than grepped out of the file, and this is the whole
    point of the function. A comment naming a guard, a `name:` that quotes it, or a
    path listed in prose all satisfy a text search while running nothing; twice in one
    day a check keyed on text was satisfied by a sentence that merely resembled the
    thing it was looking for. Only a `run:` value is evidence.
    """
    bodies: list[str] = []
    for job in (document.get("jobs") or {}).values():
        for step in (job or {}).get("steps") or []:
            script = (step or {}).get("run")
            if isinstance(script, str):
                bodies.append(script)
    return bodies


def test_a_dedicated_workflow_entry_really_runs_that_guard() -> None:
    """The second record is VERIFIED, not asserted (#17930).

    `_glob_declared_uncovered.py`'s rule has always had two exits: an entry leaves when
    the filter covers its tree, "or when a cheaper route runs that guard on its own
    trigger". The second exit had no mechanism, so taking it meant writing a sentence --
    and a record whose entries are sentences is the exemption its own header forbids.

    Three facts, each independently checkable, and all three have to hold:

      * the named workflow EXISTS;
      * its path filter fires on the tree the glob names (since #20825 a pull request reaches a dedicated
        workflow through ci.yml's fan-out, which reads its key in .github/filters/satellite-paths.yml) -- checked with the
        same matcher the python filter is checked with, so the two cannot drift;
      * a `run:` step in it INVOKES each guard recorded against the glob.

    Plus the staleness direction, because a record that cannot go stale is not checked:
    an entry whose glob the python filter now covers, or that no guard declares any
    more, must be deleted rather than left as decoration.
    """
    declarations, _ = _declared()
    patterns = _filter_patterns()

    for glob, (recorded, workflow, reason) in GLOB_RUN_BY_A_DEDICATED_WORKFLOW.items():
        assert len(reason) > 25, f"{glob}: reason too thin to act on -- {reason!r}"

        discovered = declarations.get(glob, set())
        assert recorded and recorded <= discovered, (
            f"{glob}: the record names {sorted(recorded)} but the guards declaring it are "
            f"{sorted(discovered)}. A workflow verified against the wrong guard list proves "
            f"nothing about the guards actually declaring this glob"
        )
        assert not _is_covered(glob_probe_path(glob), patterns), (
            f"{glob}: the python filter reaches this tree now, so the dedicated workflow is no "
            f"longer the reason it is covered -- delete this entry"
        )

        path = REPO_ROOT / workflow
        assert path.is_file(), (
            f"{glob}: {workflow} does not exist, so nothing runs " f"{sorted(recorded)} when that tree changes"
        )
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        satellites = (
            yaml.safe_load((REPO_ROOT / ".github/filters/satellite-paths.yml").read_text(encoding="utf-8")) or {}
        )
        paths = [str(entry) for entry in satellites.get(path.stem) or []]
        assert paths and paths != ["**"], (
            f"{glob}: {workflow} has no path filter in .github/filters/satellite-paths.yml. Without one it either "
            f"never runs on a pull request or runs on all of them -- neither is the targeted "
            f"trigger this entry claims"
        )
        assert _is_covered(glob_probe_path(glob), paths), (
            f"{glob}: {workflow}'s satellite paths {paths} do not fire on that tree, so a "
            f"change confined to it runs neither the python suite nor this workflow -- which is "
            f"the exact bypass this record exists to rule out"
        )

        bodies = run_step_bodies(document)
        for guard in sorted(recorded):
            assert any(guard in body for body in bodies), (
                f"{glob}: no `run:` step in {workflow} invokes {guard}. The workflow fires on the "
                f"right paths and then does not run the guard, which reads as coverage and is not"
            )


def test_a_workflow_that_only_MENTIONS_the_guard_does_not_count() -> None:
    """The control for the check above, which is otherwise satisfied by prose.

    Every string here names the guard somewhere a text search would find it -- a step
    name, an `env:` value, a comment that YAML discards -- and none of them runs it.
    Without this, `run_step_bodies` could be reduced to reading the file and the
    verification would still pass.
    """
    guard = "repo_tests/docs_liquid_tags_are_defined_17930_test.py"
    document = yaml.safe_load(
        "name: looks-right\n"
        "'on':\n"
        "  pull_request:\n"
        "    paths: ['docs/**/*.md']\n"
        "jobs:\n"
        "  j:\n"
        "    steps:\n"
        f"      # runs {guard}\n"
        f"      - name: Run {guard}\n"
        f"        env:\n"
        f"          GUARD: {guard}\n"
        "        uses: ./.github/actions/setup-python-ci\n"
    )
    assert not any(guard in body for body in run_step_bodies(document)), (
        "a step that merely NAMES the guard was read as running it -- the detector is keyed on "
        "text somewhere in the file rather than on a `run:` script"
    )
    # The contrast, so "ignore mentions" cannot degenerate into ignoring everything.
    real = yaml.safe_load(f"jobs:\n  j:\n    steps:\n      - run: python3 -m pytest {guard} -q\n")
    assert any(guard in body for body in run_step_bodies(real)), "a real `run:` step was not seen"


def test_the_trigger_block_is_read_through_yamls_boolean_on_key() -> None:
    """`on:` parses as `True`, and a lookup by the string silently finds nothing.

    A helper that returned `{}` here would make every path assertion above vacuous while
    the test still passed -- the failure is invisible precisely because it looks clean.
    """
    document = yaml.safe_load("on:\n  pull_request:\n    paths: ['docs/**/*.md']\n")
    assert "on" not in document, "PyYAML no longer folds a bare `on` key to True; simplify the helper"
    assert workflow_triggers(document).get("pull_request", {}).get("paths") == ["docs/**/*.md"]
    assert workflow_triggers(yaml.safe_load("'on':\n  pull_request:\n    paths: ['x']\n"))


def _changes_job() -> dict:
    document = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    return document["jobs"]["changes"]


def _selection_step() -> dict:
    (step,) = [s for s in _changes_job()["steps"] if s.get("id") == "sat"]
    return step


@pytest.mark.parametrize(
    ("suite", "expected"),
    [("false", ["actionlint", "built-glob-guards"]), ("true", ["actionlint"])],
    ids=["suite-does-not-run", "suite-runs"],
)
def test_the_built_glob_guards_are_dispatched_only_when_the_suite_does_not_run(
    tmp_path: Path, suite: str, expected: list[str]
) -> None:
    output = tmp_path / "output"
    env = {
        "PATH": os.environ["PATH"],
        "GITHUB_OUTPUT": str(output),
        "MATCHED": '["built-glob-guards", "actionlint"]',
        "SUITE_RUNS": suite,
    }
    script = _selection_step()["run"]
    subprocess.run(["bash", "-c", script], env=env, check=True)  # nosec B603 B607  # script from ci.yml
    assert json.loads(output.read_text(encoding="utf-8").removeprefix("satellites=")) == expected


def test_the_selection_asks_the_same_question_as_the_suite() -> None:
    """One source: `run_python_suite`, so python-paths.yml is never restated here."""
    assert _selection_step()["env"]["SUITE_RUNS"] == _changes_job()["outputs"]["run_python_suite"]
