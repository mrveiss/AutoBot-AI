# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Canonical project-root resolution for Python code (#13149).

Every call site used to paste the shell placeholder
``"${AUTOBOT_PROJECT_ROOT:-/opt/autobot/code_source}"`` into a Python string
literal. Python does not expand shell syntax inside string literals, so those
paths resolved to a *literal directory name* — reads missed and ``mkdir``
either failed on the missing parent or created a junk tree actually named
``${AUTOBOT_PROJECT_ROOT:-``.

That defect was fixed once for ``sys.path`` manipulation (#4945) and once for a
single shell script (#13092), but neither fix propagated, because there was no
shared way to ask "where is the project root?". This module is that way.

Deliberately **stdlib-only**. ``autobot_shared.ssot_config`` is the natural home
for the logic and already owned it, but importing it pulls in pydantic and
builds every settings model — far too heavy for the standalone tooling scripts
that make up most of the call sites, and a circular import for
``ssot_config`` itself. ``ssot_config`` now delegates here, so there is exactly
one implementation rather than two that can drift.
"""

from __future__ import annotations

import functools
import hashlib
import os
import subprocess  # nosec B404  # git plumbing, fixed argv, no shell
import tempfile
import warnings
from collections.abc import Callable, Mapping
from pathlib import Path

#: Markers that identify a source checkout root and nothing below it. Both must
#: be present: ``autobot_shared`` alone also matches the package directory's own
#: parent in some layouts, and ``.git`` alone would match an unrelated repo if
#: this package were ever vendored into one.
#:
#: ``.git`` is tested with ``exists()`` rather than ``is_dir()`` on purpose — in
#: a ``git worktree`` it is a *file* pointing at the real git directory, and
#: this repository's whole workflow runs from worktrees.
CHECKOUT_MARKERS = (".git", "autobot_shared")

#: Prefix of the component directories a deployed install places beside
#: ``autobot_shared`` (``autobot-backend``, ``autobot-npu-worker``, ...).
#:
#: A PREFIX, not a list of names. The first version of this enumerated four
#: components and would have left a node carrying only, say, ``autobot-npu-worker``
#: unable to resolve — precisely the minimal fleet nodes most likely to hit it.
#: This install alone has twelve such directories, and the set grows with every
#: new component (#14624).
INSTALL_COMPONENT_PREFIX = "autobot-"

#: Environment variable naming an explicit project root. This is the same name
#: the shell scripts honour, so exporting it once governs both languages.
PROJECT_ROOT_ENV = "AUTOBOT_PROJECT_ROOT"

#: Set to ``1`` by a test fixture that names a checkout-shaped throwaway tree on purpose (#18101).
PROJECT_ROOT_FIXTURE_ENV = "AUTOBOT_PROJECT_ROOT_FIXTURE"

#: Environment variable naming an explicit deployed-install location. Distinct
#: from ``PROJECT_ROOT_ENV``: this one is read only as the last resort, after
#: the walk in step 2 has found neither a ``.env`` nor a checkout.
BASE_DIR_ENV = "AUTOBOT_BASE_DIR"


class ProjectRootUndeterminable(RuntimeError):
    """No override, ``.env`` or checkout marker identifies the project root.

    #14544: this module used to answer that question with a hardcoded
    ``/opt/autobot`` guess. A wrong-but-plausible path is exactly how 18
    ``sys.path`` bootstraps silently imported the live deployed install
    instead of the checkout under test, and stayed invisible for as long as
    they did — the guess always looked like a working answer. Raising here
    forces every caller to say explicitly where it is running (via
    ``AUTOBOT_PROJECT_ROOT`` or ``AUTOBOT_BASE_DIR``) instead of getting one
    handed to it silently.
    """


class ProjectRootOverrideMismatch(RuntimeError):
    """``AUTOBOT_PROJECT_ROOT`` names checkout B while this code runs from checkout A (#18101).

    Every guard and test would then read B and could pass without looking at A. NOT a subclass of
    :class:`ProjectRootUndeterminable`, so a ``project_root_or()`` fallback cannot swallow it.
    """


def is_checkout_root(path: Path) -> bool:
    """True when *path* looks like the root of a source checkout."""
    return all((path / marker).exists() for marker in CHECKOUT_MARKERS)


def is_install_root(path: Path) -> bool:
    """True when *path* looks like a deployed install root (#14624).

    A deployed install satisfies none of the other arms, which took down a live
    SLM backend: `/opt/autobot` has no `.git` (so `is_checkout_root` is False,
    correctly — it is not a checkout) and no top-level `.env` either, because
    the per-component files live one level down (`autobot-backend/.env`,
    `autobot-ai-stack/.env`, ...). `resolve_project_root` therefore raised on
    import and uvicorn exited 1 in a restart loop.

    The deployment does normally set ``AUTOBOT_PROJECT_ROOT`` — the unit
    template renders it — but the raise then depends on every host's systemd
    unit being current, and the host this was found on had one from two months
    earlier. A resolution that only works where deployed state is fresh is not
    a resolution; this arm makes the layout recognisable on its own terms.

    Deliberately narrow, and NOT a relaxation of ``CHECKOUT_MARKERS``: those
    require both markers for reasons that still hold (see their comment). An
    install is identified by `autobot_shared` sitting beside at least one
    deployed component directory — a shape a package's own parent does not
    have, and one that never appears above a checkout or worktree root.
    """
    if not (path / "autobot_shared").exists():
        return False
    return any(child.is_dir() and child.name.startswith(INSTALL_COMPONENT_PREFIX) for child in path.iterdir())


def project_root() -> Path:
    """Resolve the project root: explicit env, configured deployment, checkout, install.

    Resolution order, first match wins:

    1. ``AUTOBOT_PROJECT_ROOT`` — an operator saying so outranks any inference,
       and matches what the shell scripts already do.
    2. Walking up from this file, the nearest ancestor that either holds a
       ``.env`` (a configured deployment) **or** looks like a source checkout.
    3. ``AUTOBOT_BASE_DIR`` — an operator naming the deployed install
       explicitly. There is no further, unconditional fallback: on a real
       checkout or a real install, step 1 or step 2 always resolves first
       (an install always carries a ``.env``), so reaching here at all means
       the environment is too broken to place. Raises
       :class:`ProjectRootUndeterminable` rather than guessing (#14544).

    Step 2 is a *single* walk on purpose, and a checkout root is a hard
    boundary. The two-pass form — all ancestors for ``.env``, then all
    ancestors for the checkout markers — looks equivalent and is not: this
    repository's worktrees live at ``<main-tree>/.worktrees/<name>/`` and are
    git-ignored, so a worktree has no ``.env`` of its own. The ``.env`` pass
    would climb straight past the worktree root and match the **main tree's**
    ``.env``, resolving every worktree's project root to the main checkout.
    Since the whole workflow runs from worktrees, that pointed each one's
    config, log and results paths at another tree (#13149).

    Stopping at the first checkout root also bounds the walk correctly for the
    deployment case: an install has a ``.env`` and no ``.git``, so it matches on
    the ``.env`` arm before any checkout marker is ever seen.

    Deliberately **not** cached. Caching looks free — the answer rarely changes
    within a process — but it silently defeats any caller that sets
    ``AUTOBOT_PROJECT_ROOT`` or ``AUTOBOT_BASE_DIR`` after the first call, which
    is exactly what the drift detector's own fallback test does. The walk is a
    handful of ``stat`` calls against a short ancestor chain; hidden state is
    the more expensive of the two.

    An override naming a *different checkout* than the one this file sits in raises
    :class:`ProjectRootOverrideMismatch` unless ``AUTOBOT_PROJECT_ROOT_FIXTURE=1`` (#18101). An
    override naming a non-checkout is honoured by design: a host's code_source checkout runs with
    the service env, whose override names the install (no ``.git``), and that must keep resolving.
    """
    return resolve_project_root(Path(__file__).resolve())


#: Environment variable naming the code_source checkout. The alias ``PathConfig.code_source_dir``
#: reads; read directly here for the same reason as ``BASE_DIR_ENV`` (callers that run before
#: ``ssot_config`` can be imported).
CODE_SOURCE_ENV = "AUTOBOT_CODE_SOURCE"

#: The infrastructure tree's directory name, in a checkout, in code_source and (stale) beside the install.
INFRASTRUCTURE_DIR_NAME = "autobot-infrastructure"


def infrastructure_dir(
    code_source: Path | None = None, base_dir: Path | None = None, fallback_root: Path | None = None
) -> Path:
    """Where ``autobot-infrastructure/`` is read from: code_source's copy, else the install's (#20578).

    On a deployed host the SLM updates ``<code_source>/autobot-infrastructure`` and never the copy
    beside the install (``<base_dir>/autobot-infrastructure``), which stays as the first install
    left it; reading that one yields stale config, scripts and manifests. So code_source wins and
    the install's copy is only for a node with no code_source (a checkout has both equal). With
    neither present the code_source path is returned, so a caller's "file not found" names the
    place the file belongs rather than the stale one.

    The arguments exist so the order can be exercised on real directories; unset they follow
    ``PathConfig``: ``AUTOBOT_CODE_SOURCE`` else :func:`project_root`, and :func:`install_base_dir`.
    *fallback_root* answers for both when no root is determinable (an import-time caller that must
    not raise names the root it already resolved); without it that raises ``ProjectRootUndeterminable``.
    """
    configured = os.environ.get(CODE_SOURCE_ENV)  # ssot-config-exempt: bootstrap, mirrors PathConfig.code_source_dir
    code_source = code_source or (Path(configured) if configured else _root_or(project_root, fallback_root))
    first = code_source / INFRASTRUCTURE_DIR_NAME
    if first.is_dir():
        return first
    second = (base_dir or _root_or(install_base_dir, fallback_root)) / INFRASTRUCTURE_DIR_NAME
    return second if second.is_dir() else first


def _root_or(resolve: Callable[[], Path], fallback_root: Path | None) -> Path:
    """``resolve()``, or *fallback_root* when that is undeterminable and one was named."""
    try:
        return resolve()
    except ProjectRootUndeterminable:
        if fallback_root is None:
            raise
        return fallback_root


def project_root_or(fallback_root: Path) -> Path:
    """:func:`project_root`, or *fallback_root* itself (the same object) when none is determinable (#19356)."""
    return _root_or(project_root, fallback_root)


def backend_templates_dir(fallback_root: Path | None = None) -> Path:
    """Where the backend's tracked template files live: ``<root>/autobot-backend/resources/templates`` (#18290).

    Derived from :func:`project_root` so a checkout and an install both resolve it, not by counting
    ``parent`` hops from a caller's file. *fallback_root* names the root for an import-time caller
    that must not raise when none is determinable.
    """
    # The component directory is named inline, not as a module constant: a constant naming a tree makes every guard
    # that merely imports this module read as touching the backend (guard_subjects follows module constants, #22805).
    return _root_or(project_root, fallback_root) / "autobot-backend" / "resources" / "templates"


def install_base_dir(when_undeterminable: str | None = None) -> Path:
    """This process's install base: ``AUTOBOT_BASE_DIR``, else :func:`project_root` (#18094).

    The rule ``ssot_config``'s ``path.base_dir`` follows (its env alias, then this as the default),
    stated once here so a bootstrap path that cannot import ``ssot_config`` answers the same way
    instead of restating ``/opt/autobot``.

    *when_undeterminable* is for a caller that runs only on a deployed node and must still answer
    when :func:`project_root` raises :class:`ProjectRootUndeterminable`: it names its own fallback
    explicitly (``fleet_constants.FLEET_INSTALL_ROOT``). With none, the raise propagates -- this
    module still never guesses on anyone's behalf (#14544).
    """
    configured = os.environ.get(BASE_DIR_ENV)  # ssot-config-exempt: bootstrap, ssot_config defaults to this
    if configured:
        return Path(configured)
    return _root_or(project_root, None if when_undeterminable is None else Path(when_undeterminable))


def resolve_project_root(start: Path) -> Path:
    """The resolution itself, walking upward from *start*.

    Split out from :func:`project_root` so the walk can be exercised against a
    temporary directory tree — the entry point is pinned to this file's own
    location and cannot be pointed at a fixture.
    """
    # ssot-config-exempt: bootstrap — this module resolves the root that
    # ssot_config itself needs, so it cannot import config.
    configured = os.environ.get(PROJECT_ROOT_ENV)
    if configured:
        return _refuse_a_foreign_checkout(Path(configured).resolve(), start)

    # #14640 review: an OSError while inspecting a candidate is remembered rather
    # than swallowed. Returning False on a permissions failure still fails loud
    # (nothing else matches, so the raise below fires), but the message would
    # blame an unrecognised layout when the real cause was an unreadable
    # directory that IS the right root. This module already cost one long
    # outage; the diagnosis should not have to be reconstructed twice.
    inspection_errors: list[str] = []

    for parent in [start] + list(start.parents):
        try:
            if (parent / ".env").exists() or is_checkout_root(parent) or is_install_root(parent):
                return parent
        except OSError as exc:
            inspection_errors.append(f"{parent}: {exc.__class__.__name__}: {exc}")

    # ssot-config-exempt: bootstrap self-reference (carried from the
    # implementation this replaced, landed in #13646).
    base_dir = os.environ.get(BASE_DIR_ENV)
    if base_dir:
        return Path(base_dir)

    raise ProjectRootUndeterminable(
        f"cannot determine the project root by walking up from {start}: no "
        f"{PROJECT_ROOT_ENV} override, no {BASE_DIR_ENV} override, and no "
        "ancestor holds a .env or looks like a source checkout "
        f"({', '.join(CHECKOUT_MARKERS)}). Set one of those two environment "
        "variables — a silent guess is the defect this raise replaces (#14544)."
        + (
            "\n\nNote: some candidates could not be inspected, which may be the real "
            "cause rather than an unrecognised layout: " + "; ".join(inspection_errors)
            if inspection_errors
            else ""
        )
    )


#: Git variables a hook exports into every process it starts. With ``GIT_DIR``
#: set and ``GIT_WORK_TREE`` unset — exactly what a ``pre-commit``/``pre-push``
#: hook hands its children — git treats the **current directory** as the work
#: tree, so ``rev-parse --show-toplevel`` answers with wherever the caller
#: happens to be rather than the repository root.
#:
#: The answer is wrong without being an error, which is the whole reason this
#: is a named constant rather than a line inside one caller: a guard that
#: resolves the wrong root reads a different (usually empty) set of files and
#: reports clean. #15018 hit the raising half of that — ``pytest.ini`` read from
#: ``repo_tests/`` and ``FileNotFoundError`` — and #15176 measured the silent
#: half: two pre-commit guards printed their success line having inspected
#: nothing at all.
#:
#: Measured on git 2.34.1 rather than assumed. A hook run in a **git worktree**
#: -- this repository's entire workflow -- is handed
#: ``GIT_DIR=<main>/.git/worktrees/<name>`` with no ``GIT_WORK_TREE``, for both
#: ``pre-commit`` and ``pre-push``; a hook in a plain checkout on that version is
#: handed neither. Git also chdirs the hook to the worktree top level, even when
#: the user ran ``git commit`` from a subdirectory, so the *hook itself* still
#: gets the right answer. What breaks is anything the hook then runs from
#: somewhere else -- a helper passing ``cwd=``, a test module, a CI step
#: invoking a guard directly. That is the whole distance between "correct today"
#: and "correct".
#: The two object-directory variables joined the list in #15783, measured on
#: git 2.34.1 the same way the rest were. In a repository that does NOT contain
#: an object, ``git cat-file -p <sha>`` exits 128 ("Not a valid object name");
#: with either variable pointing at another repository's ``objects``, the same
#: command exits **0 and prints that repository's content**. Both are therefore
#: the ``GIT_DIR`` shape — a wrong answer with a successful exit — and neither
#: is the loud failure they are sometimes assumed to be, which is why both are
#: listed rather than only the one that looks more obviously dangerous.
AMBIENT_GIT_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
)
GIT_IDENTITY_VARS = frozenset(f"GIT_{w}_{p}" for w in ("AUTHOR", "COMMITTER") for p in ("NAME", "EMAIL", "DATE"))


def _refuse_a_foreign_checkout(override: Path, start: Path) -> Path:
    """*override*, unless it is a checkout other than the one *start* sits in (see :func:`project_root`)."""
    own = next((p for p in [start, *start.parents] if is_checkout_root(p)), None)
    foreign = own is not None and own.resolve() != override and is_checkout_root(override)
    # ssot-config-exempt: bootstrap — read before ssot_config can be imported.
    if foreign and os.environ.get(PROJECT_ROOT_FIXTURE_ENV) != "1":
        raise ProjectRootOverrideMismatch(
            f"{PROJECT_ROOT_ENV}={override} names another checkout than the one running ({own}); "
            f"unset it, or set {PROJECT_ROOT_FIXTURE_ENV}=1 for a deliberate test fixture"
        )
    return override


class GitRepoRootUnavailable(RuntimeError):
    """``git rev-parse --show-toplevel`` could not name a repository root.

    Raised rather than returning ``None`` so a caller has to decide what an
    absent root means for it: the tooling scripts exit fatally, the pytest
    guards skip. Both are correct answers; silently continuing with a
    plausible-looking wrong path is not (#14544 records what that costs).
    """


def scrubbed_git_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """*env* (default :data:`os.environ`) minus every :data:`AMBIENT_GIT_VARS` entry.

    Use for **any** git subprocess whose answer depends on the work tree, not
    only ``rev-parse``: ``ls-files`` inherits the same confusion, and so does
    ``status``.

    THE FAMILY THIS ENDS (#15783)
    -----------------------------
    Four independent fixes were written for one defect before anything gated
    it, each correct and local, none of them preventing the next:

    * #13882 / #13983 — ``code_evolution_miner.git_env()``: a crawler reported
      another repository's history.
    * #15176 — two pre-commit guards resolved the wrong root and printed their
      success line having inspected nothing.
    * #15245 / #15303 — the same in shell root resolution.
    * #15777 — a destructive-delete guard's ``git status`` answered about a
      different tree. That one is the sharpest: the others produced a wrong
      *answer*, this produced a wrong *permission*, because a guard that asks
      "is this tree clean?" and hears "yes" about somewhere else does not fail
      — it consents.

    WHOLESALE VS DENYLIST, DECIDED ONCE
    -----------------------------------
    This helper strips the four variables measured to override ``-C``/``cwd=``.
    A caller that also clones, fetches or authenticates has no reason to keep
    the rest either, and may narrow further to every ``GIT_`` name but the commit
    identity -- what ``code_evolution_miner.git_env()`` does, composing this function
    rather than repeating it. What is *not* acceptable is a fifth hand-written
    list: #13882 found one of seven names beside one of nine, both correct for
    the failure already seen and silently short for the next.

    ``tools/lint/check_git_toplevel_env_scrubbed.py`` is the gate that makes a
    sixth recurrence a blocked commit rather than a later incident.
    """
    source = os.environ if env is None else env
    return {key: value for key, value in source.items() if key not in AMBIENT_GIT_VARS}


def strict_git_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """*env* minus **every** ``GIT_`` variable, not only the ambient four.

    :func:`scrubbed_git_env` answers "which repository does git act on"; this
    answers "what else can the environment make git do". They are different
    questions and the second one only matters for a subset of callers -- but
    that subset is the dangerous one:

    * ``GIT_CONFIG_COUNT`` / ``GIT_CONFIG_KEY_n`` / ``GIT_CONFIG_VALUE_n`` set
      arbitrary config for the child, including ``core.sshCommand`` -- which is
      a command git then executes
    * ``GIT_SSH_COMMAND`` and ``GIT_PROXY_COMMAND`` redirect transport. This
      repository already classifies the first as a hijack variable and strips it
      from executed environments (``services/execution/env_sanitizer.py``)
    * ``GIT_NAMESPACE`` silently changes which refs a fetch or push sees

    So anything that fetches, pulls, or resolves refs over a transport uses this
    rather than the ambient scrub (#15783 review, CWE-15). It is a prefix rule,
    not a list, because a denylist of these is the mistake #13882 already made
    once: git gains variables between releases and the list is only ever
    extended one incident at a time.

    :data:`GIT_IDENTITY_VARS` alone survive: who authors a commit is data, never a repository, transport or
    command, and a strict caller that commits must keep an env-supplied identity (#16218, CodeRabbit).
    SSH agent auth is unaffected -- ``SSH_AUTH_SOCK`` is not a ``GIT_`` name.
    """
    kept = scrubbed_git_env(env).items()
    return {key: value for key, value in kept if not key.startswith("GIT_") or key in GIT_IDENTITY_VARS}


def hardened_clone_args() -> list[str]:
    """Git arguments (after ``git``) for cloning an UNTRUSTED repository (#19080).

    Ends at the ``clone`` options; the caller appends ``--branch``, ``--``,
    the URL and the destination. Submodule recursion is switched off with
    ``--no-recurse-submodules``: ``--recurse-submodules=<x>`` takes a PATHSPEC,
    so ``=no`` would populate a submodule at the path ``no``. Local and ``ext``
    transports are refused, and the clone cannot run hooks or an fsmonitor.
    One home for these flags: plugin installs and both skill importers use it.
    """
    return [
        "-c",
        "protocol.file.allow=never",
        "-c",
        "protocol.ext.allow=never",
        "-c",
        "submodule.recurse=false",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "core.fsmonitor=false",
        "clone",
        "--depth=1",
        "--no-tags",
        "--no-recurse-submodules",
    ]


def git_repo_root(start: Path | str | None = None) -> Path:
    """Repository root containing *start*, asked of git with the environment scrubbed.

    *start* is the directory the question is asked from (default: the process
    working directory). It selects which checkout answers — this repository's
    workflow runs from worktrees, so "the repository root" is genuinely
    caller-relative — while :data:`AMBIENT_GIT_VARS` scrubbing is what stops an
    inherited hook environment from turning that directory into the answer.

    Deliberately git-driven rather than :func:`project_root`: every caller here
    goes on to run ``git ls-files`` against the result, so the root and the file
    enumeration must come from the same checkout. Resolving the root by walking
    for markers and then enumerating with git is two answers that can disagree.

    Raises:
        GitRepoRootUnavailable: git is absent, failed, or named nothing.
    """
    try:
        result = subprocess.run(  # nosec B603 B607  # fixed argv, no shell
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=None if start is None else str(start),
            env=scrubbed_git_env(),
            check=False,
        )
    except OSError as exc:  # git not installed, or *start* is not a directory
        raise GitRepoRootUnavailable(f"could not run git rev-parse: {exc}") from exc
    if result.returncode != 0 or not result.stdout.strip():
        raise GitRepoRootUnavailable(f"git rev-parse --show-toplevel exit {result.returncode}: {result.stderr.strip()}")
    return Path(result.stdout.strip())


def git_common_dir(start: Path | str | None = None) -> Path:
    """The ``.git`` directory shared by every worktree of the checkout containing *start*.

    Unlike :func:`git_repo_root` -- deliberately worktree-relative, since each
    worktree's own config/log/results state must not collide with another's
    (#13149) -- some state genuinely IS shared: a lock file, or a cache keyed
    to something that lives outside any one worktree (a database collection,
    a remote service). ``git rev-parse --git-common-dir`` is that one location,
    resolvable identically from any worktree of the same checkout (#16934).

    Raises:
        GitRepoRootUnavailable: git is absent, failed, or named nothing.
    """
    try:
        result = subprocess.run(  # nosec B603 B607  # fixed argv, no shell
            ["git", "rev-parse", "--git-common-dir"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=None if start is None else str(start),
            env=scrubbed_git_env(),
            check=False,
        )
    except OSError as exc:
        raise GitRepoRootUnavailable(f"could not run git rev-parse: {exc}") from exc
    if result.returncode != 0 or not result.stdout.strip():
        raise GitRepoRootUnavailable(
            f"git rev-parse --git-common-dir exit {result.returncode}: {result.stderr.strip()}"
        )
    common_dir = Path(result.stdout.strip())
    # A relative answer is relative to *start* (or the cwd), not to wherever
    # the caller resolves paths against next.
    if not common_dir.is_absolute():
        common_dir = (Path(start) if start is not None else Path.cwd()) / common_dir
    return common_dir.resolve()


#: Points regenerable caches somewhere an operator chose, e.g. a deploy's cache dir (#19553).
CACHE_DIR_ENV = "AUTOBOT_CACHE_DIR"
_HERE = Path(__file__).resolve().parent


@functools.lru_cache(maxsize=1)
def _this_checkout() -> Path | None:
    """The working tree this code runs from, or None for an install with no ``.git``."""
    try:
        return git_repo_root(_HERE).resolve()
    except GitRepoRootUnavailable:
        return None


def _inside_the_code(path: Path) -> bool:
    """True when *path* sits in this code's checkout or project tree -- where a cache must never go."""
    homes = [_this_checkout()]
    try:
        homes.append(project_root().resolve())
    except ProjectRootUndeterminable:
        pass
    return any(home is not None and path.is_relative_to(home) for home in homes)


def _cache_candidates() -> list[Path]:
    """Absolute candidates in precedence order; a relative value is ignored, as the XDG spec requires."""
    xdg = os.environ.get("XDG_CACHE_HOME")
    raw = [os.environ.get(CACHE_DIR_ENV), xdg and os.path.join(xdg, "autobot"), "~/.cache/autobot"]
    expanded = [Path(value).expanduser() for value in raw if value]
    return [path.resolve() for path in expanded if path.is_absolute()]


def cache_root() -> Path:
    """Where regenerable caches live: never inside a checkout or the deployed code (#19553).

    ``AUTOBOT_CACHE_DIR``, else ``$XDG_CACHE_HOME/autobot``, else ``~/.cache/autobot``;
    a candidate inside this code's checkout or project tree is skipped. The last resort is a
    temp directory, with a warning: a reboot empties it, so a deploy should set the variable.
    """
    for candidate in _cache_candidates():
        if not _inside_the_code(candidate):
            return candidate
    fallback = Path(tempfile.gettempdir()) / "autobot-cache"
    warnings.warn(f"no cache dir outside the code tree; using {fallback} -- set {CACHE_DIR_ENV}", RuntimeWarning)
    return fallback


@functools.lru_cache(maxsize=None)
def _checkout_key(start: str) -> str:
    """One key per checkout (shared by its worktrees) or per install, computed once per process."""
    try:
        anchor = git_common_dir(start)
    except GitRepoRootUnavailable:
        try:
            anchor = project_root()
        except ProjectRootUndeterminable:
            return "install"
    return hashlib.sha256(str(anchor.resolve()).encode("utf-8")).hexdigest()[:16]


def shared_cache_path(*parts: str, start: Path | str | None = None) -> Path:
    """``cache_root()/<checkout key>/*parts``: one location per checkout, shared by its worktrees (#16934).

    The key comes from where THIS CODE lives (or *start*), never the process cwd, so a service
    started from ``/`` and a shell in the checkout agree. Nothing resolves inside the code (#19553).
    """
    return cache_root().joinpath(_checkout_key(str(start or _HERE)), *parts)
