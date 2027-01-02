# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A reach floor computed from the base commit, not committed as a literal (#19676).

A committed ``floor=`` pins a guard against a population (all tracked Python, say) that
moves whenever any file is added, so unrelated PRs went stale on it and trains carried
re-pin commits across many test files (#19673). The floor has to come from somewhere the
PR under test cannot move. Running the PR's own ``discover`` over the base tree is not that:
a narrowed glob or filter shrinks the base count by the same amount, and the floor follows it
down. So the base population is measured by the BASE's declaration -- the guard module as it
was at the base commit, imported from the base tree in a separate ``python -I`` process:

    floor = population the base's declaration finds at the base - skips - growth

which is the bottom of the window a pinned floor had to sit in, so the meaning is kept: the
PR may shrink the population by up to ``growth``, and ``completed()`` must still reach the
floor. The base is the one :func:`repo_tests._ratchet_base.base_commit` resolves. A base that
cannot be read or measured raises :class:`BaseUnavailable`, never a pass. A declaration the
base does not have (a guard new in this PR) is refused the same way: pin ``floor=`` until it
lands.

The base tree is one directory per base commit in a private per-user cache under the system temp
dir, shared by every xdist worker and concurrent run: built once under a file lock from
``git archive`` into a temp dir and renamed into place, so it is never half-built and never a
registered ``git worktree`` (#20875). SIGTERM removes this process's partial builds; trees for other
commits are pruned after a TTL. A guard #19676 keeps on a fixed floor by design, whose computed floor
would be zero or less, or that the owner pinned mid-window (#23154) keeps an explicit ``floor=``; it is
listed with its own reason in :data:`PINNED_BY_DESIGN`, which ``reach_base_floor_19676_test`` holds to
pinned declarations.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import FrameType
from typing import TYPE_CHECKING, Any

from repo_tests._paths import repo_root
from repo_tests._ratchet_base import BaseUnavailable, base_commit

from autobot_shared.logging_manager import get_logger
from autobot_shared.paths import scrubbed_git_env

if TYPE_CHECKING:
    from repo_tests._reach import Reach

logger = get_logger(__name__)

REPO_ROOT = repo_root()
TREE_PREFIX = "autobot-reach-base-"
#: Env var naming the cache directory that holds the base trees; default is under the system temp dir.
CACHE_DIR_ENV = "AUTOBOT_REACH_BASE_CACHE_DIR"
#: Bumped whenever the tree's layout changes; it is part of the directory name, so a tree built in an
#: older layout (say, without the git index) is never reused for the same commit -- it is built afresh.
TREE_FORMAT = 3
#: A tree for another commit (or a partial build) untouched for this long is pruned on the next use.
_STALE_AFTER_S = int(os.environ.get("AUTOBOT_REACH_BASE_TTL_S", str(6 * 3600)))

#: Declarations that keep a literal ``floor=`` for good (#19676); the repin script never unpins them. Every
#: other declaration is measured at the base; a guard new in its PR pins until the next repin workflow run
#: unpins it, once its computed floor reaches the pin (#23582). Four sources, each entry says which:
#:
#: * "named in #19676": the issue's comment 6624200387 lists fixed-floor guards kept on purpose because
#:   "growth >= population, so a computed floor would be zero or less". Of its 11, the 8 below meet that
#:   premise at base 47c98a335e (``git ls-tree`` plus the guard's own matcher, 2026-11-30); each entry states
#:   its population (N) and growth (G). The other 3 did not (N-G positive) and compute their floor.
#: * browser-worker is the one entry here for the arithmetic itself: its computed floor is below zero.
#: * "owner 2026-12-14": six guards the owner chose to pin rather than compute (#23154, #22110), each at
#:   max(its pin, mid-window) so none is lowered; each entry states the population measured that day.
#: * "shared constant": the floor is a constant other code enforces, so the script cannot remove it (#23800).
PINNED_BY_DESIGN: dict[str, str] = {
    "chromadb-compose-services": (
        "named in #19676 (comment 6624200387); N=2 G=2: the computed floor is 0, as the issue states"
    ),
    "chromadb-compose-port-sites": (
        "named in #19676 (comment 6624200387); N=1 G=2: the computed floor is -1, as the issue states"
    ),
    "dpkg-list-call-sites": (
        "named in #19676 (comment 6624200387); N=3 G=3: the computed floor is 0, as the issue states "
        "(the guard's own comment says 4; at the base install.sh no longer has a dpkg list line)"
    ),
    "git-repo-root-call-site-files": (
        "named in #19676 (comment 6624200387); N=10 G=10: the computed floor is 0, as the issue states"
    ),
    "gateway-adapter-package-scan": (
        "named in #19676 (comment 6624200387); N=28 G=30: the computed floor is -2, as the issue states"
    ),
    "post-sync-branch-functions": (
        "named in #19676 (comment 6624200387); N=4 G=4: the computed floor is 0, as the issue states"
    ),
    "slm-scripts-importing-services": (
        "named in #19676 (comment 6624200387); N=1 G=20: the computed floor is -19, as the issue states"
    ),
    "windows-install-scripts-stage-constraints-19681": (
        "named in #19676 (comment 6624200387); N=2 G=2: the computed floor is 0, as the issue states"
    ),
    "browser-worker-one-manifest-21852": (
        "not named in #19676; pinned because its computed floor is below zero: N=5 G=10, 5 - 10 = -5"
    ),
    "ci-pool-setup-action-builtin-cache": (
        "owner 2026-12-14: pinned, not computed, never lowered (#23154, #22110); 15 measured 2026-12-14"
    ),
    "ci-sidepiece-every-job-workflows": (
        "owner 2026-12-14: pinned, not computed, never lowered (#23154, #22110); 83 measured 2026-12-14"
    ),
    "ci-sparse-checkout-cone-mode": (
        "owner 2026-12-14: pinned, not computed, never lowered (#23154, #22110); 99 measured 2026-12-14"
    ),
    "ci-trusted-sidepiece-all-workflows": (
        "owner 2026-12-14: pinned, not computed, never lowered (#23154, #22110); 82 measured 2026-12-14"
    ),
    "double-load-static-sources": (
        "owner 2026-12-14: pinned mid-window, not computed (#23154, #22110); 4461 measured 2027-01-02"
    ),
    "import-cycle-edges": (
        "owner 2026-12-14: pinned mid-window, not computed (#23154, #22110); 37141 measured 2027-01-01"
    ),
    "env-fallback-read-sites-18094": (
        "shared constant: tools/lint/check_env_forks.py enforces FORK_READ_FLOOR in the pre-commit hook, so an "
        "outgrown value must still be reported (#23800)"
    ),
}

_TREE: dict[str, Path] = {}
#: Temp build dirs this process created and has not yet renamed into place; SIGTERM removes only these.
_PARTIAL: set[Path] = set()
_PREVIOUS_HANDLER: dict[int, Any] = {}
_BASE_COUNT: dict[str, int] = {}
_BASE_FAILED: dict[str, str] = {}

#: Runs in the base tree: imports each declaring module from there and prints what the base's
#: declarations find. One marker line, so a module that logs to stdout cannot corrupt the answer.
_MEASURE = r"""
import configparser, importlib.util, json, sys
from pathlib import Path
base, wanted = Path(sys.argv[1]), json.loads(sys.argv[2])
ini = configparser.ConfigParser(interpolation=None)
ini.read(base / "pytest.ini", encoding="utf-8")
sys.path[:0] = [str(base / p) for p in ini["pytest"]["pythonpath"].split()]
errors = {}
for name, rel in wanted:
    try:
        spec = importlib.util.spec_from_file_location(name, base / rel)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    except Exception as exc:
        errors[rel] = f"{type(exc).__name__}: {exc}"[:300]
from repo_tests._reach import REGISTRY
counts = {}
for key, reach in REGISTRY.items():
    try:
        counts[key] = len(reach.population(base))
    except Exception as exc:
        errors[key] = f"{type(exc).__name__}: {exc}"[:300]
sys.stdout.write("\nREACH-BASE " + json.dumps({"counts": counts, "errors": errors}) + "\n")
"""


_GIT_TIMEOUT_S = 600
_ARCHIVE_TIMEOUT_S = 600
_MEASURE_TIMEOUT_S = 1800


def _expired(what: str, limit: int) -> BaseUnavailable:
    """The one typed error for a base-side command that outlived its limit (#20731, #21838)."""
    return BaseUnavailable(f"{what} timed out after {limit} s; refusing to compute a floor without the base.")


def _run(what: str, cmd: list[str], *, timeout: int, **kwargs: Any) -> subprocess.CompletedProcess[str]:
    """``subprocess.run`` that turns a hang into ``BaseUnavailable`` naming *what* and the limit."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kwargs)
    except subprocess.TimeoutExpired as exc:
        raise _expired(what, timeout) from exc


def _git(*args: str, cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
    return _run(f"git {args[0]}", ["git", "-C", str(cwd), *args], timeout=_GIT_TIMEOUT_S, env=scrubbed_git_env())


def _cache_root() -> Path:
    """The per-user directory holding every base tree; private to this user, never in the repo."""
    root = Path(os.environ.get(CACHE_DIR_ENV) or Path(tempfile.gettempdir()) / f"{TREE_PREFIX}cache-{os.getuid()}")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.stat().st_uid != os.getuid():
        raise BaseUnavailable(f"{root} is owned by another user; refusing to read a base tree from it.")
    return root


@contextlib.contextmanager
def _locked(root: Path) -> Iterator[None]:
    """Hold the cache's exclusive lock: all xdist workers and concurrent runs queue here."""
    fd = os.open(root / ".lock", os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing the descriptor releases the flock


def _prune(root: Path, keep: Path) -> None:
    """Remove trees for other commits, and partial builds, that nobody has touched for the TTL."""
    for old in root.iterdir():
        if old == keep or not old.is_dir() or time.time() - old.stat().st_mtime <= _STALE_AFTER_S:
            continue
        try:
            shutil.rmtree(old)
        except OSError as exc:  # one unremovable stale tree must not fail an unrelated guard run
            logger.warning("Reach base cache: could not prune %s: %s", old, exc)


def _kill_if_running(proc: subprocess.Popen, expired: threading.Event) -> None:
    """The archive timer's action: a process that already exited is not a timeout, so it is not flagged."""
    if proc.poll() is None:
        expired.set()
        proc.kill()


def _extract(sha: str, into: Path) -> None:
    """Materialise *sha* in *into* from ``git archive``; nothing is registered with git."""
    expired = threading.Event()
    with subprocess.Popen(
        ["git", "-C", str(REPO_ROOT), "archive", "--format=tar", sha],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=scrubbed_git_env(),
    ) as proc:  # fmt: skip
        assert proc.stdout is not None
        timer = threading.Timer(_ARCHIVE_TIMEOUT_S, _kill_if_running, (proc, expired))
        timer.start()
        try:
            with tarfile.open(fileobj=proc.stdout, mode="r|") as archive:
                archive.extractall(into, filter="data")
        except (tarfile.TarError, EOFError, OSError):
            if not expired.is_set():
                raise
        finally:
            timer.cancel()
        stderr = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
    if expired.is_set():
        raise _expired(f"git archive {sha}", _ARCHIVE_TIMEOUT_S)
    if proc.returncode != 0:
        raise BaseUnavailable(f"git archive {sha} failed ({stderr.strip()}); no floor without the base.")


def _index(sha: str, tree: Path) -> None:
    """Give the extracted *tree* its own standalone repository holding *sha*'s index.

    ``git ls-files`` (what every ``discover`` runs) needs one. It borrows the source repository's
    objects through ``alternates`` and records nothing in the source's ``.git/worktrees``.
    """
    objects = _git("rev-parse", "--path-format=absolute", "--git-path", "objects")
    if objects.returncode != 0:
        raise BaseUnavailable(f"cannot locate the object store ({objects.stderr.strip()}).")
    steps = (("init", "--quiet"), ("read-tree", sha), ("update-ref", "--no-deref", "HEAD", sha))
    for i, step in enumerate(steps):
        if i == 1:
            (tree / ".git" / "objects" / "info" / "alternates").write_text(objects.stdout, encoding="utf-8")
        out = _git(*step, cwd=tree)
        if out.returncode != 0:
            raise BaseUnavailable(f"git {step[0]} in the base tree failed ({out.stderr.strip()}).")


def _add_what_the_archive_left_out(tree: Path) -> None:
    """Write the files ``git archive`` skips (``export-ignore`` in .gitattributes) from the *tree*'s index.

    A ``discover`` reads every path ``git ls-files`` names, so a listed file must be there.
    """
    from tools.lint._scan_helpers import tracked_paths  # noqa: PLC0415

    try:
        missing = [name for name in tracked_paths(tree) if not os.path.lexists(tree / name)]
    except RuntimeError as exc:
        raise BaseUnavailable(f"the base tree could not be listed ({exc}).") from exc
    if missing:
        out = _git("checkout-index", "--", *missing, cwd=tree)
        if out.returncode != 0:
            raise BaseUnavailable(f"git checkout-index in the base tree failed ({out.stderr.strip()}).")


def _remove_partials(*_signal_args: object) -> None:
    for partial in list(_PARTIAL):
        shutil.rmtree(partial, ignore_errors=True)
    _PARTIAL.clear()


def _on_sigterm(signum: int, frame: FrameType | None) -> None:
    """Drop this process's partial builds, then let the previous disposition act (default: die)."""
    _remove_partials()
    previous = _PREVIOUS_HANDLER.get(signum, signal.SIG_DFL)
    if callable(previous):
        previous(signum, frame)
        return
    if previous == signal.SIG_IGN:
        return
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)


def _restore_sigterm() -> None:
    """Put back the SIGTERM disposition ``base_tree`` replaced.

    ``signal.signal`` returns None for a handler installed from C, and None cannot be passed back
    to it; the default disposition is the closest one Python can restore.
    """
    previous = _PREVIOUS_HANDLER.pop(signal.SIGTERM)
    signal.signal(signal.SIGTERM, signal.SIG_DFL if previous is None else previous)


def _build(root: Path, sha: str, final: Path) -> None:
    """Extract into a private temp dir, then rename it into place: *final* is never half-built."""
    partial = Path(tempfile.mkdtemp(prefix=".partial-", dir=root))
    _PARTIAL.add(partial)
    try:
        _extract(sha, partial)
        _index(sha, partial)
        _add_what_the_archive_left_out(partial)
        partial.rename(final)
    except BaseException:
        _remove_partials()
        raise
    _PARTIAL.discard(partial)


def base_tree() -> Path:
    """The base commit's tree: one per commit, shared by every worker and run, built once."""
    if "tree" in _TREE:
        return _TREE["tree"]
    sha = base_commit(REPO_ROOT)
    root = _cache_root()
    final = root / f"{TREE_PREFIX}v{TREE_FORMAT}-{sha}"
    can_trap = threading.current_thread() is threading.main_thread()
    with _locked(root):
        if can_trap:
            _PREVIOUS_HANDLER[signal.SIGTERM] = signal.signal(signal.SIGTERM, _on_sigterm)
        try:
            if not final.is_dir():
                _build(root, sha, final)
            os.utime(final)
            _prune(root, keep=final)
        finally:
            if can_trap:
                _restore_sigterm()
    _TREE["tree"] = final
    return final


def _declaring_file(reach: "Reach[Any]") -> str:
    module = sys.modules.get(reach.module)
    path = Path(getattr(module, "__file__", "") or "")
    if not reach.module or not path.is_file():
        raise BaseUnavailable(f"[{reach.name}] its declaring module is unknown, so the base cannot be measured.")
    return str(path.resolve().relative_to(REPO_ROOT))


def _measure_at_base(reaches: list["Reach[Any]"]) -> None:
    """Measure every declaration in *reaches* with the base's own code, in one base process."""
    wanted = sorted({(r.module, _declaring_file(r)) for r in reaches})
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    out = _run(
        "the base measurement",
        [sys.executable, "-I", "-c", _MEASURE, str(base_tree()), json.dumps(wanted)],
        timeout=_MEASURE_TIMEOUT_S, cwd=base_tree(), env=env,
    )  # fmt: skip
    line = next((ln for ln in reversed(out.stdout.splitlines()) if ln.startswith("REACH-BASE ")), None)
    if line is None:
        raise BaseUnavailable(f"measuring the base failed (exit {out.returncode}): {out.stderr.strip()[-800:]}")
    result = json.loads(line[len("REACH-BASE ") :])
    _BASE_COUNT.update(result["counts"])
    for reach in reaches:
        if reach.name not in _BASE_COUNT:
            _BASE_FAILED[reach.name] = result["errors"].get(reach.name) or _declaring_file(reach)


def _unmeasured(same_module_as: "Reach[Any] | None" = None) -> list["Reach[Any]"]:
    """Declarations the base has not been asked about yet: one module's computed ones, or all it can bound."""
    from repo_tests._reach import REGISTRY  # noqa: PLC0415 - _reach imports this module

    return [
        r
        for r in REGISTRY.values()
        if (r.computed or (same_module_as is None and r.bounded_by_base))
        and r.name not in _BASE_COUNT
        and r.name not in _BASE_FAILED
        and (same_module_as is None or r.module == same_module_as.module)
    ]


def prefetch_base() -> None:
    """Measure every registered declaration the base can bound, computed or pinned, in ONE base process.

    For a caller that is about to read most floors (the CI half of ``reach_declarations_test``):
    one process imports the shared dependencies once, where a process per module would repeat them.
    """
    pending = _unmeasured()
    if pending:
        _measure_at_base(pending)


def base_population(reach: "Reach[Any]") -> int:
    """What the BASE's declaration of *reach* finds at the base; measured once per process.

    Only *reach*'s own module is measured with it (#17810). Measuring every registered declaration
    walked all ~200 of them at the base, about 74s, for a caller that needed one floor -- and
    ``reach_declarations_test`` registers them all at import, so any reach test in its session paid it.
    """
    if reach.name not in _BASE_COUNT and reach.name not in _BASE_FAILED:
        pending = _unmeasured(reach)
        _measure_at_base(pending if reach in pending else [*pending, reach])
        if reach.name not in _BASE_COUNT:
            # The base process loaded only the requesting module, so a declaration moved between
            # modules is not found there. Look it up across the whole registry, once, before
            # saying the base lacks it. The name stays in ``_BASE_FAILED`` so this runs once.
            first_error = _BASE_FAILED.pop(reach.name, None)
            prefetch_base()
            if reach.name not in _BASE_COUNT:
                _BASE_FAILED[reach.name] = _BASE_FAILED.get(reach.name) or first_error or reach.module
    if reach.name not in _BASE_COUNT:
        raise BaseUnavailable(
            f"[{reach.name}] the base has no declaration by this name ({_BASE_FAILED.get(reach.name)}): "
            f"a guard new in this PR pins floor= until it lands, then the pin can go "
            f"once the computed floor reaches it (#19676, #23582)."
        )
    return _BASE_COUNT[reach.name]


def computed_floor(reach: "Reach[Any]") -> int:
    """``base population - skips - growth``, the bottom of the pinned-floor window; refuses a non-positive one."""
    floor = base_population(reach) - reach.skips - reach.growth
    if floor <= 0:
        raise BaseUnavailable(
            f"[{reach.name}] the base population leaves a floor of {floor} after skips+growth: that asserts "
            f"nothing. Pin floor= or lower growth."
        )
    return floor


class BaseFloor:
    """Gives :class:`~repo_tests._reach.Reach` its ``floor``: the pinned one, or the base's."""

    name: str
    pinned_floor: int
    growth: int
    min_fraction: float | None

    @property
    def floor(self) -> int:
        """The declared ``floor=`` when one was pinned, else the floor computed from the base.

        A ``min_fraction`` declaration has no count floor at all (its bound is a fraction), so 0.
        """
        if self.pinned_floor or self.min_fraction is not None:
            return self.pinned_floor
        return computed_floor(self)  # type: ignore[arg-type]

    @property
    def computed(self) -> bool:
        """True for a count floor that nothing pinned: there is no constant to go stale."""
        return not self.pinned_floor and self.min_fraction is None

    @property
    def bounded_by_base(self) -> bool:
        """True for a pin that is only a lower bound, because the base's floor can take over from it (#23800).

        Not an equality pin (``growth=0``): there a new item is meant to be a deliberate edit of the number.
        """
        return self.pinned_floor > 0 and self.growth > 0 and self.name not in PINNED_BY_DESIGN

    def base_bound(self) -> int | None:
        """The floor the base gives a pinned declaration; None where the pin must be judged on its own.

        None for a guard pinned by design, and where the base has no usable answer (a new guard, an unreadable
        base). The caller then checks the pin against its window, so a missing base never passes a stale pin.
        """
        if not self.bounded_by_base:
            return None
        try:
            return computed_floor(self)  # type: ignore[arg-type]
        except BaseUnavailable as exc:
            logger.warning("[%s] the pin is checked against its window alone: %s", self.name, exc)
            return None

    def effective_floor(self) -> int:
        """The floor :meth:`verify_floor` holds the sweep to: never below the pin, and rising with the base (#23800)."""
        return max(self.floor, self.base_bound() or 0)
