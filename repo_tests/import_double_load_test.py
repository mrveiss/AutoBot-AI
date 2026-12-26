# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""No module may execute twice in one process (#22946): the static and the runtime half of one guard.

* Static: ``DoubleLoadDetector`` (codebase analytics' anti-pattern suite) over the first-party tree. Its
  retry, re-execution and second-name findings are the failures. There is no baseline and no exemption: any
  double load fails.
* Runtime: ``_import_once_hook`` inside the import-hermeticity sandbox counts executions per ``__file__``
  and fails the probe naming the file and both module names. The controls here prove it can fail; the
  full-population run is ``import_double_load_sweep.py``, which only the hermeticity sweep workflow runs (its
  name matches no ``python_files`` pattern, so the shards never collect it and nothing skips, owner 2026-12-13).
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
from repo_tests.import_hermeticity_test import _SANDBOX, _probe

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._comment_syntax import strip_trailing_comment

_REPO_ROOT = repo_root()
_TREES = ("autobot-backend", "autobot-slm-backend", "autobot_shared")
_SKIP_PARTS = {"tests", "testkit", "node_modules", "venv", ".venv", "__pycache__", "fixtures"}
_SWEEP_FILE = "repo_tests/import_double_load_sweep.py"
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
    # 4160 measured by this discovery function on stack 20261224-1605's tip, run 51602206179, on 2026-12-24
    # (main 4133 + 27 new sources), where 3964 sat in the window's bottom band; pinned mid-window at
    # 4160 - 0 skips - growth/2 = 4060 (was 3964 from 4064 on 2026-12-19, 3878 from 3978 on 2026-12-14).
    # Pinned by design (PINNED_BY_DESIGN, owner decision on #23154), so the repin script keeps it.
    floor=4060,  # mid-window: population 4160, window (3960, 4160); raised, never lowered (#23154)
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


def test_control_the_report_names_the_exception_that_aborted_the_first_run() -> None:
    """The sweep must say WHY the first run was abandoned, or a same-name double load has no site (#23026)."""
    driver = "try:\n    import planted_flaky\nexcept RuntimeError:\n    pass\nimport planted_flaky\n"
    ok, detail = _run_planted({"planted_flaky.py": _FLAKY, "planted_driver.py": driver}, "planted_driver")
    assert not ok
    assert "aborted by RuntimeError: first import fails part-way" in detail, detail


def test_control_a_multiline_abort_message_keeps_the_double_load_on_the_last_line() -> None:
    """CodeRabbit on #23538: the probe reads only a report's last line, so the abort cause must stay on one line."""
    multi = _FLAKY.replace("'first import fails part-way'", "'first line\\nsecond line'")
    driver = "try:\n    import planted_flaky\nexcept RuntimeError:\n    pass\nimport planted_flaky\n"
    ok, detail = _run_planted({"planted_flaky.py": multi, "planted_driver.py": driver}, "planted_driver")
    assert not ok and "double load" in detail, detail
    assert "first line\\nsecond line" in detail, detail


def test_control_an_exception_whose_str_raises_still_reaches_the_importer() -> None:
    """A hostile ``__str__`` must not replace the error the hook records (#23538)."""
    odd = "class Odd(Exception):\n    def __str__(self):\n        raise ValueError('str broke')\n" "raise Odd()\n"
    driver = "try:\n    import planted_odd\nexcept Exception as exc:\n    assert type(exc).__name__ == 'Odd', exc\n"
    ok, detail = _run_planted({"planted_odd.py": odd, "planted_driver.py": driver}, "planted_driver")
    assert ok, detail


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
    for guard in ("repo_tests/import_double_load_test.py", _SWEEP_FILE):
        assert any(guard in c for c in code), f"no pytest step runs {guard}"
    assert {"repo_tests/import_double_load_test.py", _SWEEP_FILE, "repo_tests/_import_once_hook.py"} <= scope.SELF_FILES


def test_the_sweep_only_half_is_never_collected_by_the_suite() -> None:
    """The full-population half runs only where the sweep sets it up; a `*_test.py` name would put it in the shards."""
    name = Path(_SWEEP_FILE).name
    assert (_REPO_ROOT / _SWEEP_FILE).is_file()
    assert not is_test_filename(name, include_js=False, include_conftest=False), f"{name} is a test-file name"
