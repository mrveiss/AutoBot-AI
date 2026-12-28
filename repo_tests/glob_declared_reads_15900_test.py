# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Glob-declared guard inputs, which the concrete-literal checker cannot see (#15900).

`python_filter_covers_its_guards_test.py` records a guard's input only when that
input resolves to a **concrete file**::

    if not (_REPO_ROOT / candidate).is_file():
        return  # a prefix or a glob, not a file this guard reads

So a guard declaring ``".github/workflows/*.yml"`` contributes nothing. Its
dependency is real; its detection is not — and the checker's green therefore
means "no guard reads an uncovered file *by concrete literal*" while its name
claims the general property.

**Why this is a separate record rather than an expansion of that one.** #15900
costed the obvious fix: teaching `_record` to expand globs turns 27 uncovered
entries into roughly 86, because `.github/workflows/` alone holds 64 files.
`MAX_UNCOVERED_READS` only ever goes down, so expansion forces either a 59-entry
cap raise or widening the filter to `.github/workflows/**` — twelve shards on
almost every pull request. That is a CI-spend decision, and it was being made by
an accident of implementation rather than deliberately.

Recording the **declarations** costs none of that. There are 14 of them across 5
guards, against 59+ expansions, and they are the thing a reader needs: *which
guard depends on which tree*. An undetectable dependency and an absent one are
indistinguishable, and this makes them distinguishable without spending a shard.

The population is **discovered** — every quoted repo-relative string containing
`*` — not a list of the four the issue named. That is how the fifth was found:
`scripts/lib/*.sh` is a real uncovered dependency of
`comment_line_number_citations_test.py` that #15900 does not mention.
"""

from __future__ import annotations

import ast
import collections
import re
from pathlib import Path
from typing import Iterator, cast

import pytest

#: The record this guard enforces. It lives in its own module because this file
#: reached the 600-line ceiling (#5060); the split is along data/assertions
#: rather than at an arbitrary line, and appends now land in a small data file
#: instead of colliding inside a long test.
from repo_tests._glob_built_patterns import built_patterns
from repo_tests._glob_declared_uncovered import (
    EXPLICIT_GLOB_DECLARATIONS,
    GLOB_DECLARED_UNCOVERED,
    GLOB_RUN_BY_A_DEDICATED_WORKFLOW,
)
from repo_tests._glob_temp_roots import temp_dir_glob_patterns

from tools.lint import _parse_cache as parse_cache

#: The two modules whose own text must never enter the scanned population: this
#: guard and the record it imports. Both hold quoted glob strings that are the
#: RECORD rather than a read of the tree, so scanning either rediscovers every
#: entry from itself -- and `test_the_record_only_shrinks` could then never
#: fire, because an entry stays "declared" after its dependent guard stops
#: declaring it. A record that reads itself cannot go stale, which is the same
#: as not being checked.
#:
#: The record was part of this file until the 600-line ceiling forced the split
#: (#5060); it needed adding here the moment it became a second file, and the
#: guard caught that on the first run rather than letting the record quietly
#: become unfalsifiable.
_SELF_AND_ITS_RECORD = frozenset(
    {
        Path(__file__).name,
        "_glob_declared_uncovered.py",
        "glob_declared_detector_15900_test.py",
        "glob_declared_dedicated_workflow_19353_test.py",
    }
)
from repo_tests._paths import repo_root
from repo_tests.python_filter_covers_its_guards_test import _filter_patterns, _is_covered

from tools.lint._scan_helpers import tracked_paths

REPO_ROOT = repo_root()

#: A repo-relative path mentioned in a guard, containing a glob. Anchored on a
#: quote for the same reason the sibling checker is: an unquoted match picks up
#: prose and import paths, which are not reads of the tree.
#: The inner class deliberately omits `/`: with it, a separator could be matched
#: either by the literal `/` or inside the class, and the two alternatives
#: multiply. CodeQL measured it as exponential and it is — `"` followed by N
#: repetitions of `*/` took 0.13 ms at N=12 and 573 ms at N=24. Removing the
#: ambiguity makes it linear (0.002 ms at N=30) and matches identically on every
#: real declaration.
_QUOTED_GLOB = re.compile(r"""["']([A-Za-z0-9_.*?\[\]-]+(?:/[A-Za-z0-9_.*?\[\]-]+)*)["']""")


def _is_path_like(candidate: str) -> bool:
    """Whether *candidate* is a repo-relative glob rather than Python syntax.

    Requiring a slash AND `*` missed `"*.toml"`, `"config/?.yml"` and
    `"config/[ab].yml"` (#15994 review). But accepting `?` and `[` naively is
    unusable: brackets are subscripts and type annotations, and a widened regex
    reported `list[Path]`, `os.environ[`, `[Unit]`, `string[]` and
    `github-actions[bot]` as guard dependencies — 44 "uncovered" entries of
    which most were Python source.

    So: a slash means the first segment must be a real directory; without one,
    the string must look like a suffix glob (`*.yml`, `?.min.js`). A bracket
    class is accepted only inside a path that already has a slash.
    """
    if not any(ch in candidate for ch in "*?[") or not _PATHSPEC.fullmatch(candidate):
        return False
    if "[" in candidate and "/" not in candidate and not _SUFFIX_GLOB.match(candidate):
        return False
    if "/" in candidate:
        # `..` and `.` are not repo-relative (#15998 review). `"../*.py"` passed
        # because `REPO_ROOT / ".."` IS a directory — the check answered "does
        # this resolve to something" when the question was "is this a path
        # inside this repository". A traversal component is checked BEFORE the
        # directory test, because the directory test cannot distinguish them.
        #
        # A LEADING slash is the same defect with an empty first segment:
        # `"/actions/runs?"` split to `""`, and `REPO_ROOT / ""` is the root, so
        # `.is_dir()` said yes and URL fragments entered the population.
        head = candidate.split("/", 1)[0]
        if head in ("", ".", ".."):
            return False
        if any(part in {".", ".."} for part in candidate.split("/")):
            return False
        return (REPO_ROOT / head).is_dir()
    return bool(_SUFFIX_GLOB.match(candidate) or _NAMED_GLOB.match(candidate))


#: The characters a pathspec is made of, and at most one path component's length (#18800). Prose
#: with a `*` and a `/` (an error message naming `autobot-*` and `--color-error/-success`) otherwise
#: reached `Path.is_dir()`, which raises ENAMETOOLONG on Python 3.12 and earlier (ENAMETOOLONG is not in
#: pathlib's ignored errnos) and silently says no on 3.14 (`pathlib/_os.py` stats with ignore_errors=True).
_PATHSPEC = re.compile(r"[A-Za-z0-9_.*?\[\]/-]{1,255}")

#: `*.yml`, `?.min.js`, `*requirements*.txt` — a leading glob and a dotted suffix.
_SUFFIX_GLOB = re.compile(r"^[*?][A-Za-z0-9_.*-]*[.][A-Za-z0-9]+$")

#: `*Dockerfile*`, `Dockerfile*`, `*Containerfile`, `Makefile.*` (#19575). A glob over a well-known
#: extensionless file name has no dotted suffix, so `_SUFFIX_GLOB` cannot see it. The name is a
#: whitelist rather than "any word": a dotless shape alone would accept prose such as `note*`, and
#: a bare `*` is every file, not a declared read. One optional leading wildcard, then a fixed name,
#: then one character class: no alternation can re-split the input, so matching stays linear (#15998).
_NAMED_GLOB = re.compile(r"^[*?]?(?:Dockerfile|Containerfile|Makefile|Jenkinsfile)[A-Za-z0-9_.*?-]*$")


#: Floor on guards PARSED, not on declarations found. A findings floor is
#: satisfied by finding nothing, which is also what a collapsed sweep reports.
_MIN_GUARDS_PARSED = 180


def glob_declarations_in(source: str) -> set[str]:
    """Repo-relative glob declarations mentioned in *source*, literal or built (#19353)."""
    # Parsed, not grepped (#15998 review). A regex over raw source counts a glob
    # mentioned INSIDE a string literal — `source = 'for p in ROOT.rglob("*.sh")'`
    # is test data, not a read of the tree — and counts one mentioned in prose.
    # That is exactly the blindness #16011 enumerates, in the guard that found it.
    #
    # A declaration is a string CONSTANT that IS the path, so the whole value is
    # tested rather than a substring of it. A constant containing a newline or a
    # quote is source-as-data or prose, never a pathspec.
    try:
        tree = parse_cache.parse(source)
    except SyntaxError:
        return set()
    found = set()
    temp_walks = temp_dir_glob_patterns(tree)
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)) or id(node) in temp_walks:
            continue
        value = node.value
        if "\n" in value or '"' in value or "'" in value:
            continue
        if _is_path_like(value):
            found.add(value)
    for node, values in built_patterns(cast(ast.Module, tree)):
        if id(node) not in temp_walks:
            found.update(value for value in values or () if _is_path_like(value))
    return found


def unresolved_patterns_in(source: str) -> set[str]:
    """The built patterns in *source* that cannot be read, as expressions (#19353).

    A second identical expression is its own site, spelled ``<expression> #2``, so it needs its own declaration.
    """
    try:
        tree = parse_cache.parse(source)
    except SyntaxError:
        return set()
    temp_walks = temp_dir_glob_patterns(tree)
    built = built_patterns(cast(ast.Module, tree))
    texts = [ast.unparse(node) for node, values in built if values is None and id(node) not in temp_walks]
    seen: collections.Counter[str] = collections.Counter()
    sites = set()
    for text in texts:
        seen[text] += 1
        sites.add(text if seen[text] == 1 else f"{text} #{seen[text]}")
    return sites


def _scanned_guards() -> Iterator[tuple[str, str]]:
    """``(path, source)`` of every file whose declarations are swept."""
    for rel in tracked_paths(REPO_ROOT, "repo_tests/*.py"):
        # Excluded for the opposite reason to #15990's census: there the guard
        # counted invocations, so skipping itself hid a real bypass. Here the
        # record's own KEYS are quoted globs -- see `_SELF_AND_ITS_RECORD`.
        if Path(rel).name in _SELF_AND_ITS_RECORD:
            continue
        try:
            yield rel, (REPO_ROOT / rel).read_text(encoding="utf-8")
        except OSError:
            continue


def _probe_path(glob: str) -> str:
    """A concrete path the *glob* would match, for the filter's own matcher."""
    # A leading `**/` matches zero directories; a mid-path one must probe a real subdirectory, or
    # `docs/**/*.md` probes `docs/x.md` and is wrongly "covered" by a top-level `docs/*.md` (#17930).
    head, sep, rest = glob.partition("**/")
    probe = head + sep.replace("**/", "" if not head else "sub/") + rest
    return probe.replace("**", "x").replace("*", "x")


def _declared() -> tuple[dict[str, set[str]], int]:
    """Every glob declaration in `repo_tests`, and the number of guards parsed."""
    declarations: dict[str, set[str]] = {}
    parsed = 0
    for rel, source in _scanned_guards():
        parsed += 1
        for glob in glob_declarations_in(source):
            declarations.setdefault(glob, set()).add(rel)
    for (rel, _expression), globs in EXPLICIT_GLOB_DECLARATIONS.items():
        for glob in globs:
            declarations.setdefault(glob, set()).add(rel)
    return declarations, parsed


def test_every_unreadable_built_pattern_is_declared_by_hand() -> None:
    """Fails loudly instead of passing silently (#19353); and a declaration whose expression is gone fails too."""
    unresolved = {(rel, text) for rel, source in _scanned_guards() for text in unresolved_patterns_in(source)}
    missing = sorted(unresolved - set(EXPLICIT_GLOB_DECLARATIONS))
    assert not missing, (
        "these built patterns cannot be read, so what they reach is unknown. Build them from literals, or add "
        f"the globs they stand for to EXPLICIT_GLOB_DECLARATIONS: {missing}"
    )
    stale = sorted(set(EXPLICIT_GLOB_DECLARATIONS) - unresolved)
    assert not stale, f"EXPLICIT_GLOB_DECLARATIONS entries with no such unreadable pattern; delete them: {stale}"


def test_every_uncovered_glob_declaration_is_recorded() -> None:
    """A glob into a tree the filter misses must be written down, not silent."""
    declarations, parsed = _declared()
    assert parsed >= _MIN_GUARDS_PARSED, (
        f"the sweep parsed {parsed} guards, below the floor of {_MIN_GUARDS_PARSED} — "
        "a shrunken population reports 'no uncovered globs' for the same reason a covered tree does"
    )
    patterns = _filter_patterns()
    uncovered = {g for g in declarations if not _is_covered(_probe_path(g), patterns)}

    # Two records, and the difference matters: `GLOB_DECLARED_UNCOVERED` is accepted DEBT,
    # `GLOB_RUN_BY_A_DEDICATED_WORKFLOW` is coverage by the other route this guard's own rule
    # names -- "a cheaper route runs that guard on its own trigger". Membership of the second
    # is worth something only because `test_a_dedicated_workflow_entry_really_runs_that_guard`
    # in `glob_declared_dedicated_workflow_19353_test.py` verifies the named workflow fires on that
    # tree AND invokes the guard; without that check it would be an exemption, which the record's own
    # header forbids.
    unrecorded = sorted(uncovered - set(GLOB_DECLARED_UNCOVERED) - set(GLOB_RUN_BY_A_DEDICATED_WORKFLOW))
    assert not unrecorded, (
        "these guards declare a glob into a tree the python filter does not cover, and the "
        "dependency is recorded nowhere — so the guard silently does not run when that tree "
        "changes (#15900):\n  " + "\n  ".join(f"{g}  <- {', '.join(sorted(declarations[g]))}" for g in unrecorded)
    )


def test_the_record_only_shrinks() -> None:
    """A resolved entry must be deleted, so the record cannot rot into a wish list."""
    declarations, _ = _declared()
    patterns = _filter_patterns()
    uncovered = {g for g in declarations if not _is_covered(_probe_path(g), patterns)}

    stale = sorted(set(GLOB_DECLARED_UNCOVERED) - uncovered)
    assert not stale, (
        "these entries are no longer uncovered — the filter reaches them now, or the guard "
        "stopped declaring them. Delete them from GLOB_DECLARED_UNCOVERED:\n  " + "\n  ".join(stale)
    )


def test_the_record_names_exactly_the_guards_that_declare_each_glob() -> None:
    """Bidirectional, because a name that is merely plausible is not evidence.

    The first version asserted only that the reason string contained
    `_test.py`, so an entry could name an unrelated guard and pass (#15994
    review) — a record that is wrong in a way nothing detects is worse than one
    that is absent, because a maintainer deciding how to cover the dependency
    trusts it.

    Guards are structured data now, and both directions are checked: every guard
    discovered for a glob must be recorded, and every recorded guard must still
    declare it. A glob's guards may be split between the two records (#19353),
    so the two are read together and may not share a guard.
    """
    declarations, _ = _declared()
    for glob in sorted(set(GLOB_DECLARED_UNCOVERED) | set(GLOB_RUN_BY_A_DEDICATED_WORKFLOW)):
        owed = GLOB_DECLARED_UNCOVERED.get(glob, (set(), ""))[0]
        run = GLOB_RUN_BY_A_DEDICATED_WORKFLOW.get(glob, (set(), "", ""))[0]
        discovered = declarations.get(glob, set())
        assert discovered, f"{glob}: recorded, but no guard declares it any more — delete the entry"
        assert not owed & run, f"{glob}: in both records, so one of them is wrong: {sorted(owed & run)}"
        assert owed | run == discovered, (
            f"{glob}: the records name {sorted(owed | run)} but the guards declaring it are "
            f"{sorted(discovered)}. Recorded-but-not-declaring: {sorted((owed | run) - discovered)}; "
            f"declaring-but-not-recorded: {sorted(discovered - owed - run)}"
        )


def test_every_record_entry_carries_a_reason() -> None:
    """A reason recording only that a decision happened is not a reason."""
    for glob, (_guards, reason) in GLOB_DECLARED_UNCOVERED.items():
        assert len(reason) > 25, f"{glob}: reason too thin to act on — {reason!r}"


def test_the_detector_reports_a_glob_declaration() -> None:
    """Positive control: the shape this guard exists to see."""
    assert glob_declarations_in('paths = (".github/workflows/*.yml",)') == {".github/workflows/*.yml"}


@pytest.mark.parametrize(
    "source",
    [
        'x = "a concrete/file.yml"',
        'x = "not_a_path"',
        'x = "no-such-tree-here/*.yml"',
    ],
    ids=["concrete-file", "bare-word", "unknown-tree"],
)
def test_the_detector_ignores_what_is_not_a_glob_into_this_tree(source: str) -> None:
    """The contrasts. Without them, "detect globs" is satisfied by reporting every string.

    A concrete literal is the SIBLING checker's job and must not be duplicated
    here; a bare word is not a path; a path into a directory this repository does
    not have is prose, not a read.
    """
    assert glob_declarations_in(source) == set()


def test_the_record_cannot_rediscover_itself() -> None:
    """This module is outside its own sweep, so its keys are not declarations.

    Without the exclusion, every entry stays discovered forever — the record
    reads its own keys back and `test_the_record_only_shrinks` can never fire.
    A record that cannot go stale is not being checked.
    """
    declarations, _ = _declared()
    own = {g for g, guards in declarations.items() if any(Path(x).name in _SELF_AND_ITS_RECORD for x in guards)}
    assert not own, f"this module's own strings entered the population: {sorted(own)}"


@pytest.mark.parametrize(
    "source",
    ['x = "../*.py"', 'x = "./*.py"', 'x = "scripts/../../*.py"'],
    ids=["parent", "current", "traversal-after-a-real-dir"],
)
def test_the_detector_rejects_paths_that_leave_the_repository(source: str) -> None:
    """`REPO_ROOT / ".."` is a directory, so the `is_dir()` test accepted it (#15998).

    The check answered "does this resolve to something" when the question was
    "is this a path inside this repository" — and the third case shows why the
    component scan cannot be limited to the first segment.
    """
    assert glob_declarations_in(source) == set()


def test_a_glob_inside_a_string_literal_is_not_a_declaration() -> None:
    """Test data is not a read of the tree (#15998 review).

    `repo_root_walks_use_git_15955_test.py` builds fixtures like
    `source = 'for p in ROOT.rglob("*.sh"): pass'`. A regex over raw source
    counted that `"*.sh"` as a declaration and demanded a record entry for a
    dependency that does not exist — which the record's own header forbids
    satisfying by adding one.

    This is #16011's blindness in the guard that enumerates it, and the fix is
    the same: parse, do not grep.
    """
    source = "fixture = 'for p in ROOT.rglob(\"*.sh\"):\\n    pass\\n'\n"
    assert glob_declarations_in(source) == set()


def test_a_glob_in_prose_is_not_a_declaration() -> None:
    """A docstring naming a pattern is documentation, not a dependency."""
    source = '"""This guard sweeps .github/workflows/*.yml and scripts/lib/*.sh."""\n'
    assert glob_declarations_in(source) == set()


def test_a_real_declaration_beside_a_string_fixture_is_still_found() -> None:
    """The contrast. Without it, "ignore strings" is satisfied by ignoring everything.

    A file may hold both — a fixture mentioning a glob and a real pathspec
    argument — and only the second is a read of the tree.
    """
    source = 'fixture = \'ROOT.rglob("*.sh")\'\nnames = tracked_paths(ROOT, "*.j2")\n'
    assert glob_declarations_in(source) == {"*.j2"}


@pytest.mark.parametrize(
    "source",
    ['x = "/actions/runs?"', 'x = "/pulls?"', 'x = "/*.py"'],
    ids=["url-fragment", "url-fragment-2", "leading-slash"],
)
def test_an_absolute_or_url_fragment_is_not_a_declaration(source: str) -> None:
    """A leading slash split to an EMPTY first segment, and `REPO_ROOT / ""` is the root.

    So `.is_dir()` said yes and URL fragments entered the population — the same
    shape as `".."` resolving to the parent, one character shorter.
    """
    assert glob_declarations_in(source) == set()


def test_a_glob_walked_from_a_temporary_directory_is_not_a_declaration() -> None:
    """A tree the test built under `tmp_path` is not the repository, directly or through a local alias."""
    direct = 'def test_x(tmp_path):\n    assert not list(tmp_path.rglob("*.yaml"))\n'
    aliased = (
        'def test_x(tmp_path):\n    repo = tmp_path / "checkout"\n    sub = repo / "config"\n'
        '    assert not list(sub.glob("*.sh"))\n'
    )
    assert glob_declarations_in(direct) == set()
    assert glob_declarations_in(aliased) == set()


def test_a_parents_index_of_zero_or_one_stays_temp_rooted() -> None:
    """The only subscripts followed are `parents[0]` and `parents[1]` (#22684 review N4)."""
    for index in ("0", "1"):
        source = f'def test_x(tmp_path):\n    tmp_path.parents[{index}].rglob("*.yaml")\n'
        assert glob_declarations_in(source) == set(), index


def test_a_repo_glob_beside_a_temporary_directory_is_still_a_declaration() -> None:
    """The contrast: taking `tmp_path` does not excuse a walk rooted at the repository."""
    source = (
        'def test_x(tmp_path):\n    work = tmp_path / "w"\n    found = list(REPO_ROOT.rglob("*.yaml"))\n'
        '    assert not list(work.rglob("*.sh"))\n'
    )
    assert glob_declarations_in(source) == {"*.yaml"}


@pytest.mark.parametrize(
    ("label", "source"),
    [
        (
            "a reassigned alias",
            'def test_x(tmp_path):\n    r = tmp_path / "a"\n    r = REPO_ROOT\n    r.rglob("*.yaml")\n',
        ),
        (
            "a loop variable",
            'def test_x(tmp_path):\n    r = tmp_path / "a"\n    for r in ROOTS:\n        r.rglob("*.yaml")\n',
        ),
        (
            "a with target",
            'def test_x(tmp_path):\n    r = tmp_path / "a"\n    with ctx() as r:\n        r.rglob("*.yaml")\n',
        ),
        (
            "a nested function's own parameter",
            'def test_x(tmp_path):\n    r = tmp_path / "a"\n    def g(r):\n        r.rglob("*.yaml")\n',
        ),
        (
            "a fixture name that is not a parameter",
            'def test_x():\n    tmp_path = REPO_ROOT\n    tmp_path.rglob("*.yaml")\n',
        ),
        ("an absolute right-hand side", 'def test_x(tmp_path):\n    (tmp_path / REPO_ROOT).rglob("*.yaml")\n'),
        ("a joinpath of a non-literal", 'def test_x(tmp_path):\n    tmp_path.joinpath(REPO_ROOT).rglob("*.yaml")\n'),
        ("a method that leaves the tree", 'def test_x(tmp_path):\n    tmp_path.cwd().rglob("*.yaml")\n'),
        ("an absolute literal segment", 'def test_x(tmp_path):\n    (tmp_path / "/etc").rglob("*.yaml")\n'),
        ("a parent-directory segment", 'def test_x(tmp_path):\n    (tmp_path / "../..").rglob("*.yaml")\n'),
        ("a negative parents index", 'def test_x(tmp_path):\n    tmp_path.parents[-1].rglob("*.yaml")\n'),
        ("a non-constant parents index", 'def test_x(tmp_path):\n    tmp_path.parents[n].rglob("*.yaml")\n'),
        ("a parents index past the temp tree", 'def test_x(tmp_path):\n    tmp_path.parents[2].rglob("*.yaml")\n'),
        ("a bool parents index", 'def test_x(tmp_path):\n    tmp_path.parents[True].rglob("*.yaml")\n'),
        ("a sliced parents", 'def test_x(tmp_path):\n    tmp_path.parents[0:1].rglob("*.yaml")\n'),
        ("a subscript of another attribute", 'def test_x(tmp_path):\n    tmp_path.parent[0].rglob("*.yaml")\n'),
        (
            "a case capture rebinding the alias",
            'def test_x(tmp_path):\n    r = tmp_path / "a"\n    match v:\n        case r:\n            r.rglob("*.yaml")\n',
        ),
        (
            "a climb summed past the temp tree",
            'def test_x(tmp_path):\n    (tmp_path.parents[1].parent / "r").rglob("*.yaml")\n',
        ),
        (
            "a climb summed through an alias",
            'def test_x(tmp_path):\n    base = tmp_path.parents[1]\n    up = base.parent\n    up.rglob("*.yaml")\n',
        ),
        (
            "an alias rebound by a nested nonlocal",
            'def test_x(tmp_path):\n r = tmp_path / "a"\n def sw():\n  nonlocal r\n  r = REPO_ROOT\n sw()\n r.rglob("*.yaml")\n',
        ),
        (
            "a helper parameter named like a fixture",
            'def read_tree(tmp_path):\n    return list(tmp_path.rglob("*.yaml"))\n',
        ),
        (
            "a link out of the temp tree",
            'def test_x(tmp_path):\n    link = tmp_path / "c"\n    link.symlink_to(REPO_ROOT)\n    link.resolve().rglob("*.yaml")\n',
        ),
    ],
)
def test_a_name_that_may_not_be_temp_rooted_still_declares(label: str, source: str) -> None:
    """Fail closed (#22684 review): only a single binding rooted at a fixture parameter is exempt."""
    assert glob_declarations_in(source) == {"*.yaml"}, label


# #19353: a glob built with an f-string or ``str.format`` is a declaration, or fails loudly.
_BOTH_EXTENSIONS = {"*.md", "*.txt"}


@pytest.mark.parametrize(
    "source",
    [
        'EXTS = ("md", "txt")\nPATTERNS = tuple(f"*.{ext}" for ext in EXTS)\n',
        'PATTERNS = [f"*.{ext}" for ext in ["md", "txt"]]\n',
        'for ext in sorted({"md", "txt"}):\n    ROOT.rglob(f"*.{ext}")\n',
        'def test_x():\n    exts = ("md", "txt")\n    for ext in exts:\n        ROOT.rglob("*.{}".format(ext))\n',
        'A = ("md",)\nB = (*A, "txt")\nPATTERNS = {f"*.{ext}" for ext in B}\n',
    ],
    ids=["module-tuple", "comprehension-over-list", "loop-over-sorted-set", "local-and-format", "starred"],
)
def test_a_built_glob_over_literals_is_declared(source: str) -> None:
    assert glob_declarations_in(source) == _BOTH_EXTENSIONS
    assert unresolved_patterns_in(source) == set()


@pytest.mark.parametrize(
    "source",
    [
        'def f(ext):\n    ROOT.rglob(f"*.{ext}")\n',
        'from x import ext\nROOT.rglob(f"*.{ext}")\n',
        'NAMES = {"md": 1}\nPATTERNS = [f"*.{ext}" for ext in NAMES]\n',
        'EXTS = []\nEXTS.append("md")\nPATTERNS = [f"*.{ext}" for ext in EXTS]\n',
        'for ext in exts():\n    ROOT.rglob(f"*.{ext}")\n',
    ],
    ids=["parameter", "import", "dict", "filled-later", "call"],
)
def test_a_built_glob_that_cannot_be_read_is_reported(source: str) -> None:
    assert unresolved_patterns_in(source) == {"f'*.{ext}'"}
    assert glob_declarations_in(source) == set()


def test_a_name_follows_its_own_scope() -> None:
    """A local of the same name hides the module's, and a class body's names are not a method's."""
    shadowed = 'ext = "md"\ndef f(ext):\n    ROOT.rglob(f"*.{ext}")\n'
    assert unresolved_patterns_in(shadowed) == {"f'*.{ext}'"}
    in_class = 'ext = "md"\nclass C:\n    ext = "txt"\n    def f(self):\n        ROOT.rglob(f"*.{ext}")\n'
    assert glob_declarations_in(in_class) == {"*.md"}


def test_a_built_glob_walked_from_a_temporary_directory_is_not_a_declaration() -> None:
    source = 'def test_x(tmp_path, ext):\n    tmp_path.rglob(f"*.{ext}")\n'
    assert glob_declarations_in(source) == set()
    assert unresolved_patterns_in(source) == set()


def test_a_regular_expression_is_not_a_built_glob() -> None:
    source = 'import re\ndef f(name):\n    return re.search(f"^\\\\s*{name}:", text)\n'
    assert glob_declarations_in(source) == set()
    assert unresolved_patterns_in(source) == set()


def test_a_second_identical_unreadable_pattern_is_its_own_site() -> None:
    source = "def f(root, ext):\n    root.glob(f'*.{ext}')\n    root.glob(f'*.{ext}')\n"
    assert unresolved_patterns_in(source) == {"f'*.{ext}'", "f'*.{ext}' #2"}
