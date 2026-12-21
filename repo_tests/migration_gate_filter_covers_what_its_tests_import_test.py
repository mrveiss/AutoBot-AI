# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Migration Gate must run when the code its tests exercise changes (#17822).

**The defect this exists to prevent, which already happened once.** The gate's
path filter listed ``autobot-backend/migrations/**`` and
``autobot-backend/tests/migrations/**`` -- the tests' own location. It did not
list the production modules those tests import. So #17772 changed
``services/secrets_coordinator.py``, the filter did not match, ``migration-tests``
was **skipped**, the run rolled up to ``success``, and it merged. Five tests had
been failing and nobody was told for a day.

A skip is the dangerous shape here precisely because it is not a failure. The
gate reported the truth -- it did not run -- in a form that reads as consent.

This guard closes the loop the other way round: rather than trusting a
hand-maintained list, it derives what the tests actually import and requires the
filter to cover each one. Adding a new import to a migration test without
widening the filter now fails here instead of silently shrinking coverage.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
import yaml
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

#: Where the `migrations` globs live since #18208 -- one key in one filter file, loaded by ci.yml's
#: `changes` job. They used to be an inline `filters:` block AND a copy in `on.push.paths`.
_FILTER_FILE = Path(".github/filters/gate-paths.yml")
_WORKFLOW = Path(".github/workflows/_gate-migration.yml")
_CI = Path(".github/workflows/ci.yml")
_TEST_DIR = Path("autobot-backend/tests/migrations")
_FILTER_KEY = "migrations"
#: The narrower key the pure alembic/schema tests run on (#22820); the app-importing tests run on ``_FILTER_KEY``.
_PURE_KEY = "migrations_pure"
_CONFTEST = _TEST_DIR / "conftest.py"
#: The alembic chain itself: it runs in every job of the gate, so what its modules import is under test (#22827).
_MODULE_DIR = Path("autobot-backend/migrations")


def _tracked_python(root: Path, directory: Path) -> list[str]:
    """Every tracked python file under ``directory``: the whole input of one import sweep."""
    try:
        tracked = tracked_paths(root, directory.as_posix())
    except EmptyEnumeration:
        return []
    return [rel for rel in tracked if rel.endswith(".py")]


def _migration_test_files(root: Path) -> list[str]:
    return _tracked_python(root, _TEST_DIR)


def _migration_module_files(root: Path) -> list[str]:
    return _tracked_python(root, _MODULE_DIR)


REACH = declare(
    "migration-gate-test-import-sweep",
    discover=_migration_test_files,
    what="tracked migration test modules",
    roots=(_TEST_DIR.as_posix(),),
    growth=6,
)


REACH_MODULES = declare(
    "migration-gate-module-import-sweep",
    discover=_migration_module_files,
    what="tracked migration chain modules",
    roots=(_MODULE_DIR.as_posix(),),
    growth=6,
)

#: Import roots that resolve inside the repo, and the tree each lives under.
#: ``autobot-backend`` is on the path at runtime, so ``services.x`` means
#: ``autobot-backend/services/x.py``.
_ROOTS = {
    "services": "autobot-backend",
    "models": "autobot-backend",
    "api": "autobot-backend",
    "llc": "autobot-backend",
    "user_management": "autobot-backend",
    "autobot_shared": "",
}


def _filter_globs(source: str, key: str = _FILTER_KEY) -> list[str]:
    """The globs of one key in the filter file the ``changes`` job loads."""
    return list(yaml.safe_load(source)[key])


def _pure_test_names(root: Path) -> frozenset[str]:
    """``PURE_MIGRATION_TESTS`` read from the conftest source: the files the gate runs on ``migrations_pure``."""
    tree = parse_cache.parse((root / _CONFTEST).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "PURE_MIGRATION_TESTS" for t in node.targets):
            return frozenset(ast.literal_eval(node.value.args[0]))
    raise AssertionError(f"{_CONFTEST} no longer defines PURE_MIGRATION_TESTS")


def _in_group(rel: str, pure: bool, names: frozenset[str]) -> bool:
    """P = the listed pure files plus the conftest every test loads; A = every other file."""
    name = Path(rel).name
    return (name in names or name == _CONFTEST.name) == pure


def _file_imports(root: Path, rel: str, submodules: bool = False) -> set[str]:
    """Dotted module names one file imports; ``submodules`` also names ``from pkg import mod`` as ``pkg.mod``."""
    found: set[str] = set()
    module = parse_cache.parse((root / rel).read_text(encoding="utf-8", errors="replace"))
    for node in ast.walk(module):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
            if submodules:
                found.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


def _imported_modules(root: Path, pure: bool | None = None) -> set[str]:
    """First-party dotted module names imported by the migration tests (one group, or all when ``pure`` is None)."""
    found: set[str] = set()
    names = _pure_test_names(root)
    for rel in sorted(REACH.examined(root)):
        if pure is None or _in_group(rel, pure, names):
            found |= _file_imports(root, rel, submodules=True)
    return {m for m in found if m.split(".")[0] in _ROOTS}


def _chain_imported_modules(root: Path) -> set[str]:
    """First-party modules the alembic chain (``autobot-backend/migrations``) imports, ``from pkg import mod`` too."""
    found: set[str] = set()
    for rel in sorted(REACH_MODULES.examined(root)):
        found |= _file_imports(root, rel, submodules=True)
    return {m for m in found if m.split(".")[0] in _ROOTS}


def _module_to_path(module: str, root: Path) -> Path | None:
    """The repo-relative file a dotted module resolves to, if one exists."""
    head, *rest = module.split(".")
    base = Path(_ROOTS[head]) / head / Path(*rest) if rest else Path(_ROOTS[head]) / head
    for candidate in (base.with_suffix(".py"), base / "__init__.py"):
        if (root / candidate).is_file():
            return candidate
    return None


def _matches(rel: str, glob: str) -> bool:
    """dorny/paths-filter semantics: ``**`` spans directories, ``*`` does not."""
    parts = []
    for chunk in re.split(r"(\*\*/?|\*|\?)", glob):
        if chunk == "*":
            parts.append("[^/]*")
        elif chunk == "?":
            parts.append("[^/]")
        elif chunk in ("**", "**/"):
            parts.append(".*")
        else:
            parts.append(re.escape(chunk))
    return re.fullmatch("".join(parts), rel) is not None


def _split_coverage(modules: set[str], globs: list[str], root: Path) -> tuple[list[str], list[str]]:
    """``modules`` split into (covered, uncovered) by ``globs``; a module with no file is not this guard's subject."""
    uncovered, covered = [], []
    for module in sorted(modules):
        rel = _module_to_path(module, root)
        if rel is None:
            continue  # a namespace package or a module that moved
        (covered if any(_matches(rel.as_posix(), g) for g in globs) else uncovered).append(module)
    return covered, uncovered


def _covered_modules(
    pure: bool | None = None, key: str = _FILTER_KEY, chain: bool = False
) -> tuple[list[str], list[str], int]:
    """Modules imported by one test group (all when ``pure`` is None; the migration chain when ``chain``), split
    by coverage from filter ``key``."""
    root = repo_root()
    globs = _filter_globs((root / _FILTER_FILE).read_text(encoding="utf-8"), key)
    modules = _chain_imported_modules(root) if chain else _imported_modules(root, pure)
    covered, uncovered = _split_coverage(modules, globs, root)
    return covered, uncovered, len(globs)


def test_the_filter_has_one_home_and_no_trigger_copy() -> None:
    """Two copies of one list was the old bug; since #18208 there is one.

    The list is a key of ``gate-paths.yml``, loaded by ci.yml's ``changes`` job. The reusable body
    has no ``push``/``pull_request`` trigger, so there is no ``on.paths`` copy left to drift.
    """
    root = repo_root()
    ci = yaml.safe_load((root / _CI).read_text(encoding="utf-8"))
    loaded = [s["with"]["filters"] for s in ci["jobs"]["changes"]["steps"] if "paths-filter" in str(s.get("uses", ""))]
    assert str(_FILTER_FILE) in loaded, "ci.yml's `changes` job no longer loads the filter file holding `migrations`"
    body = yaml.safe_load((root / _WORKFLOW).read_text(encoding="utf-8"))
    triggers = body.get(True) or body.get("on") or {}
    assert set(triggers) == {
        "workflow_call"
    }, f"{_WORKFLOW.name} grew triggers {sorted(triggers)}: a path copy can return"
    assert _filter_globs((root / _FILTER_FILE).read_text(encoding="utf-8")), "the `migrations` key is empty"


def test_a_pull_request_is_filtered_and_merge_group_and_schedule_are_not() -> None:
    """#22820: only a PR or a stack is path-gated; a merge group and the scheduled run build unconditionally."""
    root = repo_root()
    ci = yaml.safe_load((root / _CI).read_text(encoding="utf-8"))
    expr = " ".join(str(ci["jobs"]["changes"]["outputs"]["run_migrations"]).split())
    assert "github.event_name == 'merge_group'" in expr
    assert "'push'" not in expr, "no CI runs on a push to main (owner rule 2026-12-09)"
    assert "steps.gp.outputs.migrations != 'false'" in expr
    schedule = yaml.safe_load((root / ".github/workflows/scheduled-migration-gate.yml").read_text(encoding="utf-8"))
    job = next(iter(schedule["jobs"].values()))
    assert job["uses"].endswith("/_gate-migration.yml")
    assert "if" not in job, "a scheduled run has no diff: it must run the matrix unconditionally"


def test_the_pure_group_runs_on_every_non_pr_event_and_on_a_pr_only_when_its_key_matched() -> None:
    """#22820: a push or merge group has no PR-sized diff, so both groups run; the gate reads the pure output."""
    ci = yaml.safe_load((repo_root() / _CI).read_text(encoding="utf-8"))
    expr = " ".join(str(ci["jobs"]["changes"]["outputs"]["run_migrations_pure"]).split())
    assert "steps.pr.outputs.is-pr != 'true'" in expr
    assert "steps.gp.outputs.self == 'true'" in expr
    assert "steps.gp.outputs.migrations_pure != 'false'" in expr
    pure = str(ci["jobs"]["run-migration-gate"]["with"]["pure"])
    assert "needs.changes.outputs.run_migrations_pure" in pure, "the gate no longer reads the pure group's output"


def test_every_module_the_migration_tests_import_is_covered_by_the_filter() -> None:
    covered, uncovered, _ = _covered_modules()
    assert not uncovered, (
        "the Migration Gate will NOT run when these change, yet its tests import them:\n  "
        + "\n  ".join(uncovered)
        + "\n\nAdd a matching glob to the `migrations` key of .github/filters/gate-paths.yml. "
        "A gate that skips on the code under test reports success without running (#17822)."
    )
    assert covered, "no first-party import resolved at all — the resolver is broken, not the filter"


def test_every_module_the_pure_migration_tests_import_is_covered_by_the_pure_key() -> None:
    """The pure group runs on ``migrations_pure`` alone (#22820): its imports, and the conftest's, must match it."""
    covered, uncovered, _ = _covered_modules(pure=True, key=_PURE_KEY)
    assert not uncovered, (
        "the pure migration tests will NOT run when these change, yet they (or the conftest) import them:\n  "
        + "\n  ".join(uncovered)
        + f"\n\nAdd a glob to the `{_PURE_KEY}` AND `{_FILTER_KEY}` keys of .github/filters/gate-paths.yml, or move "
        "the importing test out of PURE_MIGRATION_TESTS."
    )
    assert covered, "no first-party import of the pure group resolved: the resolver is broken, not the filter"


def test_every_module_the_app_importing_migration_tests_import_is_covered_by_the_migrations_key() -> None:
    covered, uncovered, _ = _covered_modules(pure=False, key=_FILTER_KEY)
    assert not uncovered, "app-importing migration tests import, uncovered by `migrations`:\n  " + "\n  ".join(
        uncovered
    )
    assert covered, "no first-party import of the app-importing group resolved"


@pytest.mark.parametrize("key", [_FILTER_KEY, _PURE_KEY])
def test_every_module_the_migration_chain_imports_is_covered_by_both_keys(key: str) -> None:
    """Every test, pure or not, runs the chain, so a change to what it imports must trigger both groups (#22827)."""
    covered, uncovered, _ = _covered_modules(key=key, chain=True)
    assert not uncovered, (
        f"a change to these will not run the `{key}` group, yet autobot-backend/migrations imports them:\n  "
        + "\n  ".join(uncovered)
        + f"\n\nAdd a glob to the `{_PURE_KEY}` AND `{_FILTER_KEY}` keys of .github/filters/gate-paths.yml."
    )
    assert len(covered) >= 5, f"only {len(covered)} chain import(s) resolved: the walk is broken, not the filter"


def test_the_pure_key_is_a_subset_of_the_migrations_key() -> None:
    """A hit on ``migrations_pure`` must also hit ``migrations``, or the job would be skipped around it."""
    source = (repo_root() / _FILTER_FILE).read_text(encoding="utf-8")
    missing = set(_filter_globs(source, _PURE_KEY)) - set(_filter_globs(source))
    assert not missing, f"`{_PURE_KEY}` globs absent from `{_FILTER_KEY}`: {sorted(missing)}"


def test_every_pure_test_name_is_a_tracked_migration_test_and_both_groups_are_populated() -> None:
    root = repo_root()
    names = _pure_test_names(root)
    tracked = {Path(rel).name for rel in REACH.examined(root)}
    assert names <= tracked, f"PURE_MIGRATION_TESTS names files that do not exist: {sorted(names - tracked)}"
    assert names, "no pure test listed: the split would run everything as app-importing"
    assert any(not _in_group(rel, True, names) for rel in REACH.examined(root)), "no app-importing test left"


def test_the_coverage_check_is_not_vacuous() -> None:
    """Non-vacuity, bound to what was actually resolved rather than to a clean result."""
    covered, _, glob_count = _covered_modules()
    assert len(covered) >= 15, (
        f"only {len(covered)} imported module(s) resolved to a file; expected the secrets and "
        "credential surface. A resolver that finds nothing makes the check above always pass."
    )
    assert glob_count >= 20, f"only {glob_count} globs read from the filter file"


#: Synthetic on purpose. Real repo globs here read to `glob_declared_reads_15900_test`
#: as trees THIS guard depends on, which would record a dependency that does not exist --
#: the matcher cases are data, not reads. Same shape as the prose-counting defects this
#: repo keeps finding, so the fix is to stop writing the literal, not to record it.
@pytest.mark.parametrize(
    ("rel", "glob", "expected"),
    [
        ("tree/services/secrets_coordinator.py", "tree/services/*secret*.py", True),
        ("tree/services/secrets_coordinator.py", "tree/elsewhere/**", False),
        ("tree/models/secret.py", "tree/models/**", True),
        ("tree/models/deep/nested/secret.py", "tree/models/**", True),
        # `*` must not cross a directory separator, or every glob matches everything
        # and the coverage check above passes by being broken.
        ("tree/services/sub/secret.py", "tree/services/*secret*.py", False),
        ("tree/services/secret.py", "tree/*/secret.py", True),
        ("tree/a/b/secret.py", "tree/*/secret.py", False),
    ],
)
def test_the_glob_matcher_itself(rel: str, glob: str, expected: bool) -> None:
    """The contrast pairs. A matcher that always returns True would pass the test above."""
    assert _matches(rel, glob) is expected


def test_the_import_detector_and_coverage_split_contrast(tmp_path: Path) -> None:
    """Contrast pairs for the chain and pure-test scans: ``from pkg import mod`` is named, and an uncovered one fails."""
    (tmp_path / "autobot_shared").mkdir()
    (tmp_path / "autobot_shared/__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "autobot_shared/db_errors.py").write_text("", encoding="utf-8")
    (tmp_path / "t.py").write_text("from autobot_shared import db_errors\nimport os\n", encoding="utf-8")
    assert _file_imports(tmp_path, "t.py") == {"autobot_shared", "os"}
    named = {m for m in _file_imports(tmp_path, "t.py", submodules=True) if m.split(".")[0] in _ROOTS}
    assert named == {"autobot_shared", "autobot_shared.db_errors"}, "first-party filter, as the real scans apply it"
    package_only, with_module = ["autobot_shared/__init__.py"], ["autobot_shared/__init__.py", "autobot_shared/db_*.py"]
    assert _split_coverage(named, package_only, tmp_path) == (["autobot_shared"], ["autobot_shared.db_errors"])
    assert _split_coverage(named, with_module, tmp_path) == (["autobot_shared", "autobot_shared.db_errors"], [])


#: Test files that carry no ``migration_gate`` marker ON PURPOSE (#22826): the Migration Gate selects with
#: ``-m migration_gate``, so an unmarked file is never run by it. Each runs in another named job instead, and
#: the checks below prove that job still names it. A new unmarked file fails here until it is marked or listed.
_STATIC_GATE_STEP = "the `Run static gates (no database)` step of _gate-migration.yml, which names the file by path"
_PYTHON_SUITE = "the python-suite shards of ci.yml (`autobot-backend` is a pytest path there), no database needed"
_RUNS_ELSEWHERE = {
    "test_ansible_migration_contract.py": _STATIC_GATE_STEP,
    "test_probe_ladder_selfcheck.py": _STATIC_GATE_STEP,
    "test_schema_authority.py": _STATIC_GATE_STEP,
    "test_attachment_sha256_outbox_19756.py": _PYTHON_SUITE,  # recording `op`, no database
    "test_company_os_cost_events_16016.py": _PYTHON_SUITE,  # in-memory sqlite
    "test_db_url.py": _PYTHON_SUITE,  # string assembly only
    "test_index_marker_adoption_20992.py": _PYTHON_SUITE,  # static facts against the revision chain
}


def _is_gate_marked(source: str) -> bool:
    """True when a module-level ``pytestmark`` mentions ``migration_gate``."""
    for node in parse_cache.parse(source).body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "pytestmark" for t in node.targets):
            return any(getattr(n, "attr", "") == "migration_gate" for n in ast.walk(node.value))
    return False


_MARKED = "import pytest\npytestmark = [pytest.mark.migration_gate, requires_postgres]\n"
_UNMARKED = "import pytest\npytestmark = [requires_postgres]\n"
_LOOSE = "import pytest\nmigration_gate = 1\n"


@pytest.mark.parametrize(("source", "expected"), [(_MARKED, True), (_UNMARKED, False), (_LOOSE, False)])
def test_is_gate_marked_contrast(source: str, expected: bool) -> None:
    """Contrast pair: a module-level ``migration_gate`` marker trips the detector; its absence does not."""
    assert _is_gate_marked(source) is expected


def _unmarked_test_files(root: Path) -> dict[str, str]:
    """Every ``test_*.py`` of the migration tests without the gate marker, name -> source."""
    files = {Path(rel).name: (root / rel).read_text(encoding="utf-8") for rel in REACH.examined(root)}
    return {n: s for n, s in files.items() if is_test_filename(n, include_conftest=False) and not _is_gate_marked(s)}


def test_every_migration_test_file_is_gate_marked_or_runs_in_a_named_job() -> None:
    unmarked = _unmarked_test_files(repo_root())
    unlisted = sorted(set(unmarked) - set(_RUNS_ELSEWHERE))
    assert not unlisted, (
        f"these migration tests carry no `migration_gate` marker, so `pytest -m migration_gate` skips them: {unlisted}"
        "\n\nAdd `pytestmark = [pytest.mark.migration_gate, requires_postgres]` (the Postgres tests), or list the file "
        "in _RUNS_ELSEWHERE with the job that runs it (#22826)."
    )
    stale = sorted(set(_RUNS_ELSEWHERE) - set(unmarked))
    assert not stale, f"_RUNS_ELSEWHERE lists files that are marked or gone, drop them: {stale}"


def _job_block(ci: str, job: str) -> str:
    """The text of one top-level ci.yml job: from its key to the next top-level job key (or the end)."""
    match = re.search(rf"^  {re.escape(job)}:\n(.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)", ci, re.M | re.S)
    assert match, f"{_CI.name} has no top-level job `{job}`"
    return match.group(1)


def test_the_jobs_named_in_the_allowlist_still_run_their_files() -> None:
    root = repo_root()
    gate = (root / _WORKFLOW).read_text(encoding="utf-8")
    ci = (root / _CI).read_text(encoding="utf-8")
    unmarked = _unmarked_test_files(root)
    for name, job in _RUNS_ELSEWHERE.items():
        if job == _STATIC_GATE_STEP:
            assert f"{_TEST_DIR.as_posix()}/{name}" in gate, f"{_WORKFLOW.name} no longer names {name}"
        else:
            assert "requires_postgres" not in unmarked[name], f"{name} needs Postgres: mark it migration_gate"
            # the python-suite's roots are the `targets=(...)` array of its python-shard job; a stack run may swap it for the selected tests
            # (#23551), and the full-run default is what keeps autobot-backend collected
            block = _job_block(ci, "python-shard")
            assert re.search(
                r"^\s+targets=\(autobot-backend autobot_shared ", block, re.M
            ), "python-shard lost autobot-backend"
            # the shard job also runs the SLM suite through `"$SLM_PYTHON" -m pytest`, which takes the same array
            # line: anchor on the backend call (`python -m pytest`) so that one cannot satisfy this check
            assert re.search(
                r'^\s+python -m pytest \\\n\s+"\$\{targets\[@\]\}" \\$', block, re.M
            ), "python-shard's backend pytest no longer runs the targets array"
