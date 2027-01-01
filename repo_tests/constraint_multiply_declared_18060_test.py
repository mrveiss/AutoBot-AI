# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A package declared in two or more requirements files has ONE home, ``constraints/shared.txt`` (#18060).

``scripts/check_constraint_drift.py`` used to fail only on a re-declared version of the ten names the
constraints file already pinned, so every other package carried its own spec per file and the specs
drifted apart. These tests plant the offence and require the guard to name it, so a guard that has
stopped looking cannot report clean.
"""

from __future__ import annotations

import importlib.util
import os
import re
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

_ROOT = repo_root()


@pytest.fixture(scope="module")
def guard():
    spec = importlib.util.spec_from_file_location("check_constraint_drift", _ROOT / "scripts/check_constraint_drift.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _violations(guard, tmp_path: Path, files: dict[str, str], shared: set[str]) -> list[str]:
    paths = []
    for name, body in files.items():
        p = tmp_path / name
        p.write_text(body, encoding="utf-8")
        paths.append(p)
    return guard.find_violations(guard._declarations(paths), shared)


def test_a_package_pinned_in_two_files_outside_shared_is_named(guard, tmp_path):
    found = _violations(guard, tmp_path, {"a.txt": "planted-pkg>=1.0\n", "b.txt": "planted-pkg>=2.0\n"}, set())
    assert any("planted-pkg" in v and "absent from" in v for v in found), found


def test_a_pin_in_one_file_and_a_bare_name_in_another_is_named(guard, tmp_path):
    found = _violations(guard, tmp_path, {"a.txt": "planted-pkg[extra]==1.0\n", "b.txt": "planted-pkg\n"}, set())
    assert any("planted-pkg" in v for v in found), found


def test_a_pin_with_extras_for_a_constrained_package_is_named(guard, tmp_path):
    found = _violations(guard, tmp_path, {"a.txt": "planted-pkg[extra]>=1.0\n"}, {"planted-pkg"})
    assert any("re-pins a constrained package" in v for v in found), found


def test_bare_names_and_a_single_declaration_are_clean(guard, tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "EXEMPT", {})
    monkeypatch.setattr(guard, "DIRECT_URL_PINS", {})
    files = {"a.txt": "shared-pkg\nonly-here>=1.0\n", "b.txt": "shared-pkg\n"}
    assert _violations(guard, tmp_path, files, {"shared-pkg"}) == []


def test_a_stale_exemption_is_an_error(guard, tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "EXEMPT", {"gone-pkg": "reason"})
    found = _violations(guard, tmp_path, {"a.txt": "gone-pkg>=1.0\n"}, set())
    assert any("stale EXEMPT" in v for v in found), found


def test_the_guard_reads_the_real_manifests_and_the_tree_is_clean(guard):
    cwd = Path.cwd()
    os.chdir(_ROOT)
    try:
        files = {str(f) for f in guard.requirement_files()}
        assert "autobot-backend/requirements.txt" in files, "the guard no longer reaches the backend manifest"
        assert guard.main() == 0
    finally:
        os.chdir(cwd)


def test_the_population_counted_a_second_way_is_the_same_set(guard):
    """The guard reads a name with its own pattern. ``packaging`` reads the same lines here, and the two sets of
    packages declared in several files must be equal; a count would hide one name missed and one invented."""
    from packaging.requirements import InvalidRequirement, Requirement

    where: dict[str, set[str]] = {}
    versioned = set()
    for path in guard.requirement_files():
        for raw in (_ROOT / path).read_text(encoding="utf-8").splitlines():
            try:
                req = Requirement(re.split(r"(?:^|\s)#", raw, maxsplit=1)[0].strip())
            except InvalidRequirement:
                continue  # an empty line, a comment, an option
            name = guard._norm(req.name)
            where.setdefault(name, set()).add(str(path))
            if req.specifier or req.url:
                versioned.add(name)
    several = {name for name, files in where.items() if len(files) > 1}
    declared = guard._declarations(guard.requirement_files())
    assert several == {name for name, sites in declared.items() if len({f for f, *_ in sites}) > 1}
    unhoused = (several & versioned) - guard.constrained_packages()
    assert unhoused == set(guard.EXEMPT), "declared in several files, with a version, and in neither home nor list"


def _raised(line: str) -> str:
    """A line of the shared file with its floor or exact pin moved to 9999; the upper bound goes, or nothing fits."""
    return re.sub(r"^([A-Za-z0-9][\w.-]*(?:\[[^\]]*\])?)(==|>=)[^#\s;]+", r"\g<1>\g<2>9999", line)


def test_raising_versions_in_the_shared_file_alone_leaves_the_tree_consistent(guard, tmp_path, monkeypatch):
    """A bump is a change of one file: raise EVERY version there and nothing in the repository is left behind.

    The two packages that people install outside this repository state a range of their own, because they cannot read
    the shared file there. They are the only places that may ask to be raised with it.
    """
    source = (_ROOT / guard.CONSTRAINTS).read_text(encoding="utf-8").splitlines()
    raised = tmp_path / "shared.txt"
    raised.write_text("\n".join(map(_raised, source)) + "\n", encoding="utf-8")
    monkeypatch.setattr(guard, "CONSTRAINTS", raised)  # absolute, so ROOT / CONSTRAINTS is this file
    specs = guard.constraint_specs()
    assert "9999" in specs["openvino"] and all("9999" in spec for spec in specs.values()), specs
    pinned, files = guard.constrained_packages(), guard.requirement_files()
    left = guard.find_violations(guard._declarations(files), pinned)
    left += guard.unconstrained_bare_names(files, pinned)
    left += guard.installer_violations(guard.installer_files(), pinned)
    assert left == []
    behind = {line.split(":", 1)[0] for line in guard.manifest_violations(guard.manifest_files(), specs)}
    assert behind == {
        "libs/autobot-sdk-python/pyproject.toml",
        "autobot-infrastructure/shared/mcp/tools/knowledge-base-mcp/pyproject.toml",
    }


def _installs(guard, tmp_path: Path, name: str, body: str) -> list[str]:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return guard.installer_violations([path], {"planted-pkg"})


@pytest.mark.parametrize(
    ("name", "body"),
    [
        (
            "gate.yml",
            '        run: |\n          pip install -c x.txt \\\n            other "planted-pkg[extra]>=1.0"\n',
        ),
        ("action.yml", "          extra-packages: packaging planted_pkg==1.0\n"),
        ("setup.sh", "pip3 install planted-pkg~=1.0\n"),
        ("Dockerfile", "RUN python3 -m pip install --no-cache-dir 'planted-pkg<2'\n"),
        ("setup.sh", 'sudo -u someone "$DIR/venv/bin/pip" install --quiet planted-pkg==1.0\n'),
        ("setup.sh", '"${PIP}" install planted-pkg==1.0\n'),
        ("setup.sh", "python -m pip --quiet --timeout=9 install planted-pkg==1.0\n"),
        ("setup.sh", "pip3.14 install planted-pkg==1.0\n"),
        ("setup.sh", "pip install 'planted-pkg[extra] >= 1.0; python_version >= \"3.11\"'\n"),
        ("setup.sh", "pip install 'planted-pkg (>=1.0)'\n"),
    ],
    ids=[
        "workflow-continued",
        "action-input",
        "shell",
        "dockerfile",
        "quoted-path",
        "variable",
        "own-options",
        "numbered",
        "spaces",
        "parentheses",
    ],
)
def test_an_install_command_with_its_own_version_is_named(guard, tmp_path, name, body):
    found = _installs(guard, tmp_path, name, body)
    assert len(found) == 1 and "with a version of its own" in found[0], found


@pytest.mark.parametrize(
    "line",
    [
        "pip install -c constraints/shared.txt planted-pkg >/dev/null",
        "# pip install planted-pkg==1.0",
        "pip install other  # was planted-pkg==1.0",
        "pip install my-planted-pkg==1.0",
        "echo planted-pkg==1.0",
    ],
    ids=["bare", "comment", "trailing-comment", "another-name", "no-install"],
)
def test_an_install_command_without_one_is_clean(guard, tmp_path, line):
    assert _installs(guard, tmp_path, "setup.sh", line + "\n") == []


def test_the_guard_reads_the_real_install_commands(guard):
    files = {str(f) for f in guard.installer_files()}
    assert {".github/workflows/slm-migration-gate.yml", "docker/backend/Dockerfile"} <= files
    assert ".github/actions/setup-python-ci/action.yml" in files and any(f.endswith(".sh") for f in files)


def _ci_site(guard, path: str, raw: str) -> list[str]:
    decls = {"planted-pkg": [(Path(path), 1, raw, bool(guard._SPEC.match(raw)))]}
    found = guard.find_violations(decls, {"planted-pkg"})
    return [v for v in found if "stale EXEMPT" not in v and "stale DIRECT_URL_PINS" not in v]


_PLANES = ["requirements-ci/x.txt", "requirements-ci-test.txt", "autobot-backend/requirements.txt"]


@pytest.mark.parametrize("path", _PLANES)
@pytest.mark.parametrize("raw", ["planted-pkg==2.3.0", "planted-pkg>=2.0", "planted-pkg[extra]==2.3.0"])
def test_a_ci_plane_pin_that_meets_the_shared_constraint_is_still_named(guard, path, raw):
    """#21471: the CI plane once passed with a pin that satisfied the shared range, so a dependabot bump of
    constraints/shared.txt (the only file it edits) left the pin behind. Every plane now lists it bare."""
    found = _ci_site(guard, path, raw)
    assert any("re-pins a constrained package" in v for v in found), found


@pytest.mark.parametrize("path", ["requirements-ci/x.txt", "requirements-ci-test.txt"])
def test_a_bare_constrained_name_in_the_ci_plane_is_clean(guard, path):
    assert _ci_site(guard, path, "planted-pkg  # version from constraints/shared.txt") == []


@pytest.mark.parametrize(
    "line",
    [
        "planted-pkg (>=1.0)",
        "planted-pkg @ https://example.invalid/planted-pkg-1.0.tar.gz",
        "planted-pkg>=1.0; python_version<'3.12'",
    ],
    ids=["parenthesised", "direct-url", "versioned-with-marker"],
)
def test_a_versioned_requirement_in_any_spelling_counts_as_a_declaration_with_a_version(guard, tmp_path, line):
    found = _violations(guard, tmp_path, {"a.txt": line + "\n", "b.txt": "planted-pkg (>=2.0)\n"}, set())
    assert any("planted-pkg" in v and "absent from" in v for v in found), found


def test_a_bare_requirement_with_a_marker_stays_clean(guard, tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "EXEMPT", {})
    monkeypatch.setattr(guard, "DIRECT_URL_PINS", {})
    files = {"a.txt": "shared-pkg; python_version<'3.12'\n", "b.txt": "shared-pkg\n"}
    assert _violations(guard, tmp_path, files, {"shared-pkg"}) == []


def test_a_marked_pin_of_a_constrained_package_is_reported(guard, tmp_path):
    found = _violations(guard, tmp_path, {"a.txt": "planted-pkg>=1.0; python_version<'3.12'\n"}, {"planted-pkg"})
    assert any("re-pins a constrained package" in v for v in found), found


def test_two_parenthesised_specs_of_one_package_are_drift_not_silence(guard, tmp_path):
    found = _violations(guard, tmp_path, {"a.txt": "planted-pkg (>=1)\n", "b.txt": "planted-pkg (>=2)\n"}, set())
    assert found, "parenthesised specifiers were treated as bare"


def _manifest(guard, tmp_path: Path, name: str, body: str, specs: dict[str, str]) -> list[str]:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return guard.manifest_violations([path], specs)


@pytest.mark.parametrize(
    ("name", "body"),
    [
        ("pyproject.toml", 'dependencies = [\n    "planted-pkg>=1.0",\n]\n'),
        ("pyproject.toml", 'dev = ["planted-pkg[extra]>=1.0", "other>=1"]\n'),
        ("setup.py", '    install_requires=["planted-pkg>=1.0"],\n'),
    ],
    ids=["pyproject-dependencies", "pyproject-extras-inline", "setup-py"],
)
def test_a_manifest_restating_a_constrained_package_below_the_shared_floor_is_named(guard, tmp_path, name, body):
    found = _manifest(guard, tmp_path, name, body, {"planted-pkg": ">=2.0"})
    assert any("planted-pkg" in v and "restates a constrained package" in v for v in found), found


def test_a_manifest_floor_that_meets_the_shared_specifier_or_names_it_bare_is_clean(guard, tmp_path):
    body = 'dependencies = ["planted-pkg>=2.1", "other>=1"]\nextras = ["planted-pkg"]\n'
    assert _manifest(guard, tmp_path, "pyproject.toml", body, {"planted-pkg": ">=2.0"}) == []


def test_the_guard_reads_the_real_packaging_manifests(guard):
    cwd = Path.cwd()
    os.chdir(_ROOT)
    try:
        files = {str(f) for f in guard.manifest_files()}
    finally:
        os.chdir(cwd)
    assert "libs/autobot-sdk-python/pyproject.toml" in files
    assert "autobot-backend/code_analysis/setup.py" in files


def test_a_manifest_prerelease_floor_below_the_shared_floor_is_named(guard, tmp_path):
    """PEP 440: ``2.0rc1`` sits below ``>=2.0``, so a standalone manifest floored there is drift."""
    body = 'dev = ["planted-pkg>=2.0rc1"]\n'
    assert _manifest(guard, tmp_path, "pyproject.toml", body, {"planted-pkg": ">=2.0"})
    assert _manifest(guard, tmp_path, "pyproject.toml", 'dev = ["planted-pkg>=2.0"]\n', {"planted-pkg": ">=2.0"}) == []


def _unbound(guard, tmp_path: Path, body: str) -> list[str]:
    path = tmp_path / "requirements-ci-test.txt"
    path.write_text(body, encoding="utf-8")
    return guard.unconstrained_bare_names([path], {"planted-pkg"})


def test_a_bare_constrained_name_with_no_shared_include_is_named(guard, tmp_path):
    """#21471: requirements-ci-test.txt listed pytest-asyncio bare with no -c line, so its own installs floated."""
    found = _unbound(guard, tmp_path, "planted-pkg\nother-pkg\n")
    assert any("planted-pkg" in v and "no -c line" in v for v in found), found


@pytest.mark.parametrize(
    "include",
    ["-c constraints/shared.txt", "-c ../constraints/shared.txt  # why", "--constraint=constraints/shared.txt"],
)
def test_a_bare_constrained_name_under_a_shared_include_is_clean(guard, tmp_path, include):
    assert _unbound(guard, tmp_path, f"{include}\nplanted-pkg\n") == []


def test_a_file_with_no_constrained_bare_name_needs_no_include(guard, tmp_path):
    assert _unbound(guard, tmp_path, "other-pkg\nkombu==5.6.2\n") == []


_COMMENTED_INCLUDES = ["# -c constraints/shared.txt\nplanted-pkg\n", "planted-pkg  # -c constraints/shared.txt\n"]


@pytest.mark.parametrize("body", _COMMENTED_INCLUDES)
def test_a_commented_out_shared_include_does_not_count(guard, tmp_path, body):
    """Negative control: pip ignores a commented ``-c``, so the bare name still floats and must be named."""
    found = _unbound(guard, tmp_path, body)
    assert any("planted-pkg" in v and "no -c line" in v for v in found), found


@pytest.mark.parametrize("include", ["-c constraints/shared.txt.backup", "--constraint=../constraints/shared.txt.old"])
def test_an_include_of_a_file_merely_prefixed_shared_txt_does_not_count(guard, tmp_path, include):
    """Negative control: ``shared.txt.backup`` is another file, so its ``-c`` does not bind the bare name."""
    found = _unbound(guard, tmp_path, f"{include}\nplanted-pkg\n")
    assert any("planted-pkg" in v and "no -c line" in v for v in found), found


def test_the_scan_set_is_the_same_from_a_subdirectory(guard, monkeypatch, capsys):
    """#17404: enumeration is anchored to the repo root, not the invoking CWD."""
    monkeypatch.chdir(_ROOT)
    from_root = [str(f) for f in guard.requirement_files()], [str(f) for f in guard.manifest_files()]
    assert guard.main() == 0
    out_root = capsys.readouterr().out
    monkeypatch.chdir(_ROOT / "repo_tests")
    assert ([str(f) for f in guard.requirement_files()], [str(f) for f in guard.manifest_files()]) == from_root
    assert guard.main() == 0
    assert capsys.readouterr().out == out_root
    assert "requirements files examined" in out_root


def test_an_empty_scan_set_fails_instead_of_printing_ok(guard, monkeypatch, capsys):
    monkeypatch.setattr(guard, "requirement_files", lambda: [])
    assert guard.main() == 2
    captured = capsys.readouterr()
    assert "OK:" not in captured.out
    assert "no requirements files found" in captured.err


_URL = "gone-pkg @ git+https://example.invalid/org/gone-pkg@" + "a" * 40 + "\n"


def test_a_stale_direct_url_pin_is_an_error(guard, tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "DIRECT_URL_PINS", {"gone-pkg": "reason"})
    found = _violations(guard, tmp_path, {"a.txt": "gone-pkg>=1.0\n"}, {"gone-pkg"})
    assert any("stale DIRECT_URL_PINS" in v for v in found), found


def test_a_live_direct_url_pin_is_clean(guard, tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "EXEMPT", {})
    monkeypatch.setattr(guard, "DIRECT_URL_PINS", {"gone-pkg": "reason"})
    assert _violations(guard, tmp_path, {"a.txt": _URL}, {"gone-pkg"}) == []


def test_a_direct_url_that_differs_from_its_siblings_is_a_re_pin(guard, tmp_path, monkeypatch):
    """#23538 review: any ``git+https`` url was exempt, so one file could move to HEAD while the others kept the pin."""
    monkeypatch.setattr(guard, "EXEMPT", {})
    monkeypatch.setattr(guard, "DIRECT_URL_PINS", {"gone-pkg": "reason"})
    head = "gone-pkg @ git+https://example.invalid/org/gone-pkg@HEAD\n"
    found = _violations(guard, tmp_path, {"a.txt": _URL, "b.txt": head}, {"gone-pkg"})
    assert any("b.txt:1" in v and "re-pins" in v for v in found), found
    other = "gone-pkg @ git+https://example.invalid/org/gone-pkg@" + "b" * 40 + "\n"
    found = _violations(guard, tmp_path, {"a.txt": _URL, "c.txt": other}, {"gone-pkg"})
    assert any("a.txt:1" in v for v in found) and any("c.txt:1" in v for v in found), found  # two revisions
    assert _violations(guard, tmp_path, {"a.txt": _URL, "d.txt": _URL}, {"gone-pkg"}) == []  # contrast: identical


_WINDOWS = "autobot-npu-worker/resources/windows-npu-worker/requirements.txt"
_MARKED = 'planted-pkg==2.0; sys_platform != "win32"\n'


def _platform_case(guard, tmp_path, monkeypatch, shared: str, name: str, line: str) -> list[str]:
    """What the guard says of *line* in file *name*, with *shared* as the constraints file."""
    (tmp_path / "shared.txt").write_text(shared, encoding="utf-8")
    monkeypatch.setattr(guard, "CONSTRAINTS", tmp_path / "shared.txt")
    monkeypatch.setattr(guard, "PLATFORM_PINS", {(_WINDOWS, "planted-pkg"): "reason"})
    monkeypatch.setattr(guard, "EXEMPT", {})
    monkeypatch.setattr(guard, "DIRECT_URL_PINS", {})
    decls = {"planted-pkg": [(Path(name), 1, line, True)]}
    return guard.find_violations(decls, {"planted-pkg"}) + guard.stale_platform_pins(decls)


def test_a_recorded_platform_pin_is_permitted_beside_a_marked_shared_line(guard, tmp_path, monkeypatch):
    assert _platform_case(guard, tmp_path, monkeypatch, _MARKED, _WINDOWS, "planted-pkg==1.0  # why") == []


@pytest.mark.parametrize(
    "shared,name,line",
    [
        ("planted-pkg==2.0\n", _WINDOWS, "planted-pkg==1.0"),
        (_MARKED, "other/requirements.txt", "planted-pkg==1.0"),
        (_MARKED, _WINDOWS, "planted-pkg>=1.0"),
    ],
    ids=["shared-line-without-marker", "another-file", "a-floor-not-a-pin"],
)
def test_a_platform_pin_outside_its_record_is_named(guard, tmp_path, monkeypatch, shared, name, line):
    found = _platform_case(guard, tmp_path, monkeypatch, shared, name, line)
    assert any("re-pins a constrained package" in v for v in found), found
    assert any("stale PLATFORM_PINS" in v for v in found), found


def test_a_shared_line_that_leaves_windows_out_needs_a_recorded_pin(guard, tmp_path, monkeypatch):
    shared = _MARKED + _MARKED.replace("planted-pkg", "other-pkg")
    found = _platform_case(guard, tmp_path, monkeypatch, shared, _WINDOWS, "planted-pkg==1.0")
    assert len(found) == 1 and "other-pkg leaves out win32" in found[0], found
