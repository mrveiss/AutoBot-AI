#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Guard: shared dependency versions live in ONE place (#10524, #18060).

`constraints/shared.txt` is the single source of truth for libraries that must be
identical across all components (Ansible can co-locate roles on one host, so a
version split makes pip unsatisfiable and skews the numpy ABI on shared embeddings).

This guard fails if any component requirements file re-declares a *version* for a
library that the constraints file already pins. Components must reference the
constraint (``-c <rel>/constraints/shared.txt``) and list the package bare (``numpy``).

A package declared in two or more requirements files must also sit in the constraints file
(#18060), otherwise each file carries its own spec and they drift apart. EXEMPT lists the ones that cannot yet
share one range (none today); PLATFORM_PINS the exact pins one platform keeps.

The CI plane (requirements-ci/*, requirements-ci-test.txt) is held to the same rule (#21471): it lists a
constrained package bare and takes the version through its own ``-c`` line, and any file listing a constrained
package bare without that line is a violation (pip would take the newest release). An exact pin that merely
satisfied the shared specifier used to pass, so a dependabot bump of ``constraints/shared.txt`` (the only file
it edits) left the CI pin behind and turned ``constraint-drift`` and ``provision-packages`` red.

Packaging manifests (``pyproject.toml``, ``setup.py``) are read too (#18060): a quoted requirement for a
constrained package whose floor does not satisfy the shared specifier is a violation. A standalone
distribution (``libs/autobot-sdk-python``, ``knowledge-base-mcp``) may keep a declared range, because a user
installing it outside this repo cannot read ``constraints/shared.txt``; it must still not sit below the
shared floor. An in-repo app lists the package bare or reads the floor from the SSOT (``code_analysis/setup.py``
``_ssot_floor``).

A ``pip install`` command in a workflow, an action, a shell script or a Dockerfile, and an action's
``extra-packages`` input, must not state a version of a constrained package either (#18060): it lists the name bare
and passes ``-c constraints/shared.txt``.

Not covered (stated gaps): an install line whose bare name has no ``-c`` (many install into an environment that
already holds the package); a version or a package list kept in a shell variable;
packages on the lines after a folded ``run: >`` or a multi-line ``extra-packages:``; ``setup.cfg`` (none exists today);
a manifest requirement built by an f-string or other code (``setup.py`` ``_ssot_floor`` reads the SSOT itself, so
there is nothing to compare); ``[project.optional-dependencies]`` and ``dependencies`` are not told apart, both are
read; package names inside ansible ``pip: name:`` lists (``repo_tests/ansible_requirements_parity_test.py`` reads
those); version numbers in prose documents; and ``autobot_shared/pyproject.toml`` is additionally guarded by
``repo_tests/autobot_shared_restates_no_constrained_floor_20092_test.py``.

Runs from any directory: the scan is anchored to the repo root (``autobot_shared.paths.project_root``), so the
examined set never depends on the invoking CWD.

Usage: python3 scripts/check_constraint_drift.py
"""

import pathlib
import re
import sys

# scripts/ is not a Python package; put the repository root on the path so the canonical root
# resolver is importable when this runs as a bare script (same bootstrap as check_python_file_size.py).
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from autobot_shared.paths import project_root  # noqa: E402
from tools.lint._comment_syntax import code_lines  # noqa: E402
from tools.lint._scan_helpers import tracked_paths  # noqa: E402

ROOT = project_root()
# Repo-relative (it is printed in messages); every read goes through ROOT so the CWD never matters.
CONSTRAINTS = pathlib.Path("constraints/shared.txt")
# A requirement line carrying a version for some package: a specifier (also in the parenthesised form
# ``pkg (>=1)``) or a direct URL (``pkg @ https://...``), which pins a build just as a specifier does.
_SPEC = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*\(?\s*(===|==|>=|<=|~=|!=|>|<|@)")
_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(?:[=<>!~;(@]|$)")
# Test fixtures that merely match the `requirements*.txt` glob (package::reason lists, not manifests).
_EXCLUDE_TOP = ("repo_tests",)
# Packages declared in 2+ files that CANNOT share one pin yet. Each entry is a recorded conflict
# between planes; an entry leaves when the conflict is resolved, and a stale one is an error.
EXEMPT: dict[str, str] = {}
# (requirements file, package) that keeps an exact pin of its own, because one platform needs another release. It
# holds only while the shared line for the package carries ``sys_platform != "win32"``: without the marker pip
# would get two versions. An entry leaves with its reason, and a stale one is an error.
PLATFORM_PINS = {
    ("autobot-npu-worker/resources/windows-npu-worker/requirements.txt", "transformers"): (
        "the release vetted for the Windows NPU host (#15298); ends when the shared release is proven there (#19908)"
    ),
}
_NOT_FOR_WINDOWS = re.compile(r"""^([A-Za-z0-9][A-Za-z0-9._-]*)[^;#]*;\s*sys_platform\s*!=\s*["']win32["']""")
_EXACT_LINE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\s*==\s*[0-9][0-9A-Za-z.]*\s*(?:#.*)?$")
# Constrained packages whose requirement files carry a direct URL on purpose: pip rejects a direct URL in a
# ``-c`` constraints file, so the URL cannot live in constraints/shared.txt (which keeps the compatible range).
# Only ``pkg @ git+https://...@<full 40-hex commit>`` is allowed (an immutable revision, never a branch or HEAD), and
# every declaration of the package must carry the SAME url, so one file cannot move while the others keep the pin.
# An entry leaves when its release ships, a stale one is an error.
DIRECT_URL_PINS = {
    "pillow": "upstream fix commit for CVE-2026-137940 until the 13.1.0 release (#23594)",
}
_EXCLUDE_DIRS = ("node_modules", ".worktrees", ".git", "__pycache__", "venv", ".venv", "site-packages")
MANIFESTS = ("pyproject.toml", "setup.py")
# A quoted requirement carrying a version: ``"httpx>=0.27"``; the specifier runs to the closing quote.
_QUOTED_REQ = re.compile(
    r"""["']\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*((?:===|==|>=|~=|<=|!=|>|<)[^"';]*)["';]"""
)
# Files whose install commands are read, and what one looks like: the command, or the input of setup-python-ci.
_INSTALLERS = (".github/workflows/*.y*ml", ".github/actions/**/*.y*ml", "**/*.sh", "**/*Dockerfile*")
# ``pip`` may end a quoted path or a variable (``"$DIR/venv/bin/pip"``, ``$PIP``) and carry options of its own.
_INSTALL = re.compile(r"""(?<![a-zA-Z])(?i:pip)[\d.]*[}"']*(?:\s+-[-\w=./]+)*\s+install\b|\bextra-packages:\s""")
_INLINE_REQ = re.compile(
    r"(?<![\w./=-])([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?(\s*\(?\s*(?:===|==|>=|~=|<=|!=|>|<)\s*\d[\w.,<>=!*]*)"
)
_FLOOR = re.compile(r"(?:===|==|>=|~=)\s*([0-9][^\s,;]*)")


def _norm(name: str) -> str:
    """PEP 503 normalization so Numpy / numpy / NUMPY compare equal."""
    return re.sub(r"[-_.]+", "-", name).lower()


def constrained_packages() -> set[str]:
    """Package names that constraints/shared.txt pins a version for."""
    pkgs = set()
    for line in (ROOT / CONSTRAINTS).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        m = _SPEC.match(line)
        if m:
            pkgs.add(_norm(m.group(1)))
    return pkgs


def _scan(pattern: str) -> list[pathlib.Path]:
    """Repo-relative tracked paths matching *pattern* at any depth, from the git index (#17404).

    Reads the index, not the filesystem, so a worktree nested inside the checkout is never entered (#15955);
    ``tracked_paths`` anchors to ROOT (CWD-independent) and raises on a failed or empty enumeration.
    """
    return [pathlib.Path(p) for p in tracked_paths(ROOT, f":(glob)**/{pattern}")]


def requirement_files() -> list[pathlib.Path]:
    files = []
    seen = set()
    # `requirements*.txt` anywhere, plus every *.txt inside a `requirements*` directory
    # (e.g. requirements-ci/ai-ml.txt, which is a requirements file not named requirements*).
    for pattern in ("requirements*.txt", "requirements*/*.txt"):
        for p in _scan(pattern):
            if any(part in _EXCLUDE_DIRS for part in p.parts) or p.parts[0] in _EXCLUDE_TOP:
                continue
            if p == CONSTRAINTS or p in seen:
                continue
            seen.add(p)
            files.append(p)
    return sorted(files)


def manifest_files() -> list[pathlib.Path]:
    """Every ``pyproject.toml`` / ``setup.py`` outside vendored and generated trees."""
    found = []
    for name in MANIFESTS:
        found += [p for p in _scan(name) if not any(part in _EXCLUDE_DIRS for part in p.parts)]
    return sorted(found)


def manifest_violations(files: list[pathlib.Path], specs: dict[str, str]) -> list[str]:
    """Quoted requirements in packaging manifests whose floor is outside the shared specifier.

    Not covered: upper bounds are not compared (a looser cap passes); parenthesised and ``@ url``
    requirement spellings are not matched; the "declared in 2+ files but absent from shared.txt" rule
    applies to requirements files only, not to manifests.
    """
    out = []
    for f in files:
        for n, line in enumerate((ROOT / f).read_text(encoding="utf-8").splitlines(), 1):
            for m in _QUOTED_REQ.finditer(line):
                pkg, spec = _norm(m.group(1)), m.group(2).strip()
                floor = _FLOOR.search(spec)
                if pkg in specs and not (floor and _satisfies(floor.group(1), specs[pkg])):
                    out.append(f"{f}:{n}: '{m.group(1)}{spec}' restates a constrained package outside {CONSTRAINTS}")
    return out


def installer_files() -> list[pathlib.Path]:
    """Every tracked workflow, action, shell script and Dockerfile outside vendored trees."""
    found = {pathlib.Path(p) for pattern in _INSTALLERS for p in tracked_paths(ROOT, f":(glob){pattern}")}
    return sorted(p for p in found if not any(part in _EXCLUDE_DIRS for part in p.parts))


def installer_violations(files: list[pathlib.Path], pinned: set[str]) -> list[str]:
    """Install commands that state their own version of a constrained package (continued lines read as one)."""
    out = []
    for f in files:
        for line in code_lines(ROOT / f, strip_trailing=True, join_continuations=True):
            if _INSTALL.search(line.text):
                out += [
                    f"{f}:{line.lineno}: installs '{m.group(0)}', a constrained package, with a version of its own"
                    for m in _INLINE_REQ.finditer(line.text)
                    if _norm(m.group(1)) in pinned
                ]
    return out


def _declarations(files: list[pathlib.Path]) -> dict[str, list[tuple[pathlib.Path, int, str, bool]]]:
    """package -> [(file, line number, raw line, carries a version spec)]."""
    decls: dict[str, list[tuple[pathlib.Path, int, str, bool]]] = {}
    for f in files:
        for n, raw in enumerate((ROOT / f).read_text(encoding="utf-8").splitlines(), 1):
            line = raw.split("#", 1)[0].strip()
            if not line or line.startswith("-"):
                continue
            m = _NAME.match(line)
            if m:
                spec = bool(_SPEC.match(line.split(";", 1)[0]))
                decls.setdefault(_norm(m.group(1)), []).append((f, n, raw.strip(), spec))
    return decls


# A file's own constraints include: ``-c ../constraints/shared.txt`` (any relative depth, or ``--constraint=``).
# The path ends at ``shared.txt``: whitespace (incl. before a ``#`` comment) or end of line must follow, so
# ``shared.txt.backup`` is not the shared file. pip reads ``#`` as a comment only after whitespace.
_SHARED_INCLUDE = re.compile(r"^\s*(?:-c|--constraint)[\s=]+\S*constraints/shared\.txt(?=\s|$)", re.MULTILINE)


def unconstrained_bare_names(files: list[pathlib.Path], pinned: set[str]) -> list[str]:
    """Files listing a constrained package bare with no ``-c`` line to the shared file (#21471).

    A bare name is only safe because ``-c`` hands it the shared version; without that line pip takes the
    newest release. Each file must carry its own line so it also installs correctly on its own (one workflow
    installs ``requirements-ci/framework.txt`` alone). Not covered: a ``-c`` passed on the pip command line or
    inherited from a parent file's include also binds, but does not satisfy this rule; the include's path is
    matched by suffix, not resolved.
    """
    out = []
    for f in files:
        text = (ROOT / f).read_text(encoding="utf-8")
        if _SHARED_INCLUDE.search(text):
            continue
        sites = _declarations([f])
        bare = sorted(pkg for pkg in sites if pkg in pinned and not all(spec for *_, spec in sites[pkg]))
        if bare:
            out.append(f"{f}: lists {', '.join(bare)} bare with no -c line to {CONSTRAINTS}; pip takes the newest")
    return out


def _satisfies(version: str, spec: str) -> bool:
    """Does *version* meet the shared specifier? PEP 440 semantics: ``2.0rc1`` is below ``>=2.0``."""
    try:
        return SpecifierSet(spec).contains(Version(version), prereleases=True)
    except (InvalidSpecifier, InvalidVersion):
        return False


def constraint_specs() -> dict[str, str]:
    """Package -> its specifier text in constraints/shared.txt."""
    specs = {}
    for line in (ROOT / CONSTRAINTS).read_text(encoding="utf-8").splitlines():
        m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*((?:==|>=|<)[^#\s;]*)", line.strip())
        if m:
            specs[_norm(m.group(1))] = m.group(2)
    return specs


_DIRECT_URL = re.compile(r"^\s*[A-Za-z0-9][A-Za-z0-9._-]*\s*@\s*(git\+https://\S+@[0-9a-f]{40})\s*(?:#.*)?$")


def _direct_url(raw: str) -> str | None:
    """The url of a ``pkg @ git+https://...@<commit>`` requirement line (comment ignored), else None."""
    m = _DIRECT_URL.match(raw)
    return m.group(1) if m else None


def _is_permitted_direct_url(pkg: str, raw: str, sites: list) -> bool:
    """A pinned-commit direct url that every declaration of *pkg* repeats exactly."""
    url = _direct_url(raw)
    return pkg in DIRECT_URL_PINS and url is not None and {_direct_url(r) for _, _, r, _ in sites} == {url}


def _left_out_of_windows() -> set[str]:
    """Packages whose shared line says it does not apply on Windows."""
    lines = (ROOT / CONSTRAINTS).read_text(encoding="utf-8").splitlines()
    return {_norm(m.group(1)) for m in map(_NOT_FOR_WINDOWS.match, lines) if m}


def _is_platform_pin(pkg: str, f: pathlib.Path, raw: str) -> bool:
    """The recorded exact pin of a file for a platform the shared line leaves out."""
    if (f.as_posix(), pkg) not in PLATFORM_PINS or not _EXACT_LINE.match(raw):
        return False
    return pkg in _left_out_of_windows()


def stale_platform_pins(decls) -> list[str]:
    """PLATFORM_PINS entries with nothing left to permit, and shared lines that leave Windows out with no such entry.

    The second would give a Windows file that lists the name bare no version at all.
    """
    recorded = {pkg for _path, pkg in PLATFORM_PINS}
    unbound = [
        f"{CONSTRAINTS}: {pkg} leaves out win32 with no PLATFORM_PINS entry that pins it there"
        for pkg in sorted(_left_out_of_windows() - recorded)
    ]
    return unbound + [
        f"{path}: stale PLATFORM_PINS entry for {pkg} -- remove it"
        for path, pkg in sorted(PLATFORM_PINS)
        if not any(f.as_posix() == path and _is_platform_pin(pkg, f, raw) for f, _, raw, _ in decls.get(pkg, []))
    ]


def find_violations(decls, pinned: set[str]) -> list[str]:
    """Re-pins of a constrained package in ANY requirements file (the CI plane included, #21471), and
    multiply-declared packages outside the constraints."""
    out: list[str] = []
    for pkg, sites in sorted(decls.items()):
        if pkg in pinned:
            out += [
                f"{f}:{n}: '{raw}' re-pins a constrained package"
                for f, n, raw, spec in sites
                if spec and not (_is_permitted_direct_url(pkg, raw, sites) or _is_platform_pin(pkg, f, raw))
            ]
        elif pkg not in EXEMPT and len({f for f, *_ in sites}) >= 2 and any(s for *_, s in sites):
            where = ", ".join(sorted({str(f) for f, *_ in sites}))
            out.append(
                f"{pkg}: declared in {len({f for f, *_ in sites})} files ({where}) but absent from {CONSTRAINTS}"
            )
    for pkg in sorted(DIRECT_URL_PINS):
        if not any(_direct_url(raw) for _, _, raw, _ in decls.get(pkg, [])):
            out.append(f"{pkg}: stale DIRECT_URL_PINS entry -- no direct URL left; remove it")
    for pkg in sorted(EXEMPT):
        if pkg in pinned or len({f for f, *_ in decls.get(pkg, [])}) < 2:
            out.append(f"{pkg}: stale EXEMPT entry -- it no longer needs the exemption; remove it")
    return out


def _report(violations: list[str], files: list, pinned: set) -> int:
    """Print the drift report (or the OK line) and return the exit code."""
    if violations:
        print("Constraint drift — these versions belong ONLY in constraints/shared.txt:\n", file=sys.stderr)
        for v in violations:
            print(f"  {v}", file=sys.stderr)
        print(
            "\nFix: move the spec into constraints/shared.txt, list the package bare in each file, and add\n"
            "    -c <relative-path>/constraints/shared.txt\n",
            file=sys.stderr,
        )
        return 1
    print(
        f"OK: no constraint drift. {len(files)} requirements files examined; "
        f"{len(pinned)} packages guarded; {len(EXEMPT)} exempt."
    )
    return 0


def _preflight() -> int:
    """Return 2 when the constraints file or the requirements set is unusable, else 0."""
    if not (ROOT / CONSTRAINTS).exists():
        print(f"ERROR: {CONSTRAINTS} not found under the repo root.", file=sys.stderr)
        return 2
    if not constrained_packages():
        print(f"ERROR: {CONSTRAINTS} pins no packages — nothing to guard.", file=sys.stderr)
        return 2
    if not requirement_files():
        print("ERROR: no requirements files found under the repo root -- refusing to pass.", file=sys.stderr)
        return 2
    return 0


def main() -> int:
    code = _preflight()
    if code:
        return code
    pinned = constrained_packages()
    specs = constraint_specs()
    files = requirement_files()
    decls = _declarations(files)
    violations = find_violations(decls, pinned) + stale_platform_pins(decls)
    violations += unconstrained_bare_names(files, pinned)
    violations += manifest_violations(manifest_files(), specs)
    violations += installer_violations(installer_files(), pinned)
    return _report(violations, files, pinned)


if __name__ == "__main__":
    sys.exit(main())
