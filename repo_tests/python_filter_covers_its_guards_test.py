# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The python-suite path filter must reach every tree its guards read (#15713).

`.github/filters/python-paths.yml` decides whether the twelve-shard Python
suite runs. A `repo_tests` guard that reads a NON-Python tree -- ansible roles,
Dockerfiles, shell scripts, service templates -- is only as good as that
filter: if the filter omits the tree, a change confined to it computes
``python != 'true'``, the required-context shim reports ``python-suite`` green,
and the guard written to catch that change never runs.

This has now happened three times. #14544 added five deployment sources after
one slipped; #14891 added the hook and infrastructure trees after sixteen hooks
sat outside their guard; #15704 changed ansible role defaults only, took the
shim's green, merged, and left ``main`` red on all twelve shards.

Each fix added the specific paths that had just broken. This asserts the
general property instead: every top-level tree a guard reads is covered.
"""

from __future__ import annotations

import ast
import fnmatch
import re
import subprocess
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests.python_filter_uncovered_reads import (
    ACKNOWLEDGED_RAISE,
    MAX_UNCOVERED_READS,
    UNCOVERED_READS,
)

from autobot_shared.paths import scrubbed_git_env
from tools.lint import _parse_cache as parse_cache

yaml = pytest.importorskip("yaml")

_REPO_ROOT = repo_root()
_FILTER = _REPO_ROOT / ".github" / "filters" / "python-paths.yml"
_GUARD_DIR = _REPO_ROOT / "repo_tests"

#: This module is skipped when sweeping. Its contrast fixtures are path
#: literals by construction -- a detector proved on real-looking paths is the
#: only kind worth having -- so scanning itself would attribute reads to a
#: guard that only ever writes those strings into a tmp_path. The narrow
#: exclusion is deliberate: a general "ignore strings that look like fixtures"
#: rule is not decidable, and would quietly shrink the sweep everywhere.
_SELF = Path(__file__).name

#: A repo-relative path mentioned in a guard's source. Deliberately anchored on
#: a quote: an unquoted match picks up prose and import paths, which are not
#: reads of the tree.
_QUOTED_PATH = re.compile(r"""["']([a-z0-9_.-]+/[A-Za-z0-9_./*-]+)["']""")

#: The same read written segment by segment: `_REPO_ROOT / "tree" / "file.yml"`.
#: Fifty-two guards build their subjects this way, and none of those literals
#: contains a slash -- so a detector keyed on the quoted form alone reports a
#: tree as unread while a guard reads it every run, which is the reach failure
#: this whole guard exists to prevent, committed by the guard itself.
#: #15900: this began keyed to the literal identifier `_REPO_ROOT` -- 87 of 133
#: guards name their root something else. Binding per module fixed that and
#: replaced a NAME key with a SHAPE key, recognising only
#: `Path(__file__).resolve().parents[N]` while 19 modules write the identical
#: `.parent.parent`. Anchoring on `__file__` fixed *that* and still missed 15
#: modules whose root comes from a helper call (`project_root()`), where no
#: `__file__` appears in the assignment at all.
#:
#: Three keys, three populations, each an enumeration of the spellings someone
#: had thought of. So the detector no longer asks how a root is BOUND. It asks
#: how one is USED: a composed path is `X / "literal"`, whatever produced `X`.
#: Over-collecting candidates is safe -- a name that is not a root yields a path
#: that does not exist, and `_record` already drops those.
_SEGMENT = re.compile(r"""["']([A-Za-z0-9_.*-]+)["']""")

#: Trees whose contents no guard reads directly, so the filter need not name
#: them even when a path string mentions one.
#: `.git` joined this when the detector started keying on composition rather
#: than on how a root is bound: a guard composing `ROOT / ".git" / "config"` is
#: reading git's own directory, not a repository source the filter should cover.
_NOT_A_READ = frozenset({"repo_tests", "pipeline-scripts", "scripts", "tools", "libs", ".git"})

#: Floor on the sweep's REACH. Bound to guards parsed, never to findings: a
#: floor on findings passes when the walk reads nothing, and then fixing a real
#: gap trips it. Both directions are wrong and one of them is silent.
_MIN_GUARDS_READ = 60


def _composed_reads(source: str) -> set[str]:
    """Every `X / "a" / "b"` composition in *source*, as a slash-joined path.

    Keyed on the composition, never on how `X` was produced. `X` may come from
    `parents[N]`, `.parent.parent`, `project_root()`, a walrus or a class
    attribute -- all of them compose the same way, and the next idiom nobody has
    written yet composes that way too.
    """
    try:
        tree = parse_cache.parse(source)
    except SyntaxError:
        return set()

    def segments(node):
        """Right-to-left string segments of a `/` chain, or None if not one."""
        if not isinstance(node, ast.BinOp) or not isinstance(node.op, ast.Div):
            return None
        if not (isinstance(node.right, ast.Constant) and isinstance(node.right.value, str)):
            return None
        inner = segments(node.left)
        if inner is not None:
            return inner + [node.right.value]
        # `node.left` is the base of the chain. Do NOT key on its node type:
        # `Name` alone missed 122 compositions across this population -- 47
        # `Subscript` (`parents[1] / ...`), 44 `Attribute` (`.parent / ...`)
        # and 31 `Call` (`project_root() / ...`). The `Call` form is the one
        # #15925 is migrating every guard onto, so a `Name`-only key would
        # lose coverage as that lands, and would report the loss as the
        # uncovered count *falling* -- which reads as improvement.
        return [node.right.value]

    # Only the outermost composition counts. `ast.walk` also visits the inner
    # `X / "docker"` of `X / "docker" / "with-secrets.sh"`, and recording that
    # prefix would let a guard that reads a single file claim coverage of the
    # whole tree above it -- the coverage inflation this module exists to catch.
    nested = {node.left for node in ast.walk(tree) if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)}
    out: set[str] = set()
    for node in ast.walk(tree):
        if node in nested:
            continue
        parts = segments(node)
        if parts:
            out.add("/".join(parts))
    return out


def _filter_patterns() -> list[str]:
    document = yaml.safe_load(_FILTER.read_text(encoding="utf-8"))
    assert isinstance(document, dict) and "python" in document, f"{_FILTER} lost its `python` key"
    return [str(pattern) for pattern in document["python"]]


#: One glob token, tried in this order: a `**/` that opens a segment (zero or more directories), a
#: trailing `/**` (the subtree and the directory itself), a pattern that is only `**`, any other
#: `**` (inside a segment, so it is a plain `*`), then `*` and `?`.
_GLOB_TOKEN = re.compile(
    r"(?P<lead>(?<![^/])\*\*/)|(?P<tail>/\*\*\Z)|(?P<whole>\A\*\*\Z)|(?P<mid>\*\*)|(?P<star>\*)|(?P<one>\?)"
)
_GLOB_REGEX = {
    "lead": "(?:.*/)?",
    "tail": "(?:/.*)?",
    "whole": ".*",
    "mid": "[^/]*",
    "star": "[^/]*",
    "one": "[^/]",
}


def _double_star_regex(pattern: str) -> re.Pattern[str]:
    """The regex for a pattern containing `**`, with `*` and `?` confined to one segment.

    Only a trailing `/**` covers a whole subtree, and `**/` spans zero or more directories; a `*`
    after either is still a single-segment `*`, so `**/requirements*.txt` does not cover
    `a/b/requirements/c.txt` (#21555). Every other character is literal. Dot-files match like any
    other name: agreement with the CI action's dot default is not established from the repository.
    """
    out, last = [], 0
    for token in _GLOB_TOKEN.finditer(pattern):
        out.append(re.escape(pattern[last : token.start()]))
        out.append(_GLOB_REGEX[token.lastgroup])
        last = token.end()
    out.append(re.escape(pattern[last:]))
    return re.compile("".join(out))


def _is_covered(path: str, patterns: list[str]) -> bool:
    """Whether the filter runs the suite for a change to *path*.

    `**/*.py` covers every Python file wherever it lives, which is why a tree
    full of modules is not at risk merely because a guard names one. The gap is
    the NON-Python input: a role default, a Dockerfile, a service template, a
    shell script. Those are covered only if a pattern names the file or its
    tree explicitly.
    """
    if path.endswith(".py"):
        return True
    for pattern in patterns:
        if pattern == path:
            return True
        if "**" in pattern:
            if _double_star_regex(pattern).fullmatch(path):
                return True
            continue
        # A pattern with no `**` is single-segment per `*`, as in the real filter: `docs/*.md`
        # must not "cover" `docs/a/b.md` just because fnmatch's `*` crosses `/` (#17930).
        if path.count("/") == pattern.count("/") and fnmatch.fnmatch(path, pattern):
            return True
    return False


def test_a_leading_double_star_covers_the_repository_root_too() -> None:
    assert _is_covered("Dockerfile.x", ["**/Dockerfile*"])
    assert _is_covered("docker/slm/Dockerfile", ["**/Dockerfile*"])
    assert not _is_covered("notes/Dockerfile.md", ["**/*.Dockerfile"])


def test_a_remainder_after_a_double_star_is_matched_not_skipped() -> None:
    suffixed = ["repo_tests/**/*.json"]
    assert _is_covered("repo_tests/fixtures/a.json", suffixed)
    assert _is_covered("repo_tests/a.json", suffixed)
    assert not _is_covered("repo_tests/fixtures/a.txt", suffixed)
    assert not _is_covered("repo_tests/a.txt", suffixed)
    assert not _is_covered("repo_tests/dir.json/a.txt", suffixed)
    assert _is_covered("repo_tests/fixtures/a.txt", ["repo_tests/**"])
    assert _is_covered("repo_tests/a.json", ["repo_tests/**"])


def _record(candidate: str, guard: str, patterns: list[str], reads: dict[str, set[str]]) -> None:
    """Note *candidate* as an uncovered read, if it is one."""
    tree = candidate.split("/", 1)[0]
    if tree in _NOT_A_READ:
        return
    # A repository-ROOT file has no tree component: `_REPO_ROOT / "pyproject.toml"`
    # yields `pyproject.toml`, whose first segment is a file. Requiring a
    # directory there dropped every root-level input, so a filter entry naming
    # one could be deleted with nothing detecting the bypass.
    if "/" in candidate and not (_REPO_ROOT / tree).is_dir():
        return
    if not (_REPO_ROOT / candidate).is_file():
        # A prefix or a glob, not a concrete file. This is the boundary of what a
        # green here means, and it is deliberate: expanding globs would turn 27
        # uncovered entries into ~86 and force a cap raise or a twelve-shard
        # filter widening. `glob_declared_reads_15900_test.py` records the
        # declarations instead, at no CI cost (#15900).
        return
    if _is_covered(candidate, patterns):
        return
    reads.setdefault(candidate, set()).add(guard)


#: #17798: the second population. A file a WORKFLOW reads by literal path is as
#: load-bearing as one a guard reads -- `.test_durations_slm` sets the SLM suite's
#: shard split via `ci.yml`, yet sat in no filter, because no guard happened to
#: read it. So the python-gated jobs' own step text is swept too.
#:
#: Scope of THIS population: literal tokens in `run:` and `with:` values of the
#: jobs whose `if:` reads the python filter output. It sees bare root files (the
#: guard-source detectors above need a slash or a composition) but not a path
#: assembled from a `${{ }}` expression or an env var. Guard reads built from a
#: variable remain invisible to the guard-source detectors -- recorded on #17632.
_CI_WORKFLOW = _REPO_ROOT / ".github" / "workflows" / "ci.yml"
_WORKFLOW_TOKEN = re.compile(r"(?<![\w./-])(\.?[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_.*-]+)*)")
_MIN_GATED_JOBS = 1


def workflow_reads(workflow: dict) -> dict[str, set[str]]:
    """Literal repo-path tokens read by each job gated on the python filter output."""
    reads: dict[str, set[str]] = {}
    for job, spec in (workflow.get("jobs") or {}).items():
        if not isinstance(spec, dict) or "outputs.run_python_suite" not in str(spec.get("if", "")):
            continue
        steps = spec.get("steps") or []
        text = " ".join(
            f"{step.get('run', '')} {' '.join(map(str, (step.get('with') or {}).values()))}" for step in steps
        )
        for token in _WORKFLOW_TOKEN.findall(text):
            reads.setdefault(token.rstrip("."), set()).add(job)
    return reads


def _gated_jobs(workflow: dict) -> list[str]:
    return [
        j for j, spec in (workflow.get("jobs") or {}).items() if "outputs.run_python_suite" in str(spec.get("if", ""))
    ]


def _uncovered_reads(patterns: list[str]) -> tuple[dict[str, set[str]], int]:
    """`uncovered path -> guards reading it`, and how many guards were parsed."""
    reads: dict[str, set[str]] = {}
    parsed = 0
    for path in sorted(_GUARD_DIR.glob("*.py")):
        if path.name == _SELF:
            # Skip the TEXT of this module -- its contrast fixtures are path
            # literals by construction. Its real reads are fed in below, so
            # skipping it costs no coverage of the module itself.
            continue
        source = path.read_text(encoding="utf-8")
        parsed += 1
        composed = (composed for composed in _composed_reads(source))
        for candidate in (m.group(1) for m in _QUOTED_PATH.finditer(source)):
            _record(candidate, path.name, patterns, reads)
        for candidate in composed:
            _record(candidate, path.name, patterns, reads)

    # This module's own repository reads, taken from the constants rather than
    # from its source: scanning the source would pick up the fixtures, and
    # skipping the module entirely would let a non-Python input read HERE fall
    # outside the filter undetected -- the exact bypass this guard exists for.
    for own in (_FILTER,):
        _record(own.relative_to(_REPO_ROOT).as_posix(), _SELF, patterns, reads)

    workflow = yaml.safe_load(_CI_WORKFLOW.read_text(encoding="utf-8"))
    for candidate, jobs in workflow_reads(workflow).items():
        for job in jobs:
            _record(candidate, f"ci.yml:{job}", patterns, reads)
    return reads, parsed


def test_the_sweep_reaches_the_guards_it_claims_to() -> None:
    """Reach before findings -- an empty walk must fail, not pass silently."""
    _, parsed = _uncovered_reads(_filter_patterns())
    assert (
        parsed >= _MIN_GUARDS_READ
    ), f"the walk parsed only {parsed} guards (floor {_MIN_GUARDS_READ}) — it has stopped reading"


def test_python_filter_covers_every_tree_a_guard_reads() -> None:
    """The property the three prior one-off fixes each approximated.

    **Scope, stated because a checker whose name over-claims is the defect it
    exists to prevent:** this verifies reads declared as CONCRETE LITERALS. A
    guard globbing `".github/workflows/*.yml"` contributes nothing here — its
    dependency is real and its detection is not. Those are recorded by
    `glob_declared_reads_15900_test.py`, which is where a reader should look
    before concluding a tree has no guard depending on it (#15900).
    """
    uncovered, _ = _uncovered_reads(_filter_patterns())
    new = {path: guards for path, guards in uncovered.items() if path not in UNCOVERED_READS}

    assert not new, (
        "these trees are read BY CONCRETE LITERAL -- by repo_tests guards or by a python-gated ci.yml job "
        "(#17798) -- but the python-suite "
        "filter does not cover them, so a change confined to one takes the required-context "
        "shim's green while the guard never runs. Glob-declared reads are outside this "
        "check — see glob_declared_reads_15900_test.py (#15900):\n  "
        + "\n  ".join(f"{path} — read by {sorted(guards)[0]}" for path, guards in sorted(new.items()))
    )


def test_the_uncovered_record_only_shrinks() -> None:
    """A drained entry must be removed, and the ceiling lowered with it.

    Shrink-only fails in BOTH directions on purpose. An entry left behind after
    the filter grew to cover it reads as a live bypass that is not one, and the
    next person spends the same afternoon re-deriving why.
    """
    uncovered, _ = _uncovered_reads(_filter_patterns())
    assert len(uncovered) == MAX_UNCOVERED_READS, (
        f"{len(uncovered)} uncovered guard inputs, but MAX_UNCOVERED_READS says "
        f"{MAX_UNCOVERED_READS}. Equality, not a bound: headroom under a ceiling is "
        "room for a new bypass to appear with nothing failing. Widening the filter "
        "means removing the entry AND lowering this number in the same commit."
    )

    stale = sorted(path for path in UNCOVERED_READS if path not in uncovered)
    assert not stale, (
        "the filter now covers these, so they are no longer bypasses — remove them from "
        "UNCOVERED_READS and lower MAX_UNCOVERED_READS to match:\n  " + "\n  ".join(stale)
    )


#: #17650: the equality above is deliberate and documented -- `RATCHET_BASELINES.md`
#: holds exact congruence in both directions up as the one exemplar satisfying
#: staleness *and* blindness, and headroom under a ceiling is room for a new bypass
#: to appear with nothing failing. What was missing is the OTHER half of
#: `python_filter_uncovered_reads.py`'s stated convention: "and only ever goes down".
#:
#: That half was prose. Equality makes MAX track the measured count in EITHER
#: direction -- a new bypass fails the test, someone raises MAX, green -- which is how
#: it went 27 -> 38 -> 39 -> 41 -> 42 -> 45. The name says only shrinks; the mechanism
#: permitted growth to anyone willing to edit the number.
#:
#: `RATCHET_BASELINES.md` explains why this one is buildable where blindness is not:
#: staleness is checkable by the detector, blindness is "no, by definition". Direction
#: is checkable too -- against the base revision -- and simply was never built.
_BASE_REFS = ("origin/main", "main")


def _max_on_base() -> tuple[int | None, str]:
    """`MAX_UNCOVERED_READS` as the base revision declares it, or (None, why-not).

    Returns why-not rather than a default so the caller SKIPS loudly. A silent pass
    here would make this a guard that reports clean having examined nothing, inside
    the fix for a guard that could not hold its own direction.
    """
    rel = "repo_tests/python_filter_uncovered_reads.py"
    for ref in _BASE_REFS:
        try:
            out = subprocess.run(
                ["git", "show", f"{ref}:{rel}"],
                cwd=repo_root(),
                capture_output=True,
                text=True,
                env=scrubbed_git_env(),
                timeout=30,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return None, f"git is not usable here ({exc.__class__.__name__})"
        if out.returncode != 0:
            continue
        found = re.search(r"^MAX_UNCOVERED_READS\s*=\s*(\d+)", out.stdout, re.MULTILINE)
        if found is None:
            return None, f"{ref}:{rel} carries no MAX_UNCOVERED_READS assignment"
        return int(found.group(1)), ref
    return None, f"none of {list(_BASE_REFS)} resolves in this clone (shallow or detached?)"


def test_the_ceiling_may_not_rise_above_the_base_revision() -> None:
    """The direction half of shrink-only, which was a docstring and nothing else.

    The equality assertion above pins MAX to the measured count. It does not care
    which way the count moved, so raising MAX is a legal way to make a new bypass
    green. This is the assertion that makes "only ever goes down" true.

    #17650's criterion is that a raise is **justified**, not forbidden. Checked:
    neither `RATCHET_BASELINES.md` (no exception mechanism; its checklist has no "how to
    raise" entry) nor `ARCHITECTURE_EXCEPTIONS.md` (which records code-structure
    deviations, not baseline movements) defines an allowance path, and `CLAUDE.md` says
    "split, don't raise the ceiling" for the analogous file-size case. So this test
    carries the record itself: `ACKNOWLEDGED_RAISE`, cited to an issue and checked for
    staleness in both directions.

    The preferred route remains the one the ratchet exists to force -- widen the filter
    until the read is covered, as #16442 did ("filter entry instead of a raised MAX").
    """
    base, why = _max_on_base()
    if base is None:
        pytest.skip(f"cannot compare against the base revision, so direction is UNCHECKED: {why}")

    if ACKNOWLEDGED_RAISE is not None:
        acknowledged, issue = ACKNOWLEDGED_RAISE
        assert acknowledged == MAX_UNCOVERED_READS, (
            f"ACKNOWLEDGED_RAISE names {acknowledged} but MAX_UNCOVERED_READS is "
            f"{MAX_UNCOVERED_READS} -- a stale permission. Remove the record when the "
            "value it justified is no longer the value in force."
        )
        assert issue.strip().startswith("#"), f"ACKNOWLEDGED_RAISE must cite an issue, got {issue!r}"
        return

    assert MAX_UNCOVERED_READS <= base, (
        f"MAX_UNCOVERED_READS was raised from {base} (on {why}) to {MAX_UNCOVERED_READS} "
        "with no recorded justification. Either widen the filter so the new read is "
        "covered -- the outcome this ratchet exists to force, and what #16442 did -- or, "
        "if the raise is genuinely right, set ACKNOWLEDGED_RAISE in "
        'python_filter_uncovered_reads.py to (value, "#issue"). Neither '
        "RATCHET_BASELINES.md nor ARCHITECTURE_EXCEPTIONS.md defines an allowance path, "
        "so this is the record."
    )


#: Contrast fixtures: an input the filter reaches and a near miss that it does
#: not, so a classifier that answered True (or False) for everything fails here
#: instead of passing silently over the real tree.
COVERAGE_CONTRASTS = (
    # Explicitly named in the filter.
    (".github/workflows/ci.yml", True),
    # Any Python file, anywhere, via `**/*.py`.
    ("autobot-backend/main.py", True),
    # #15713 widened the filter to this tree; a role default is covered now.
    ("autobot-slm-backend/ansible/roles/backend/defaults/main.yml", True),
    # A workflow the filter does not name: covered by `.github/workflows/**` since #23643.
    (".github/workflows/pr-template-check.yml", True),
    # A document the filter does not name -- the shape the dedicated-workflow record still exists for
    # (`docs/**/*.md`, run by docs-liquid-tags.yml). Before #23643 a workflow played this part.
    ("docs/developer/SESSION_END.md", False),
    # A generated frontend type a guard compares against.
    ("autobot-slm-frontend/openapi.json", False),
)


@pytest.mark.parametrize(("path", "expected"), COVERAGE_CONTRASTS)
def test_coverage_classifier_discriminates(path: str, expected: bool) -> None:
    assert _is_covered(path, _filter_patterns()) is expected, path


def test_composed_paths_are_detected_not_only_quoted_ones(tmp_path: Path) -> None:
    """A guard that builds its subject segment by segment must still be seen.

    `_REPO_ROOT / "tree" / "file.yml"` contains no literal with a slash in it,
    so a detector keyed on the quoted form alone reports the tree as unread
    while a guard reads it every run. Fifty-two guards here build paths this
    way -- a reach failure inside the guard that exists to prevent reach
    failures.
    """
    guard = tmp_path / "sample_test.py"
    guard.write_text(
        'A = _REPO_ROOT / "docker" / "with-secrets.sh"\n' 'B = "docker/secrets-init.sh"\n',
        encoding="utf-8",
    )
    composed = sorted(_composed_reads(guard.read_text(encoding="utf-8")))
    quoted = [m.group(1) for m in _QUOTED_PATH.finditer(guard.read_text(encoding="utf-8"))]

    assert composed == ["docker/with-secrets.sh"], composed
    assert "docker/secrets-init.sh" in quoted


def test_a_composition_off_an_unknown_base_is_collected_then_dropped() -> None:
    """The contrast, restated for a detector keyed on composition (#15900).

    The old version asserted that a chain off an unrecognised base is never
    collected -- true of a detector keyed on how a root is *bound*, and the
    reason it missed 87 of 133 guards. Keying on how a root is *used* collects
    `somewhere / "docker" / ...` too, deliberately.

    Over-collection is safe because it is filtered by the filesystem rather than
    by a name: a candidate that is not a real path is dropped by `_record`. This
    pins the two halves together, because collecting without the drop would
    report phantom uncovered reads and make the pin meaningless.
    """
    collected = _composed_reads('X = somewhere / "docker" / "with-secrets.sh"')
    assert "docker/with-secrets.sh" in collected, "composition off any base must be collected"

    reads: dict[str, set[str]] = {}
    _record("nonexistent-tree-xyz/made-up.sh", "fixture.py", _filter_patterns(), reads)
    assert not reads, "a candidate that is not a real path must be dropped, not reported"


def test_a_repository_root_file_is_recorded_not_skipped() -> None:
    """A root-level input has no tree, and must not fall out of the sweep.

    `_REPO_ROOT / "pytest.ini"` yields the candidate `pytest.ini`, whose first
    segment is a file rather than a directory. Requiring a directory there
    dropped every root-level input, so a filter entry naming one could be
    deleted with nothing detecting the bypass.
    """
    reads: dict[str, set[str]] = {}
    _record("pytest.ini", "some_guard_test.py", [], reads)
    assert reads == {"pytest.ini": {"some_guard_test.py"}}


def test_a_root_level_name_that_is_not_a_file_is_ignored() -> None:
    """The contrast: a bare word is not a repository read."""
    reads: dict[str, set[str]] = {}
    _record("notafile", "some_guard_test.py", [], reads)
    assert reads == {}


def test_this_modules_own_reads_are_swept() -> None:
    """Skipping this module's text must not exempt this module.

    Its fixtures are path literals, so the text scan has to skip it -- but a
    non-Python file read HERE falling outside the filter is the same bypass the
    guard exists to catch, and excluding the module wholesale would hide it.
    The real reads are taken from the module's own constants instead, so this
    asserts the filter file it loads is one the filter covers.
    """
    patterns = _filter_patterns()
    own = _FILTER.relative_to(_REPO_ROOT).as_posix()

    assert _is_covered(own, patterns), (
        f"{own} is read by this guard on every run but the filter does not cover it — "
        "editing it would skip the suite that reads it"
    )


def _shell_known_large() -> list[str]:
    """The keys of ``KNOWN_LARGE`` in the shell size gate, read as a literal (scripts/ is not importable)."""
    tree = parse_cache.parse((_REPO_ROOT / "scripts" / "check_shell_file_size.py").read_text(encoding="utf-8"))
    table = next(n.value for n in ast.walk(tree) if isinstance(n, ast.AnnAssign) and n.target.id == "KNOWN_LARGE")
    return list(ast.literal_eval(table))


def test_a_change_to_a_shell_file_with_a_size_ceiling_runs_the_python_suite() -> None:
    """#23534: editing a capped shell file must run the ceiling guards; reads KNOWN_LARGE, so a new entry is checked."""
    patterns = _filter_patterns()
    names = _shell_known_large()
    assert len(set(names)) == len(names) and all((_REPO_ROOT / n).is_file() for n in names), "KNOWN_LARGE is stale"
    assert [n for n in names if not _is_covered(n, patterns)] == []
    assert not _is_covered("scripts/not-a-capped-file.sh", patterns), "contrast: an unlisted shell file is not covered"


def test_the_workflow_sweep_reaches_the_gated_jobs() -> None:
    """The second population's reach: the python-gated jobs exist and are read."""
    workflow = yaml.safe_load(_CI_WORKFLOW.read_text(encoding="utf-8"))
    assert len(_gated_jobs(workflow)) >= _MIN_GATED_JOBS, "no ci.yml job is gated on the python filter output"
    assert ".test_durations_slm" in workflow_reads(workflow), "the SLM shard-durations read (#17798) is no longer seen"


def test_a_workflow_read_absent_from_the_filter_is_reported() -> None:
    """Contrast pair (#17798): a gated job reading an uncovered literal path trips; covered, it does not."""
    workflow = {
        "jobs": {
            "gated": {
                "if": "needs.changes.outputs.run_python_suite == 'true'",
                "steps": [{"run": "flake8 --config .flake8"}],
            },
            "ungated": {"steps": [{"run": "cat pytest.ini"}]},
        }
    }
    reads = workflow_reads(workflow)
    assert reads[".flake8"] == {"gated"}
    assert "pytest.ini" not in reads, "a job not gated on the python filter is not this guard's population"

    uncovered: dict[str, set[str]] = {}
    _record(".flake8", "ci.yml:gated", ["**/*.py"], uncovered)
    assert ".flake8" in uncovered, "an uncovered workflow read must be reported"
    covered: dict[str, set[str]] = {}
    _record(".flake8", "ci.yml:gated", ["**/*.py", ".flake8"], covered)
    assert not covered, "once the filter names it, it is covered"
