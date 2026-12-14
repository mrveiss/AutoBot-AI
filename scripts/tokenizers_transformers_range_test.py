# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A ``tokenizers`` floor above what ``transformers`` accepts is unresolvable.

``transformers`` caps ``tokenizers<=0.23.0``. A requirement of ``>=0.23.1``
therefore has an empty intersection with it, and pip cannot resolve the
environment at all — the install dies with "conflicting dependencies" and every
package in the file is left uninstalled.

This has now happened twice with the same two versions:

* #9424 set ``tokenizers>=0.23.1``.
* #10331 / #10332 diagnosed it and fixed the floor to ``>=0.22.0``, leaving a
  comment on the line that says in as many words that ``>=0.23.1`` is
  unsatisfiable.
* #10416 — a grouped dependency bump — raised the floor back to ``>=0.23.1``
  **two days later, keeping the comment**. The file has said "this value is
  unsatisfiable" directly above that value ever since, and the ai-stack and
  npu-worker installs have failed to resolve.

A comment is not a guard. The second regression was invisible because the
explanation of the bug survived the reintroduction of the bug, so the file read
as though it had been considered.

The rule below is deliberately about the *intersection*, not about a literal
string. The transformers version is never restated here (#17838): it is read
from each guarded file's own ``transformers`` requirement, and the tokenizers
range that version declares comes from ``_TOKENIZERS_BY_TRANSFORMERS``. A
transformers bump therefore moves the guard with it; only a *new* transformers
series whose ``requires_dist`` changes needs a row added to that table.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]

# What transformers itself declares for `tokenizers`, by the lowest transformers
# release of each series. Source: PyPI release metadata, read at authoring time
# (#17838) with `curl -s https://pypi.org/pypi/transformers/<ver>/json |
# jq '.info.requires_dist'`:
#   5.2.0 .. 5.15.1  ->  tokenizers<=0.23.0,>=0.22.0
#   5.16.0 .. 5.27.1 ->  tokenizers<0.24.0,>=0.23.1   (5.16.0 is the first)
# The transformers VERSION is not stored here: `_transformers_floor` reads it
# from the guarded file. Add a row only when a newer transformers release
# changes its `tokenizers` requirement.
_TOKENIZERS_BY_TRANSFORMERS = (
    ((5, 2, 0), "<=0.23.0,>=0.22.0"),
    ((5, 16, 0), "<0.24.0,>=0.23.1"),
)
# The highest transformers release whose `requires_dist` was checked (PyPI
# newest 5.x, re-read 2026-12-14: 5.27.1). A floor above it has no row, so the
# last row must not be assumed to apply.
_VERIFIED_THROUGH = (5, 27, 1)

_REQUIREMENT_FILES = (
    "autobot-infrastructure/shared/docker/ai-stack/requirements-ai.txt",
    "autobot-infrastructure/autobot-npu-worker/docker/requirements-npu.txt",
    # #14562: this one was excluded below as "an old, independent stack nothing
    # deploys", which was true of the deploy roles and irrelevant to the risk.
    # It pins `transformers>=4.36.0` with no cap, so pip resolves transformers
    # to 5.x and inherits the same tokenizers<=0.23.0 cap the two above face —
    # and the directory is now inside dependabot's reach, so a grouped bump can
    # move the pin. Guarded rather than exempted.
    "autobot-npu-worker/resources/windows-npu-worker/requirements.txt",
)

_SKIP_PARTS = {"venv", ".venv", "node_modules", ".worktrees", ".claude", "__pycache__"}


def _outside_excluded_dirs(path: Path, root: Path = _REPO_ROOT) -> bool:
    """True when no part of `path` RELATIVE to `root` is an excluded directory.

    Relative, never a substring of the absolute path (#15121): this repo runs
    from `.worktrees/<branch>/` checkouts, where an absolute match hits the repo
    root itself, skips every requirements file, and leaves the assertion below
    comparing an empty set against the expected one.
    """
    return not any(part in _SKIP_PARTS for part in path.relative_to(root).parts)


_TOKENIZERS_LINE = re.compile(r"^tokenizers\s*(?P<spec>[^#\n]*)", re.M)
_SPEC = re.compile(r"(?P<op>>=|<=|==|<|>)\s*(?P<version>\d+(?:\.\d+)*)")


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def _parse_specs(text: str) -> list[tuple[str, tuple[int, ...]]]:
    return [(m.group("op"), _version(m.group("version"))) for m in _SPEC.finditer(text)]


def _requirement_specs(text: str, name: str) -> list[tuple[str, tuple[int, ...]]]:
    match = re.search(rf"^{name}\s*(?P<spec>[^#\n]*)", text, re.M)
    assert match, f"no {name} requirement found — this test names the wrong file"
    return _parse_specs(match.group("spec"))


def _specifiers(path: Path) -> list[tuple[str, tuple[int, ...]]]:
    return _requirement_specs(path.read_text(encoding="utf-8"), "tokenizers")


def _transformers_floor(text: str) -> tuple[int, ...]:
    """The lowest transformers the file admits, read from its own requirement."""
    bounds = [v for op, v in _requirement_specs(text, "transformers") if op in (">=", "==", ">")]
    assert bounds, "the transformers requirement has no lower bound, so no tokenizers range can be derived"
    return max(bounds)


def _declared_by_transformers(text: str) -> list[tuple[str, tuple[int, ...]]]:
    """The tokenizers range transformers declares for the version `text` resolves to."""
    floor = _transformers_floor(text)
    rows = [spec for start, spec in _TOKENIZERS_BY_TRANSFORMERS if start <= floor]
    assert floor <= _VERIFIED_THROUGH, (
        f"transformers {'.'.join(map(str, floor))} is newer than the verified table — "
        "add its requires_dist row and bump _VERIFIED_THROUGH"
    )
    assert rows, f"transformers {floor} predates _TOKENIZERS_BY_TRANSFORMERS — add its requires_dist row"
    return _parse_specs(rows[-1])


def _pad(left: tuple[int, ...], right: tuple[int, ...]) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """Zero-pad two version tuples to equal length before comparing.

    Review finding: raw tuple comparison is not PEP 440. ``(0, 23, 0) <= (0, 23)``
    is False in Python while the two versions are *equal* to pip, so a future
    edit to ``tokenizers<=0.23`` — the same bound written with one component
    fewer — would fail this guard against a range that is actually fine.

    The failure direction is loud rather than silent, which is why it is a
    latent bug and not an escape. Fixed anyway: a guard that cries wolf on a
    correct change is one people learn to edit around.
    """
    width = max(len(left), len(right))
    return left + (0,) * (width - len(left)), right + (0,) * (width - len(right))


def _admits(specs: list[tuple[str, tuple[int, ...]]], version: tuple[int, ...]) -> bool:
    for op, raw_bound in specs:
        version, bound = _pad(version, raw_bound)
        if op == ">=" and not version >= bound:
            return False
        if op == ">" and not version > bound:
            return False
        if op == "<=" and not version <= bound:
            return False
        if op == "<" and not version < bound:
            return False
        if op == "==" and version != bound:
            return False
    return True


def _intersects(file_specs, tf_specs) -> bool:
    """Whether some version satisfies both ranges, tried at every inclusive bound."""
    inclusive = [b for op, b in file_specs + tf_specs if op in (">=", "<=", "==")]
    return any(_admits(file_specs, v) and _admits(tf_specs, v) for v in inclusive)


def _floor_above_cap(file_specs, tf_specs) -> bool:
    """The #10331 / #10416 shape: a floor the transformers upper bound excludes."""
    floors = [b for op, b in file_specs if op in (">=", ">")]
    return any(not _admits([(op, b) for op, b in tf_specs if op in ("<", "<=")], f) for f in floors)


def _render(specs) -> str:
    return ",".join(f"{op}{'.'.join(map(str, b))}" for op, b in specs)


@pytest.mark.parametrize("relative", _REQUIREMENT_FILES)
def test_the_tokenizers_range_intersects_what_transformers_allows(relative):
    """The intersection must be non-empty, or pip cannot resolve anything.

    Checked by asking whether the declared range admits a version transformers
    also admits — not by matching the specifier text, which is what let the
    same two values come back a second time under a different diff.
    """
    text = (_REPO_ROOT / relative).read_text(encoding="utf-8")
    specs = _requirement_specs(text, "tokenizers")
    assert specs, f"{relative}: tokenizers is declared with no version specifier at all"
    declared = _declared_by_transformers(text)

    assert _intersects(specs, declared), (
        f"{relative}: tokenizers{_render(specs)} excludes every version transformers accepts "
        f"(transformers declares tokenizers{_render(declared)}). pip will fail to resolve the whole file. See #10331."
    )


@pytest.mark.parametrize("relative", _REQUIREMENT_FILES)
def test_the_floor_does_not_exceed_the_cap(relative):
    """The specific shape both regressions took.

    Stated separately from the intersection rule because it is the one a
    dependency bump produces, and naming it makes the failure message point at
    the cause rather than at arithmetic.
    """
    text = (_REPO_ROOT / relative).read_text(encoding="utf-8")
    specs = _requirement_specs(text, "tokenizers")
    declared = _declared_by_transformers(text)

    assert not _floor_above_cap(specs, declared), (
        f"{relative}: tokenizers{_render(specs)} has a floor above what transformers accepts "
        f"(tokenizers{_render(declared)}) — unsatisfiable (#10331, #10416)"
    )


@pytest.mark.parametrize("relative", _REQUIREMENT_FILES)
def test_the_floor_is_not_below_what_transformers_requires(relative):
    """#17838: a range wider than transformers' own is a claim pip can never use.

    transformers >=5.16 needs ``tokenizers>=0.23.1``, so a ``>=0.22.2`` floor
    described a constraint that no longer applies while the old guard passed it.
    """
    text = (_REPO_ROOT / relative).read_text(encoding="utf-8")
    specs = _requirement_specs(text, "tokenizers")
    declared = _declared_by_transformers(text)
    tf_floor = max(b for op, b in declared if op in (">=", ">"))
    file_floor = max(b for op, b in specs if op in (">=", ">"))

    assert _pad(file_floor, tf_floor)[0] >= _pad(file_floor, tf_floor)[1], (
        f"{relative}: tokenizers floor {_render([('>=', file_floor)])} is below the "
        f"{_render([('>=', tf_floor)])} that transformers itself requires"
    )


_OLD_SERIES = "transformers==5.15.1\ntokenizers>=0.23.1,<0.24\n"
_NEW_SERIES = "transformers==5.16.1\ntokenizers>=0.23.1,<0.24\n"


def test_the_10331_shape_is_still_rejected_for_a_series_that_caps_at_0_23_0():
    """#17838: a floor above the cap fails where transformers caps at 0.23.0."""
    specs = _requirement_specs(_OLD_SERIES, "tokenizers")
    declared = _declared_by_transformers(_OLD_SERIES)

    assert _floor_above_cap(specs, declared)
    assert not _intersects(specs, declared)


def test_the_same_floor_is_accepted_for_the_series_that_declares_it():
    specs = _requirement_specs(_NEW_SERIES, "tokenizers")
    declared = _declared_by_transformers(_NEW_SERIES)

    assert not _floor_above_cap(specs, declared)
    assert _intersects(specs, declared)


def test_a_floor_above_the_verified_bound_fails_with_the_table_message():
    major, minor, patch = _VERIFIED_THROUGH
    above = f"transformers=={major}.{minor}.{patch + 1}\ntokenizers>=0.23.1,<0.24\n"

    with pytest.raises(AssertionError, match="newer than the verified table"):
        _declared_by_transformers(above)


def test_a_floor_at_the_verified_bound_passes():
    at_bound = "transformers==" + ".".join(map(str, _VERIFIED_THROUGH)) + "\ntokenizers>=0.23.1,<0.24\n"

    assert _declared_by_transformers(at_bound) == _parse_specs("<0.24.0,>=0.23.1")


def test_every_file_declaring_tokenizers_is_covered():
    """The parametrised rules are worth exactly what this list covers.

    A third requirements file picking up the same pin would otherwise be
    unguarded, which is how the npu-worker copy went unnoticed while only the
    ai-stack one was being discussed.
    """
    # Both manifest shapes, as in repo_tests/declared_distributions.py (#15518):
    # a requirements file is not always *named* `requirements*` — every
    # `requirements-ci/*.txt` is one, and a filename-only glob never sees them.
    candidates = set(_REPO_ROOT.rglob("requirements*.txt")) | set(_REPO_ROOT.rglob("requirements*/*.txt"))
    declaring = {
        str(p.relative_to(_REPO_ROOT))
        for p in sorted(candidates)
        if _outside_excluded_dirs(p) and _TOKENIZERS_LINE.search(p.read_text(encoding="utf-8", errors="replace"))
    }
    # No subtraction any more (#14562). The windows npu-worker resource file was
    # excluded here for being "an old, independent stack nothing deploys" — a
    # statement about deploy roles, not about whether the pin can go
    # unsatisfiable. It is in _REQUIREMENT_FILES now, so this set comparison is
    # a plain equality with nothing carved out of it.
    assert declaring, "the rglob matched no requirements file at all — FIX THE SWEEP, every rule above is vacuous"
    assert declaring == set(
        _REQUIREMENT_FILES
    ), f"unguarded tokenizers pins: {sorted(declaring - set(_REQUIREMENT_FILES))}"


@pytest.mark.parametrize(
    "spec,version,expected",
    [
        # Exactly two shapes are False without _pad and True with it, and both
        # are here: `<=` where the BOUND is shorter, and `>=` where the
        # VERSION is shorter. Review found the original set contained only the
        # first — the other two "must now be admitted" cases were already True
        # by accident of which side happened to be longer, so they documented
        # an equivalence rather than pinning the fix.
        ("<=0.23", (0, 23, 0), True),  # discriminates
        (">=0.23.0", (0, 23), True),  # discriminates
        # equivalences that hold with or without padding, kept as documentation
        (">=0.22", (0, 22, 0), True),
        ("<=0.23.0", (0, 23), True),
        # and the ones that must still be rejected
        ("<=0.23", (0, 23, 1), False),
        (">=0.23.1", (0, 23, 0), False),
        ("<0.24", (0, 24, 0), False),
    ],
)
def test_version_comparison_is_length_normalised(spec, version, expected):
    """``0.23`` and ``0.23.0`` are the same version to pip, not to a tuple.

    Without padding, ``(0, 23, 0) <= (0, 23)`` is False and this guard would
    reject ``tokenizers<=0.23`` — a range that is perfectly correct, written
    one component shorter. Loud rather than silent, but a guard that fails on
    a correct change is one people learn to route around.
    """
    specs = [(m.group("op"), _version(m.group("version"))) for m in _SPEC.finditer(spec)]

    assert _admits(specs, version) is expected


def test_a_checkout_under_worktrees_is_still_scanned(tmp_path):
    """#15121: the sweep must see a tree rooted inside `.worktrees/`."""
    root = tmp_path / ".worktrees" / "issue-9999"
    (root / "venv").mkdir(parents=True)

    assert _outside_excluded_dirs(root / "requirements.txt", root)
    assert not _outside_excluded_dirs(root / "venv" / "requirements.txt", root)
