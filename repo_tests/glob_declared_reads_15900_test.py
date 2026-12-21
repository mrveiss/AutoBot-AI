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
import re
from pathlib import Path

import pytest
import yaml

#: The record this guard enforces. It lives in its own module because this file
#: reached the 600-line ceiling (#5060); the split is along data/assertions
#: rather than at an arbitrary line, and appends now land in a small data file
#: instead of colliding inside a long test.
from repo_tests._glob_declared_uncovered import GLOB_DECLARED_UNCOVERED, GLOB_RUN_BY_A_DEDICATED_WORKFLOW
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
    {Path(__file__).name, "_glob_declared_uncovered.py", "glob_declared_detector_15900_test.py"}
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
    """Repo-relative glob declarations mentioned in *source*."""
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
    return found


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
    for rel in tracked_paths(REPO_ROOT, "repo_tests/*.py"):
        # Excluded for the opposite reason to #15990's census: there the guard
        # counted invocations, so skipping itself hid a real bypass. Here the
        # record's own KEYS are quoted globs -- see `_SELF_AND_ITS_RECORD`.
        if Path(rel).name in _SELF_AND_ITS_RECORD:
            continue
        try:
            source = (REPO_ROOT / rel).read_text(encoding="utf-8")
        except OSError:
            continue
        parsed += 1
        for glob in glob_declarations_in(source):
            declarations.setdefault(glob, set()).add(rel)
    return declarations, parsed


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
    # below verifies the named workflow fires on that tree AND invokes the guard; without that
    # check it would be an exemption, which the record's own header forbids.
    unrecorded = sorted(uncovered - set(GLOB_DECLARED_UNCOVERED) - set(GLOB_RUN_BY_A_DEDICATED_WORKFLOW))
    assert not unrecorded, (
        "these guards declare a glob into a tree the python filter does not cover, and the "
        "dependency is recorded nowhere — so the guard silently does not run when that tree "
        "changes (#15900):\n  " + "\n  ".join(f"{g}  <- {', '.join(sorted(declarations[g]))}" for g in unrecorded)
    )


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
        assert discovered, f"{glob}: recorded, but no guard declares it any more -- delete the entry"
        assert recorded == discovered, (
            f"{glob}: the record names {sorted(recorded)} but the guards declaring it are "
            f"{sorted(discovered)}. A workflow verified against the wrong guard list proves "
            f"nothing about the guards actually declaring this glob"
        )
        assert not _is_covered(_probe_path(glob), patterns), (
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
        assert _is_covered(_probe_path(glob), paths), (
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
    declare it.
    """
    declarations, _ = _declared()
    for glob, (recorded, _reason) in GLOB_DECLARED_UNCOVERED.items():
        discovered = declarations.get(glob, set())
        assert discovered, f"{glob}: recorded, but no guard declares it any more — delete the entry"
        assert recorded == discovered, (
            f"{glob}: the record names {sorted(recorded)} but the guards declaring it are "
            f"{sorted(discovered)}. Recorded-but-not-declaring: {sorted(recorded - discovered)}; "
            f"declaring-but-not-recorded: {sorted(discovered - recorded)}"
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
