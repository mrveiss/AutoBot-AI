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
ranges of the releases it admits come from ``_TOKENIZERS_BY_TRANSFORMERS``
(#24542: pip may pick any of them, as for the hub below). A
transformers bump therefore moves the guard with it; only a *new* transformers
series whose ``requires_dist`` changes needs a row added to that table.

The same rule holds ``huggingface-hub`` (#24497): the ai-stack and npu-worker
images asked for ``transformers>=5.26.0`` and ``huggingface-hub<2.0``, which
exclude each other. Its files are not listed here; every tracked requirements
file that names both packages is checked.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tools.lint._scan_helpers import tracked_paths

_REPO_ROOT = Path(__file__).resolve().parents[1]

# What transformers itself declares for `tokenizers`, by the lowest transformers
# release of each series. Source: PyPI release metadata, read at authoring time
# (#17838) with `curl -s https://pypi.org/pypi/transformers/<ver>/json |
# jq '.info.requires_dist'`:
#   5.2.0 .. 5.15.1  ->  tokenizers<=0.23.0,>=0.22.0
#   5.16.0 .. 5.27.1 ->  tokenizers<0.24.0,>=0.23.1   (5.16.0 is the first)
# The transformers VERSION is not stored here: `_transformers_specs` reads it
# from the guarded file. Add a row only when a newer transformers release
# changes its `tokenizers` requirement.
_TOKENIZERS_BY_TRANSFORMERS = (
    ((5, 2, 0), "<=0.23.0,>=0.22.0"),
    ((5, 16, 0), "<0.24.0,>=0.23.1"),
)
# The same for `huggingface-hub` (#24497), read from PyPI on 2027-01-01 over every
# 5.x release: a row starts at each release that changes the requirement.
_HUB_BY_TRANSFORMERS = (
    ((5, 0, 0), "<2.0,>=1.3.0"),
    ((5, 4, 0), "<2.0,>=1.5.0"),
    ((5, 18, 0), "<3.0,>=1.31.0"),
    ((5, 25, 0), "<3.0,>=2.4.0"),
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


_TOKENIZERS_LINE = re.compile(r"^[ \t]*tokenizers\s*(?P<spec>[^#\n]*)", re.M)
_SPEC = re.compile(r"(?P<op>>=|<=|==|<|>)\s*(?P<version>\d+(?:\.\d+)*)")


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def _parse_specs(text: str) -> list[tuple[str, tuple[int, ...]]]:
    return [(m.group("op"), _version(m.group("version"))) for m in _SPEC.finditer(text)]


def _requirement_specs(text: str, name: str) -> list[tuple[str, tuple[int, ...]]]:
    match = re.search(rf"^[ \t]*{name}\s*(?P<spec>[^#\n]*)", text, re.M)
    assert match, f"no {name} requirement found — this test names the wrong file"
    return _parse_specs(match.group("spec"))


def _specifiers(path: Path) -> list[tuple[str, tuple[int, ...]]]:
    return _requirement_specs(path.read_text(encoding="utf-8"), "tokenizers")


def _assert_verified(version: tuple[int, ...]) -> None:
    assert _admits([("<=", _VERIFIED_THROUGH)], version), (
        f"transformers {'.'.join(map(str, version))} is newer than the verified table — "
        "add its requires_dist row and bump _VERIFIED_THROUGH"
    )


def _transformers_specs(text: str) -> list[tuple[str, tuple[int, ...]]]:
    """Every transformers bound `text` states, short, exclusive, upper-only or indented."""
    lines = [match.group("spec") for match in _TRANSFORMERS_LINE.finditer(text)]
    assert not any("~=" in line for line in lines), "this guard cannot read `~=`: write the range as >= and <"
    return _parse_specs(",".join(lines))


def _ranges_pip_can_reach(specs, table) -> list[list[tuple[str, tuple[int, ...]]]]:
    """The range `table` declares for every transformers series `specs` admits: pip may pick any of them."""
    for op, version in specs:
        if op in (">=", "==", ">"):
            _assert_verified(version)
    ends = [[("<", start)] for start, _ in table[1:]] + [[]]
    rows = [
        _parse_specs(declared)
        for (start, declared), end in zip(table, ends)
        if _intersects(specs, [(">=", start), *end])
    ]
    assert rows, f"transformers{_render(specs)} admits no release in the requires_dist table — add its row"
    return rows


def _declared_by_transformers(text: str) -> list[list[tuple[str, tuple[int, ...]]]]:
    """The tokenizers ranges of the transformers releases `text` admits."""
    assert _TRANSFORMERS_LINE.search(text), "no transformers requirement found — this test names the wrong file"
    return _ranges_pip_can_reach(_transformers_specs(text), _TOKENIZERS_BY_TRANSFORMERS)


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
    """Whether some version satisfies both ranges: the lowest such is 0, a bound, or just above a bound."""
    bounds = [b for _, b in file_specs + tf_specs]
    above = [_pad(b, (0, 0, 0, 0))[0] + (1,) for b in bounds]
    return any(_admits(file_specs, v) and _admits(tf_specs, v) for v in [(0,), *bounds, *above])


def _floor_above_cap(file_specs, tf_specs) -> bool:
    """The #10331 / #10416 shape: a floor the transformers upper bound excludes."""
    floors = [b for op, b in file_specs if op in (">=", ">")]
    return any(not _admits([(op, b) for op, b in tf_specs if op in ("<", "<=")], f) for f in floors)


def _render(specs) -> str:
    return ",".join(f"{op}{'.'.join(map(str, b))}" for op, b in specs)


def _tokenizers_floor(specs) -> tuple[int, ...]:
    return max((b for op, b in specs if op in (">=", ">")), default=(0,))


def _tokenizers_is_excluded(file_specs, ranges) -> bool:
    return not any(_intersects(file_specs, declared) for declared in ranges)


def _floor_above_every_cap(file_specs, ranges) -> bool:
    return all(_floor_above_cap(file_specs, declared) for declared in ranges)


def _floor_below_every_floor(file_specs, ranges) -> bool:
    wanted = _tokenizers_floor(file_specs)
    return all(not _admits([(">=", _tokenizers_floor(declared))], wanted) for declared in ranges)


@pytest.mark.parametrize("relative", _REQUIREMENT_FILES)
def test_the_tokenizers_range_intersects_what_transformers_allows(relative):
    """The intersection must be non-empty, or pip cannot resolve anything.

    Checked by asking whether the declared range admits a version some admitted
    transformers release also admits — not by matching the specifier text, which is what let the
    same two values come back a second time under a different diff.
    """
    text = (_REPO_ROOT / relative).read_text(encoding="utf-8")
    specs = _requirement_specs(text, "tokenizers")
    assert specs, f"{relative}: tokenizers is declared with no version specifier at all"
    declared = _declared_by_transformers(text)

    assert not _tokenizers_is_excluded(specs, declared), (
        f"{relative}: tokenizers{_render(specs)} excludes every version transformers accepts "
        f"(transformers declares {[_render(r) for r in declared]}). "
        "pip will fail to resolve the whole file. See #10331."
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

    assert not _floor_above_every_cap(specs, declared), (
        f"{relative}: tokenizers{_render(specs)} has a floor above what transformers accepts "
        f"({[_render(r) for r in declared]}) — unsatisfiable (#10331, #10416)"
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

    assert not _floor_below_every_floor(specs, declared), (
        f"{relative}: tokenizers floor {_render([('>=', _tokenizers_floor(specs))])} is below what every "
        f"admitted transformers release requires ({[_render(r) for r in declared]})"
    )


_OLD_SERIES = "transformers==5.15.1\ntokenizers>=0.23.1,<0.24\n"
_NEW_SERIES = "transformers==5.16.1\ntokenizers>=0.23.1,<0.24\n"


def test_the_10331_shape_is_still_rejected_for_a_series_that_caps_at_0_23_0():
    """#17838: a floor above the cap fails where transformers caps at 0.23.0."""
    specs = _requirement_specs(_OLD_SERIES, "tokenizers")
    declared = _declared_by_transformers(_OLD_SERIES)

    assert _floor_above_every_cap(specs, declared)
    assert _tokenizers_is_excluded(specs, declared)


def test_the_same_floor_is_accepted_for_the_series_that_declares_it():
    specs = _requirement_specs(_NEW_SERIES, "tokenizers")
    declared = _declared_by_transformers(_NEW_SERIES)

    assert not _floor_above_every_cap(specs, declared)
    assert not _tokenizers_is_excluded(specs, declared)


def test_a_floor_above_the_verified_bound_fails_with_the_table_message():
    major, minor, patch = _VERIFIED_THROUGH
    above = f"transformers=={major}.{minor}.{patch + 1}\ntokenizers>=0.23.1,<0.24\n"

    with pytest.raises(AssertionError, match="newer than the verified table"):
        _declared_by_transformers(above)


def test_a_floor_at_the_verified_bound_passes():
    at_bound = "transformers==" + ".".join(map(str, _VERIFIED_THROUGH)) + "\ntokenizers>=0.23.1,<0.24\n"

    assert _declared_by_transformers(at_bound) == [_parse_specs("<0.24.0,>=0.23.1")]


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


_HUB_LINE = re.compile(r"^[ \t]*huggingface[-_.]hub(?![\w.-])(?:\[[^\]]*\])?(?P<spec>[^#;\n]*)", re.M | re.I)
_TRANSFORMERS_LINE = re.compile(r"^[ \t]*transformers(?![\w.-])(?:\[[^\]]*\])?(?P<spec>[^#;\n]*)", re.M | re.I)
_SHARED_INCLUDE_LINE = re.compile(r"^[ \t]*-c\s+\S*constraints/shared\.txt", re.M)


def _requirement_texts() -> dict[str, str]:
    """Every tracked requirements file outside the test fixtures, by repo-relative path."""
    patterns = (":(glob)**/requirements*.txt", ":(glob)**/requirements*/*.txt")
    paths = tracked_paths(_REPO_ROOT, *patterns, exclude=("repo_tests/*",))
    return {path: (_REPO_ROOT / path).read_text(encoding="utf-8") for path in paths}


def _hub_specs(text: str, shared: str) -> list[tuple[str, tuple[int, ...]]]:
    """The hub bounds pip applies to `text`: its own, and the shared constraint's when it includes that."""
    lines = [match.group("spec") for match in _HUB_LINE.finditer(text)]
    if _SHARED_INCLUDE_LINE.search(text):
        lines += [match.group("spec") for match in _HUB_LINE.finditer(shared)]
    assert not any("~=" in line for line in lines), "this guard cannot read `~=`: write the range as >= and <"
    return _parse_specs(",".join(lines))


def _hub_is_excluded(text: str, shared: str) -> bool:
    """Whether no hub version satisfies both the file and any transformers release it admits."""
    wanted = _hub_specs(text, shared)
    ranges = _ranges_pip_can_reach(_transformers_specs(text), _HUB_BY_TRANSFORMERS)
    return bool(wanted) and not any(_intersects(wanted, declared) for declared in ranges)


def _check_hub_ranges(texts: dict[str, str], shared: str) -> list[str]:
    """The files naming both packages whose ranges exclude each other; fails if no file names both."""
    both = {p: t for p, t in texts.items() if _HUB_LINE.search(t) and _TRANSFORMERS_LINE.search(t)}
    assert both, "no requirements file names both huggingface-hub and transformers — FIX THE SWEEP"
    return sorted(path for path, text in both.items() if _hub_is_excluded(text, shared))


def test_no_manifest_asks_for_a_hub_range_its_transformers_excludes():
    shared = (_REPO_ROOT / "constraints" / "shared.txt").read_text(encoding="utf-8")

    excluded = _check_hub_ranges(_requirement_texts(), shared)

    assert not excluded, (
        f"huggingface-hub and transformers exclude each other in {excluded}: "
        "pip installs nothing from such a file (#24497)"
    )


@pytest.mark.parametrize(
    "hub_line,shared,excluded",
    [
        ("huggingface-hub>=1.33.0,<2.0", "", True),  # the #24497 pair
        ("huggingface_hub>=2.6.0,<3.0", "", False),
        ("huggingface-hub>=3.0", "", True),
        ("huggingface-hub", "", False),
        ("-c ../constraints/shared.txt\nhuggingface-hub", "huggingface-hub<2.0\n", True),
    ],
)
def test_the_hub_rule_tells_an_excluding_range_from_an_admitted_one(hub_line, shared, excluded):
    texts = {"requirements.txt": f"transformers>=5.26.0\n{hub_line}\n"}

    assert _check_hub_ranges(texts, shared) == (["requirements.txt"] if excluded else [])


@pytest.mark.parametrize(
    "transformers_line,hub_line,excluded",
    [
        ("transformers==5.25", "huggingface-hub<2.0", True),  # short version: the 5.25 row, not 5.18
        ("transformers<5.18", "huggingface-hub>=2.4.0", True),  # upper bound only
        ("transformers<=5.18", "huggingface-hub>=2.4.0", False),
        ("transformers>=5.26.0", "huggingface-hub>2.4.0,<3.0", False),  # exclusive bounds
        ("transformers>=5.26.0", "huggingface-hub<2.4.0", True),
        ("transformers>5.3,<5.4", "huggingface-hub>1.3.0,<1.4", False),
        ("transformers>=5.4.0", "huggingface-hub>=2.4.0,<3.0", False),  # only a newer release satisfies it
        ("  transformers>=5.26.0", "    huggingface-hub<2.0", True),  # indented
    ],
)
def test_the_hub_rule_reads_every_way_a_range_can_be_written(transformers_line, hub_line, excluded):
    texts = {"requirements.txt": f"{transformers_line}\n{hub_line}\n"}

    assert _check_hub_ranges(texts, "") == (["requirements.txt"] if excluded else [])


def test_a_short_and_indented_requirement_takes_the_row_of_its_release():
    text = "  transformers==5.16\n  tokenizers>=0.23.1,<0.24\n"

    assert _requirement_specs(text, "tokenizers")
    assert _declared_by_transformers(text) == [_parse_specs("<0.24.0,>=0.23.1")]


@pytest.mark.parametrize(
    "transformers_line,tokenizers_line,excluded,above_cap,below_floor",
    [
        ("transformers==5.16", "tokenizers>=0.22.0,<=0.23.0", True, False, True),  # short version
        ("transformers<6", "tokenizers>=0.22.0,<=0.23.0", False, False, False),  # upper bound only
        ("transformers<5.16", "tokenizers>=0.23.1", True, True, False),
        ("transformers>5.16,<5.18", "tokenizers>=0.23.1,<0.24", False, False, False),  # exclusive bounds
        ("transformers>5.3,<5.4", "tokenizers>0.23.0", True, False, False),
        ("transformers>=5.4", "tokenizers>=0.23.1", False, False, False),  # only a newer release satisfies it
        ("  transformers<5.16", "    tokenizers>=0.23.1", True, True, False),  # indented
    ],
)
def test_the_tokenizers_rules_read_every_way_a_range_can_be_written(
    transformers_line, tokenizers_line, excluded, above_cap, below_floor
):
    text = f"{transformers_line}\n{tokenizers_line}\n"
    specs = _requirement_specs(text, "tokenizers")
    declared = _declared_by_transformers(text)

    assert _tokenizers_is_excluded(specs, declared) is excluded
    assert _floor_above_every_cap(specs, declared) is above_cap
    assert _floor_below_every_floor(specs, declared) is below_floor


def test_the_hub_rule_fails_when_it_examined_no_file():
    with pytest.raises(AssertionError, match="FIX THE SWEEP"):
        _check_hub_ranges({"requirements.txt": "transformers>=5.26.0\n"}, "")
