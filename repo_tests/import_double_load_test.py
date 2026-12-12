# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""No module may execute twice in one process (#22946): the static and the runtime half of one guard.

* Static: ``DoubleLoadDetector`` (codebase analytics' anti-pattern suite) over the first-party tree. Its
  retry, re-execution and second-name findings are the failures. There is no baseline and no exemption: any
  double load fails.
* Runtime: ``_import_once_hook`` inside the import-hermeticity sandbox counts executions per ``__file__``
  and fails the probe naming the file and both module names. The controls prove it can fail; the full-
  population sweep runs when ``AUTOBOT_IMPORT_HERMETICITY_SWEEP`` is set, as the hermeticity sweep does.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
import yaml
from repo_tests import _import_hermeticity_scope as scope
from repo_tests._import_once_hook import hook_source
from repo_tests._paths import repo_root
from repo_tests._reach import declare
from repo_tests.import_hermeticity_test import _MODULES_ENV, _SANDBOX, _SWEEP_ENV
from repo_tests.import_hermeticity_test import REACH as _SWEEP_REACH
from repo_tests.import_hermeticity_test import _probe, _selection

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._comment_syntax import strip_trailing_comment

_REPO_ROOT = repo_root()
_TREES = ("autobot-backend", "autobot_shared", "autobot-slm-backend")
_SKIP_PARTS = {"tests", "testkit", "node_modules", "venv", ".venv", "__pycache__", "fixtures"}
_STATIC_RULES = {"retry_after_failed_import", "module_re_execution", "two_import_names"}


def _first_party_paths(root: Path) -> list[str]:
    """Repo-relative first-party sources the static half parses; empty on a tree that holds none."""
    found = []
    for tree in _TREES:
        for path in sorted((root / tree).rglob("*.py")):
            rel = path.relative_to(root)
            if _SKIP_PARTS & set(rel.parts) or is_test_filename(path.name):  # includes conftest.py
                continue
            found.append(rel.as_posix())
    return found


REACH = declare(
    "double-load-static-sources",
    discover=_first_party_paths,
    # 3951 measured by this discovery function; pinned at 3951 - growth/2 = 3851. New in this PR, so there is no
    # base declaration to compute from: the pin can go after merge (#19676).
    floor=3851,
    growth=200,
    what="first-party source files",
    roots=_TREES,
)


def test_no_first_party_module_can_execute_twice_by_construction() -> None:
    """Static half: the detector's retry / re-execution / second-name findings over the tree are empty."""
    from code_intelligence.anti_pattern_detection.detectors.double_load import DoubleLoadDetector

    detector = DoubleLoadDetector()
    found, parsed = [], 0
    for rel in REACH.examined(_REPO_ROOT):
        source = (_REPO_ROOT / rel).read_text(encoding="utf-8")
        parsed += 1
        for item in detector.detect_file_level(parse_cache.parse(source), rel):
            if item.metrics["rule"] in _STATIC_RULES:
                found.append(item.description)
    REACH.completed(parsed, _REPO_ROOT)
    assert not found, "module(s) can execute twice in one process (fix it):\n" + "\n".join(found)


def _sandbox_with_hook(tmp: str, roots: list[str]) -> str:
    text = _SANDBOX.format(tree=str(_REPO_ROOT)) + hook_source(roots)
    Path(tmp, "sitecustomize.py").write_text(text, encoding="utf-8")
    return tmp


def _run_planted(files: dict[str, str], module: str, links: dict[str, str] | None = None) -> tuple[bool, str]:
    with tempfile.TemporaryDirectory() as tmp:
        for name, source in files.items():
            target = Path(tmp, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source, encoding="utf-8")
        for alias, target_name in (links or {}).items():
            os.symlink(Path(tmp, target_name), Path(tmp, alias))
        sandbox = _sandbox_with_hook(tempfile.mkdtemp(dir=tmp), [tmp, os.path.realpath(tmp)])
        return _probe(tmp, module, sandbox_dir=sandbox)


_FLAKY = (
    "import builtins\n"
    "if not hasattr(builtins, '_planted_flaky_seen'):\n"
    "    builtins._planted_flaky_seen = True\n"
    "    raise RuntimeError('first import fails part-way')\n"
)


def test_control_a_failed_import_retried_is_caught() -> None:
    driver = "try:\n    import planted_flaky\nexcept RuntimeError:\n    pass\nimport planted_flaky\n"
    ok, detail = _run_planted({"planted_flaky.py": _FLAKY, "planted_driver.py": driver}, "planted_driver")
    assert not ok, "a module re-executed after its first import failed was reported clean"
    assert "double load" in detail and "planted_flaky.py" in detail, detail


def test_control_one_file_under_two_names_is_caught() -> None:
    driver = (
        "import os, sys\nimport planted_pkg.inner\n"
        "sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'planted_pkg'))\nimport inner\n"
    )
    files = {"planted_pkg/__init__.py": "", "planted_pkg/inner.py": "VALUE = 1\n", "planted_driver2.py": driver}
    ok, detail = _run_planted(files, "planted_driver2")
    assert not ok, "one file executed under two names was reported clean"
    assert "inner.py" in detail and "'planted_pkg.inner'" in detail and "'inner'" in detail, detail


def test_control_a_reload_is_caught() -> None:
    driver = "import importlib\nimport planted_reloaded\nimportlib.reload(planted_reloaded)\n"
    ok, detail = _run_planted({"planted_reloaded.py": "VALUE = 1\n", "planted_driver3.py": driver}, "planted_driver3")
    assert not ok, "an importlib.reload was reported clean"
    assert "planted_reloaded.py" in detail, detail


_DIRECT = (
    "import importlib.util, os\n"
    "path = os.path.join(os.path.dirname(__file__), 'planted_direct.py')\n"
    "for _ in range(%d):\n"
    "    spec = importlib.util.spec_from_file_location('planted_direct', path)\n"
    "    spec.loader.exec_module(importlib.util.module_from_spec(spec))\n"
)


def test_control_two_direct_file_executions_are_caught() -> None:
    files = {"planted_direct.py": "VALUE = 1\n", "planted_driver5.py": _DIRECT % 2}
    ok, detail = _run_planted(files, "planted_driver5")
    assert not ok, "one file executed twice through spec.loader.exec_module was reported clean"
    assert "planted_direct.py" in detail, detail


def test_control_one_direct_file_execution_is_clean() -> None:
    files = {"planted_direct.py": "VALUE = 1\n", "planted_driver6.py": _DIRECT % 1}
    ok, detail = _run_planted(files, "planted_driver6")
    assert ok, f"a single direct execution was reported as a double load: {detail}"


_TWO_FILES = (
    "import importlib.util, os\n"
    "for name in ('planted_target', 'planted_alias'):\n"
    "    path = os.path.join(os.path.dirname(__file__), name + '.py')\n"
    "    spec = importlib.util.spec_from_file_location(name, path)\n"
    "    spec.loader.exec_module(importlib.util.module_from_spec(spec))\n"
)


def test_control_one_file_executed_through_a_symlink_alias_is_caught() -> None:
    files = {"planted_target.py": "VALUE = 1\n", "planted_driver7.py": _TWO_FILES}
    ok, detail = _run_planted(files, "planted_driver7", links={"planted_alias.py": "planted_target.py"})
    assert not ok, "one file executed under its own path and a symlink alias was reported clean"
    assert "double load" in detail and "planted_target.py" in detail, detail


def test_control_two_distinct_files_are_not_one_execution() -> None:
    files = {"planted_target.py": "VALUE = 1\n", "planted_alias.py": "VALUE = 2\n", "planted_driver8.py": _TWO_FILES}
    ok, detail = _run_planted(files, "planted_driver8")
    assert ok, f"two different files were reported as a double load: {detail}"


def test_control_a_module_imported_twice_normally_is_clean() -> None:
    driver = "import planted_once\nimport planted_once\nfrom planted_once import VALUE\n"
    ok, detail = _run_planted({"planted_once.py": "VALUE = 1\n", "planted_driver4.py": driver}, "planted_driver4")
    assert ok, f"a cached re-import was reported as a double load: {detail}"


def _require_reached(population: list, examined: list) -> None:
    """A sweep that selected nothing clears no module: fail it, whatever the findings say."""
    assert population, "the sweep population is empty: the runtime half examined nothing"
    assert examined, "the selection is empty: the runtime half examined nothing"


def test_control_an_empty_population_or_selection_is_refused() -> None:
    with pytest.raises(AssertionError, match="population is empty"):
        _require_reached([], [])
    with pytest.raises(AssertionError, match="selection is empty"):
        _require_reached([object()], [])
    _require_reached([object()], [object()])


@pytest.mark.skipif(
    not os.environ.get(_SWEEP_ENV),
    reason=f"the sweep runs in CI; set {_SWEEP_ENV}=1 to run it, one interpreter per module",
)
def test_no_module_executes_twice_when_imported_in_the_sandbox() -> None:
    """Runtime half over the hermeticity sweep's population (or a pull request's subset of it)."""
    population = _SWEEP_REACH.examined(_REPO_ROOT)
    examined = _selection(_REPO_ROOT, population, os.environ.get(_MODULES_ENV, ""))
    _require_reached(population, examined)
    failures, probed = [], 0
    with tempfile.TemporaryDirectory() as tmp:
        sandbox = _sandbox_with_hook(tmp, [str(_REPO_ROOT)])
        for entry in examined:
            ok, detail = _probe(entry.path_entry(_REPO_ROOT), entry.module, sandbox_dir=sandbox)
            probed += 1
            if not ok and ("double load" in detail or detail.startswith("TIMEOUT")):  # a hang is not a clean probe
                failures.append(f"{entry.tree}  {entry.module}  {detail}")
    assert probed == len(examined), f"probed {probed} of {len(examined)} selected modules"
    assert not failures, "module(s) executed twice in one process:\n" + "\n".join(failures)


def _code_of(run: str) -> str:
    """A shell ``run`` block with its comments stripped, so a path named only in a comment does not count."""
    return "\n".join(strip_trailing_comment(line, ("#",), escapes=True) for line in run.splitlines())


def test_the_hermeticity_sweep_workflow_runs_the_double_load_guard() -> None:
    """The guard only protects what a run executes: the sweep's pytest step must name this file (#22946)."""
    workflow = yaml.safe_load(
        (_REPO_ROOT / ".github/workflows/import-hermeticity-sweep.yml").read_text(encoding="utf-8")
    )
    runs = [step.get("run", "") for job in workflow["jobs"].values() for step in job.get("steps", [])]
    code = [_code_of(run) for run in runs if "pytest" in run]
    assert any("repo_tests/import_double_load_test.py" in c for c in code), "no pytest step runs the guard"
    assert {"repo_tests/import_double_load_test.py", "repo_tests/_import_once_hook.py"} <= scope.SELF_FILES
