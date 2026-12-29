#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Shared helpers for this repository's regression-prevention hooks.

Home is ``tools/lint/``, but the vacuity rule below is repository-wide, so
``scripts/`` and ``pipeline-scripts/`` guards import it from here too rather
than each restating the floor.

Extracted per #5449 after #5394 + #5418 showed two hooks with byte-
identical ``_iter_target_files`` implementations drifted independently
(``.worktrees`` exclusion fixed in one, then the other). A single source
of truth prevents a third such drift.

VACUITY (#14896)
----------------
A sweep that reaches zero files reports "clean" and exits 0 — the same
answer a genuinely clean tree gives, with none of the evidence. #14896
found the floor guarding that already existed on the ``--audit`` path of
two hooks and nowhere on the pre-commit path, so the eleven full-repo
consumers of :func:`iter_python_files` could each have lost their reach
silently.

Two pieces close it, and the split between them is the whole design:

* :func:`tracked_paths` **raises** rather than returning ``[]``. An
  enumeration that failed and an empty repository are indistinguishable
  downstream, so the distinction is made here, where the return code is
  still visible.
* :func:`enforce_reach` applies a floor **in full-repo mode only**.
  pre-commit hands a hook the changed files and nothing else: a PR that
  touched no Python legitimately gives that hook zero files, and a floor
  applied there would redden every such PR in the repository. The
  exemplar is ``check_git_toplevel_env_scrubbed.main``, which has taken
  this shape since #15176.
"""

from __future__ import annotations

import logging
import os
import posixpath
import re
import subprocess  # nosec B404  # git plumbing, fixed argv, no shell
import sys
from pathlib import Path
from typing import Collection, Iterable, List, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from autobot_shared.paths import project_root  # noqa: E402,F401  # re-export for lint hooks (#18954)
from autobot_shared.paths import scrubbed_git_env  # noqa: E402

# Plain stdlib logging, deliberately (#1082): these helpers run inside bare
# pre-commit hook scripts, and `autobot_shared.logging_manager` would drag
# config loading onto every commit. Same trade as
# `scripts/check_python_file_size.py`.
logger = logging.getLogger(__name__)

# One module identity whether imported bare or as `tools.lint._scan_helpers`:
# two copies mean two `EmptyEnumeration` classes, and an `except` written
# against one never matches the other (#14896).
_TWIN = {"_scan_helpers": "tools.lint._scan_helpers", "tools.lint._scan_helpers": "_scan_helpers"}
if __name__ in _TWIN:
    sys.modules.setdefault(_TWIN[__name__], sys.modules[__name__])

# Directories skipped during full-repo scans. Kept as a frozenset so hooks
# can reference the same constant without risk of per-hook mutation. Adding
# a new entry here covers all current + future callers in one place.
EXCLUDED_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".git",
        "dist",
        "build",
        ".worktrees",  # parallel-work git worktrees (#5394, #5418)
    }
)

#: Floor for a full-repo ``*.py`` sweep, kept ~25% below the real count: low
#: enough that ordinary churn (or a subtree moving out) never trips it, high
#: enough that a sweep which lost its reach — wrong root, wrong CWD, a filter
#: inverted — cannot land under it and still look clean. 5,319 files were
#: tracked when this landed (floor 4000); re-measured at 8,003 on 2026-11-03,
#: when the vacuity test's "at least half the tree" bound tripped (#20650).
PY_FLOOR = 6000


def _looks_like_a_pattern(entry: str) -> bool:
    """Whether *entry* is already a pathspec rather than a bare directory name."""
    return any(ch in entry for ch in "*?[") or "/" in entry


class GitEnumerationFailed(RuntimeError):
    """`git ls-files` exited non-zero (or could not run).

    A `RuntimeError` subclass so existing `except RuntimeError` callers keep
    working, while a harness can catch THIS and let a checker's own bugs
    propagate with their traceback (#14896).
    """


class EmptyEnumeration(RuntimeError):
    """`git ls-files` succeeded and listed nothing.

    A subclass so every existing `except RuntimeError` keeps working, while a
    caller that has its OWN floor can tell this apart from a git failure. Those
    are different conditions and want different answers: a broken git is an
    error, an empty result is a finding the caller may be contracted to report
    in its own words (#15962).
    """


#: Floor for a full `tracked_paths(root, "*.py")` sweep — the canonical one,
#: because six places had their own copy of `3000` and none of them had been
#: measured against the tree (#15928).
#:
#: Live population: **5,613** tracked `.py` files. The old 3,000 was 53% of it,
#: which detects only the loss of `autobot-backend` — the one tree holding 70%
#: of the files. Every other tree could vanish from the enumeration and all six
#: guards would report a clean sweep.
#:
#: 5,400 leaves 213 files of headroom, so it catches the loss of any tree
#: bigger than that: `autobot-slm-backend` (443), `autobot_shared`, `repo_tests`,
#: `autobot-infrastructure`. **It does not catch losing the two smallest**
#: (`autobot-npu-worker`, `tools`), which would need headroom under ~59 and a
#: ratchet on every ordinary deletion. That trade is stated rather than implied:
#: the floor exists for "the enumeration broke", and a break that costs fewer
#: than 213 files is not the failure it was built for.
#:
#: Re-measure before lowering. `git ls-files "*.py" | wc -l`.
TRACKED_PY_FLOOR = 5_400


def tracked_paths(repo_root: Path, *patterns: str, exclude: Sequence[str] = ()) -> List[str]:
    """Git-tracked paths under *repo_root* matching *patterns*, repo-relative.

    *exclude* entries become git ``:(exclude)`` pathspecs, so **git does the
    matching** (#15926). Every caller before this filtered in Python after
    enumerating, which is two matchers over one question — and #15510 is what
    that costs: an exclusion tested against the ABSOLUTE path fired on every
    file when the checkout itself lived under a directory of that name. Git
    matches the same repo-relative path it returns, so the two cannot disagree.

    Pass bare directory or glob fragments (``"node_modules"``, ``"*.min.js"``);
    the ``:(exclude)`` prefix and the rooting are added here, so no caller
    re-decides the pathspec syntax. A bare entry needs no trailing ``/*``: git
    excludes a directory's contents from the bare name, measured identical for
    files, directories and nested directories (#16013).

    ``cwd=repo_root`` anchors the answer: run from a subdirectory,
    ``git ls-files`` still succeeds and returns paths re-prefixed relative
    to *that* directory, which is a confidently wrong result rather than an
    empty one. ``env=scrubbed_git_env()`` removes the ``GIT_DIR`` a hook
    exports, which would otherwise enumerate one checkout's index while
    *repo_root* names another (#15176).

    Raises:
        RuntimeError: git failed, or listed nothing. Returning ``[]`` here
            is how a broken enumeration reads as a clean tree downstream —
            the caller cannot tell the two apart, so this refuses to make
            them look alike.
    """
    # A directory name needs `/*` to exclude its contents; a pattern that already
    # contains a glob or a slash is passed through as the caller wrote it.
    # Two things have to be right here, and each was wrong on its own.
    #
    # 1. ROOTING. `git ls-files` derives a common prefix from the POSITIVE
    #    pathspecs and anchors traversal to it, so an unrooted exclude under a
    #    single prefixed positive matches every entry and empties the result:
    #
    #        scripts/*.py                 + :(exclude)*_test.py  ->  0 files
    #        scripts/*.py + tools/*.py    + :(exclude)*_test.py  ->  correct
    #
    #    Adding a second positive under a different top-level directory empties
    #    the common prefix and the identical exclude starts working. So an entry
    #    with no `/` is emitted once per distinct positive prefix (#16013).
    #
    # 2. FILE vs DIRECTORY needs no special case once (1) is right. A bare
    #    `:(exclude)scripts` already excludes everything under it, and
    #    `:(exclude)a.py` excludes the file — measured identical to emitting a
    #    `<entry>/*` companion for directories, files and nested directories.
    #    An earlier draft emitted both; the mutation that deleted the companion
    #    changed no result, which is what showed it was dead. `_looks_like_a_pattern`
    #    is retained for the callers that ask whether an entry IS a pattern.
    # `or [""]` because NO positive pattern means no prefix, not no exclusions.
    # Without it an empty `patterns` produced an empty prefix set, the loop below
    # emitted nothing, and `tracked_paths(root, exclude=["generated"])` returned
    # `generated` — an exclusion that silently does nothing, which is worse than
    # one that fails because the result comes back plausible and full-length.
    # `EmptyEnumeration` cannot catch it: the list is non-empty, just wrong.
    positive_prefixes = sorted({posixpath.dirname(p) for p in patterns}) or [""]
    excludes: list[str] = []
    for entry in exclude:
        if "/" in entry:
            rooted = [entry]  # already rooted; re-prefixing would move it
        else:
            rooted = [posixpath.join(pre, entry) if pre else entry for pre in positive_prefixes]
        excludes.extend(f":(exclude){spec}" for spec in rooted)
    return _ls_files(repo_root, [*patterns, *excludes], " ".join(patterns) or "<all>")


def tracked_paths_if_any(repo_root: Path, *patterns: str) -> List[str]:
    """:func:`tracked_paths` for a question that "nothing" answers: does this pattern match, is this tree empty?

    A function of its own and not an option (#15926), so that a sweep never loses the refusal of an empty listing
    by leaving something out. A git failure still raises.
    """
    try:
        return tracked_paths(repo_root, *patterns)
    except EmptyEnumeration:
        return []


def tracked_modes(repo_root: Path, *patterns: str) -> List[Tuple[str, str]]:
    """``(mode, path)`` for each tracked path matching *patterns* (``git ls-files -s``).

    Same contract as :func:`tracked_paths`: anchored at *repo_root*, scrubbed
    environment, raises :class:`GitEnumerationFailed` / :class:`EmptyEnumeration`
    and never returns ``[]``.
    """
    rows = _ls_files(repo_root, ["-s", *patterns], "-s " + " ".join(patterns))
    return [(meta.split()[0], path) for meta, _, path in (row.partition("\t") for row in rows)]


def _ls_files(repo_root: Path, git_args: Sequence[str], described: str) -> List[str]:
    """The one ``git ls-files`` call: cwd-anchored, scrubbed env, never empty.

    Raises :class:`GitEnumerationFailed` on a non-zero exit and
    :class:`EmptyEnumeration` on an empty listing. Names come back unchanged;
    ``-s`` entries keep their ``mode sha stage\t`` prefix for the caller to split.
    """
    result = subprocess.run(  # nosec B603 B607  # fixed argv, no shell
        ["git", "ls-files", "-z", *git_args],  # NUL-separated: every name comes back as it is, never quoted
        cwd=str(repo_root),
        capture_output=True,  # as bytes: text mode turns a carriage return in a name into a newline
        check=False,
        env=scrubbed_git_env(),
    )
    if result.returncode != 0:
        reason = result.stderr.decode("utf-8", "replace").strip()
        raise GitEnumerationFailed(f"git ls-files {described} failed in {repo_root}: {reason}")
    entries = [entry for entry in result.stdout.decode("utf-8", "surrogateescape").split("\0") if entry]
    if not entries:
        raise EmptyEnumeration(
            f"git ls-files {described} listed nothing in {repo_root} — refusing to "
            "report an empty enumeration as a clean tree."
        )
    return entries


def enforce_reach(reached: int, floor: int, *, hook: str, full_repo: bool, unit: str = "file(s)") -> int:
    """``1`` when a full-repo sweep landed under *floor*, else ``0``.

    **Full-repo mode only.** pre-commit passes the changed files as argv, and
    a PR touching nothing in a hook's scope legitimately gives it zero files;
    a floor applied there would fail every such PR in the repository. That is
    why *full_repo* is a keyword the caller must state rather than something
    inferred here. *unit* names what *reached* counts, so a sweep that counts
    reads or plays does not report them as files.
    """
    if not full_repo or reached >= floor:
        return 0
    logger.error("[%s] full-repo sweep reached only %d %s; floor is %d.", hook, reached, unit, floor)
    logger.error("FIX THE SWEEP, not the tree — a clean result below this floor asserts nothing.")
    return 1


def scan_python_files(args: List[str], repo_root: Path) -> Tuple[List[Path], bool]:
    """``(files, full_repo)`` — :func:`iter_python_files` with the mode exposed.

    The mode is what :func:`enforce_reach` needs and what a bare generator
    cannot tell its caller, so every hook that wants a floor calls this
    instead of re-deriving ``not argv`` for itself.
    """
    return list(iter_python_files(args, repo_root)), not args


def iter_python_files(args: List[str], repo_root: Path) -> Iterable[Path]:
    """Yield target ``.py`` files for a lint hook.

    Two modes:

    * **Explicit argv** — pre-commit / CI passes changed file paths. Each
      is filtered by ``.py`` suffix and yielded as-is (absolute or
      repo-relative). Directory exclusions are NOT applied because
      explicit paths are trusted.
    * **Full-repo scan** — no argv (e.g. ``python3 tools/lint/hook.py``).
      Enumerates via :func:`tracked_paths` and skips any path whose parts
      intersect :data:`EXCLUDED_DIR_NAMES`.

    Full-repo enumeration is git-tracked rather than ``rglob``: a stray
    local file (a scratch script, an accidental venv the exclusions miss)
    cannot masquerade as a repo file, and an enumeration failure raises out
    of :func:`tracked_paths` instead of yielding nothing. Exclusions are
    matched against the **relative** path's parts — an absolute match would
    fire on any checkout living under a directory named ``build`` or
    ``.worktrees`` (#14484).

    Args:
        args: Positional argv tail (argv[1:]). When truthy, treated as
            explicit file list. When empty, triggers full-repo mode.
        repo_root: Repository root path, used to resolve relative argv
            entries and to anchor ``git ls-files``.

    Yields:
        ``Path`` objects for each target file.
    """
    if args:
        for a in args:
            p = Path(a)
            if not p.is_absolute():
                p = repo_root / p
            if p.is_file() and p.suffix == ".py":
                yield p
        return

    for rel in tracked_paths(repo_root, "*.py"):
        parts = Path(rel).parts
        if any(part in EXCLUDED_DIR_NAMES for part in parts):
            continue
        yield repo_root / rel


# A unified-diff hunk header. With -U0 each hunk is exactly the changed region,
# so the new-side range ``+start[,count]`` lists the lines this change added. A
# missing count means one line; a count of 0 is a pure deletion and adds none.
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def _git_diff(repo_root: Path, args: Sequence[str]) -> str:
    """Run ``git diff`` in a scrubbed environment; raise rather than return nothing."""
    result = subprocess.run(  # nosec B603 B607  # fixed argv, no shell
        ["git", "diff", "--no-color", "--no-ext-diff", *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
        env=scrubbed_git_env(),
    )
    if result.returncode != 0:
        raise RuntimeError(f"git diff {' '.join(args)} failed in {repo_root}: {result.stderr.strip()}")
    return result.stdout


def _rename_source(repo_root: Path, rel: str, span: Sequence[str]) -> str | None:
    """The path *rel* was renamed from in this change, or None.

    Reads the whole change, not just *rel*: a diff limited to one path cannot pair
    a rename with its source, so a moved file reads as wholly new and everything
    in it as added. ``-z`` keeps paths containing spaces or quotes intact.
    """
    tokens = _git_diff(repo_root, [*span, "-M", "--name-status", "-z"]).split("\0")
    i = 0
    while i < len(tokens) and tokens[i]:
        if tokens[i].startswith("R"):
            if tokens[i + 2] == rel:
                return tokens[i + 1]
            i += 3
        else:
            i += 2
    return None


def added_lines(repo_root: Path, rel: str, base: str | None = None) -> set[int]:
    """Line numbers of *rel* that the change being checked ADDED.

    ``base=None`` reads the staged diff (index against HEAD): the pre-commit
    stage, where the change has no commit yet. ``base=<rev>`` reads ``rev..HEAD``:
    the PR stage, with the base the caller resolved. A hook scoped this way judges
    what the change introduced instead of the file's whole backlog (#16178, after
    #13950 did the same for shell hooks in CI).

    A renamed file is diffed against its source, so a ``git mv`` adds only the
    lines it actually changed. Below git's rename-similarity threshold the file
    reads as new, which at that point is what it is.

    Raises:
        RuntimeError: git failed. A scoped hook must not read that as "added
            nothing", which would report a clean change it never examined.
    """
    span = ["--cached"] if base is None else [base, "HEAD"]
    source = _rename_source(repo_root, rel, span)
    paths = [source, rel] if source else [rel]
    lines: set[int] = set()
    for header in _git_diff(repo_root, ["-U0", "-M", *span, "--", *paths]).splitlines():
        match = _HUNK.match(header)
        if match:
            start = int(match.group(1))
            count = 1 if match.group(2) is None else int(match.group(2))
            lines.update(range(start, start + count))
    return lines


def staged_paths(repo_root: Path) -> set[str]:
    """Repo-relative paths with staged changes, rename destinations included.

    A scoped hook asks this before trusting an empty staged diff. A file that is
    not staged at all is not part of the change being committed -- the run is
    ``pre-commit run --all-files`` or ``--files`` -- so there is no change to scope
    it to, and "nothing added" would be a verdict nobody examined (#16178).
    """
    return {path for path in _git_diff(repo_root, ["--cached", "--name-only", "-z"]).split("\0") if path}


def resolve_base(explicit: str | None = None) -> str | None:
    """The range a scoped hook reads: an explicit base, else the one pre-commit ran with.

    ``pre-commit run --from-ref A --to-ref B`` stages nothing, so the staged diff is
    empty and everything would read as pre-existing. pre-commit exports the range
    as PRE_COMMIT_FROM_REF (commands/run.py); FROM_REF..HEAD then describes the
    checked-out tree the hook is actually reading (#16178). Shared, so every scoped
    hook resolves it the same way (#16191).
    """
    if explicit:
        return explicit
    # Only trust the range when pre-commit itself exported it. pre-commit always
    # sets PRE_COMMIT=1 for its hooks, so a PRE_COMMIT_FROM_REF left in a
    # developer's shell cannot silently re-scope a plain run (#16241 review).
    if os.environ.get("PRE_COMMIT") == "1":
        return os.environ.get("PRE_COMMIT_FROM_REF") or None
    return None


#: Directory names the Ansible-file walks never descend into: VCS, caches, vendored
#: or per-checkout trees. Named once so the two ansible lint walks cannot disagree.
ANSIBLE_SKIP_DIRS = frozenset({".git", "__pycache__", "node_modules", ".worktrees", "venv", ".venv"})


def iter_ansible_files(root: Path, suffixes: Collection[str]) -> Iterable[Path]:
    """Yield files under *root* whose suffix is in *suffixes*, skipping vendored/cached dirs.

    Only the parts BELOW *root* are matched: a checkout that itself lives under
    ``.worktrees`` would otherwise skip every file and report a clean scan (#18972).
    """
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix not in suffixes:
            continue
        if any(part in ANSIBLE_SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        yield path


def configure_logging(target: logging.Logger) -> None:
    """Attach a stderr handler to *target* so findings reach the developer.

    Run as a bare script, a module logger has no handler, and logging's
    last-resort path drops anything below WARNING -- so a checker that found
    something printed nothing and exited 1, which reads as a crash.

    Thirteen `tools/lint` checkers each carried a byte-identical private copy
    of this. Measured by comparing ASTs with docstrings excluded: 13
    definitions, 1 distinct body. The logger is a parameter rather than a
    module global because each caller logs under its own `__name__`, which is
    what makes the message say which checker spoke.
    """
    if not target.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(message)s"))
        target.addHandler(handler)
    target.setLevel(logging.INFO)


def report_audit(log: logging.Logger, problems: List[str], failed: str, clean: str, *counts: int) -> int:
    """Report a full-repo ``--audit`` sweep: ``1`` with every problem logged, else ``0``.

    Seven checkers each ended their ``run_audit`` with this same block: the
    problems joined by a blank line at ERROR, then a one-line FAILED summary,
    or a one-line clean summary at INFO. *failed* and *clean* are the
    %-format summaries (each begins with the newline the FAILED form has
    always carried), filled from *counts*; the checker owns its wording.
    """
    if problems:
        log.error("%s", "\n\n".join(problems))
        log.error(failed, *counts)
        return 1
    log.info(clean, *counts)
    return 0


def logical_lines(text: str) -> List[Tuple[int, str]]:
    """`(first line number, joined line)` with shell `\\`-continuations folded in.

    A matcher that reads physical lines misses the shape a persistent override
    or a reintroduced flag most plausibly takes, because that is how a long
    shell invocation actually gets written::

        some-tool subcommand \\
          --dangerous-flag /tmp/x

    (A neutral example on purpose: the guards that call this scan tracked
    files, this one included, so a real offending spelling here would trip
    them.) Splitting on newlines puts the command on one physical line and its
    argument on the next, so a matcher requiring both on one line inspects two
    lines that each look innocent and reports nothing (#16128 review; the same
    gap recurred in #15961). The line number reported is the FIRST physical
    line, so a message still points at the invocation rather than at whichever
    token happened to land on the joined line.

    A whole-line comment never continues: bash ends a comment at the newline,
    so a trailing backslash inside one is text, not a continuation. Folding it
    would hand the next line to the caller glued behind a ``#``, and a caller
    that skips comment lines would then skip a real command (#16414 review).

    Extracted from the guard that found the pattern first (#15938) so the
    guard that found it again (#15961) shares one fold instead of each
    carrying its own copy to drift independently.
    """
    out: List[Tuple[int, str]] = []
    buffer, start = "", 0
    for number, line in enumerate(text.splitlines(), start=1):
        if not buffer:
            start = number
        stripped = line.rstrip()
        if not buffer and stripped.lstrip().startswith("#"):
            out.append((number, line))
            continue
        if stripped.endswith("\\"):
            buffer += stripped[:-1] + " "
            continue
        out.append((start, buffer + line))
        buffer = ""
    if buffer:
        out.append((start, buffer))
    return out


#: Directories whose tracked files may be shell scripts WITHOUT a `.sh` suffix.
#: Git hooks are named for the event they serve -- `pre-push`, `commit-msg` --
#: so a suffix scan cannot see them, and this gate's whole subject is a call
#: that a hook environment redirects. `tools/git-hooks/pre-push` carried the
#: bare `--show-toplevel` for exactly as long as the gate could not read it
#: (#17035). Globbed rather than listed by filename so a NEW hook is covered
#: the day it lands, and `test_every_tracked_hook_is_in_the_population` pins
#: the discovered set against the directory's real contents.
EXTENSIONLESS_SHELL_GLOBS = ("tools/git-hooks/*",)


def has_shell_shebang(path: Path) -> bool:
    """True when the first line names a shell interpreter.

    The suffix is not available for a git hook, so the file says what it is.
    Read as bytes and decoded leniently: a binary under one of the globs must
    answer False rather than raise, and the first line is enough -- no file is
    read whole to answer this.
    """
    try:
        with path.open("rb") as handle:
            first = handle.readline(200).decode("utf-8", "replace")
    except OSError:
        return False
    if not first.startswith("#!"):
        return False
    return any(shell in first for shell in ("bash", "sh", "zsh", "dash", "ksh"))


def iter_shell_files(args: List[str], repo_root: Path) -> Iterable[Path]:
    """Yield target ``.sh`` files, the same two modes as ``iter_python_files``.

    Lives here rather than in the one caller since #17035: the population is
    generic, and the caller was at exactly 600 of its 600-line ceiling, so
    every line added to widen it had to come back out of the same file.

    NOT merged into ``iter_python_files``: that one is hardcoded to ``.py`` and
    used by several other hooks, so widening it would widen their scans too.
    """
    if args:
        for a in args:
            candidate = Path(a)
            if not candidate.is_absolute():
                candidate = repo_root / candidate
            if candidate.is_file() and (candidate.suffix == ".sh" or has_shell_shebang(candidate)):
                yield candidate
        return
    # Git-tracked like `iter_python_files`: `rglob` read 215 files from other checkouts (#15926).
    try:
        names = tracked_paths(repo_root, "*.sh", *EXTENSIONLESS_SHELL_GLOBS)
    except EmptyEnumeration:
        # This checker has its OWN floor and is contracted to refuse AUDIBLY --
        # `enforce_reach` prints why. Letting the raise through satisfied the
        # exit code and broke the contract (#15962). A git FAILURE still
        # propagates: that is an error, not a finding this checker reports.
        return
    for rel in names:
        if any(part in EXCLUDED_DIR_NAMES for part in rel.split("/")):
            continue
        path = repo_root / rel
        if not rel.endswith(".sh") and not has_shell_shebang(path):
            continue
        yield path
