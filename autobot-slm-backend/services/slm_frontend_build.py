# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Build and atomically publish the SLM frontend for the self-sync-from-code-source
path (#15462).

Extracted out of ``api/code_sync.py`` (#15462 review — build-and-publish logic
does not belong in an API router module, and the module was against its
grandfathered line-count ceiling, #14236).

Mirrors the publish ``roles/_shared/tasks/build_publish_slm_frontend.yml``
performs for the Ansible path (#15430, #15557, #15610): build into a directory
of this build's own, verify it produced a real entry point, and only THEN point
the served ``current`` symlink at it — so a failed or incomplete build never
touches what nginx is currently serving, and a successful one is published by a
single ``rename(2)`` with no instant at which the served path resolves to
nothing. The layout is the contract between the two halves; see that task file
for the full rationale. Every failure is logged loudly
(``logger.error``, never swallowed) and returns ``False`` so the caller
(``api/code_sync.py::_sync_slm_from_code_source``) can fail the whole sync
instead of marking the node up to date and restarting into a bundle that was
never actually published.
"""

from __future__ import annotations

import asyncio
import fcntl
import logging
import os
import re
import shutil
import stat
import subprocess
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator

from autobot_shared.env_utils import env_float, env_float_clamped, env_int_clamped
from autobot_shared.subprocess_reap import communicate_within, kill_and_reap, sudo_argv_within
from services.deploy_artifacts import SLM_FRONTEND_BUILD_PREFIX as _BUILD_PREFIX
from services.deploy_artifacts import SLM_FRONTEND_CURRENT_LINK as _CURRENT_LINK
from services.deploy_artifacts import SLM_FRONTEND_LEGACY_DIR as _LEGACY_DIR
from services.deploy_artifacts import SLM_FRONTEND_LEGACY_PREVIOUS_DIR as _LEGACY_PREVIOUS_DIR
from services.deploy_artifacts import SLM_FRONTEND_PREVIOUS_LINK as _PREVIOUS_LINK
from services.deploy_artifacts import SLM_FRONTEND_PUBLISH_LOCK as _PUBLISH_LOCK
from services.deploy_artifacts import SYSTEMD_UNIT_DIR as _UNIT_DIR
from services.deployed_dir_resolver import get_release_component_dir
from services.process_group import KILL_GRACE_S

logger = logging.getLogger(__name__)

# The build output nginx serves this node's SLM UI from. Resolved through the
# same env-backed helper the rest of the SLM uses (SLM_DEPLOYED_ROOT), never
# hardcoded to an absolute path -- a literal here silently disagrees with any
# install whose deployed root differs. A WRITE: this is a build/publish
# destination, so it goes through get_release_component_dir, never the reader form.
_SLM_FRONTEND_DIR = get_release_component_dir("autobot-slm-frontend")

# Subprocess ceilings. Env-backed rather than magic numbers at the call site:
# npm ci and a Vite build are the slow steps, and an install with a cold cache
# or a slower node legitimately needs longer than this default.
_CHOWN_TIMEOUT_SECONDS = env_float_clamped("SLM_FRONTEND_CHOWN_TIMEOUT_SECONDS", 30.0, min_v=10.0, positive_finite=True)
_NPM_TIMEOUT_SECONDS = env_float("SLM_FRONTEND_NPM_TIMEOUT_SECONDS", 300)
_NGINX_DUMP_TIMEOUT_SECONDS = env_float("SLM_FRONTEND_NGINX_DUMP_TIMEOUT_SECONDS", 15)

# The npm script the SLM frontend builds with: build:slm pins VITE_API_URL=/slm, and a plain `build`
# bakes in the wrong API base. Callers publishing another frontend (the drift resolve's
# user frontend) pass their own script to publish_frontend_build.
_SLM_BUILD_SCRIPT = "build:slm"

# The #15610 layout, spelled the same way on both halves of the publish:
# `dist-<build-id>/` per build, `current` the served symlink, `previous` the
# rollback target. `dist` is the pre-#15610 served directory — never written
# here, only adopted as the first `current` on a node that has not published
# under this layout yet. `dist.previous` is the pre-#15610 rollback target: a
# real directory copy, not a symlink. The `dist-<id>/` pruner in
# _prune_old_builds never matches it (no `dist-` prefix), so it survived
# every publish since the symlink layout landed (#16310).
#
# Defined in services/deploy_artifacts.py, not here, and imported (above):
# that is the dependency-free vocabulary module services/drift_checker.py's
# rsync excludes AND both drift walks already derive their build/deploy-
# artifact patterns from (#11459) — this module is the one place that WRITES
# the layout, but must not be the one place other modules import it FROM, or
# protecting it from a forced resync (#16717) would need drift_checker to
# import this module's asyncio/subprocess/build machinery just to read four
# strings.

# How many build directories survive a publish. Bounded, or the disk grows by
# one bundle per self-sync forever. Env-backed for the same reason the timeouts
# above are: the Ansible half reads `slm_frontend_release_keep` from inventory
# and cannot be read from here, so the two carry the number separately and move
# together.
# Read through `env_int_clamped`, not a bare `int(os.getenv(...))`: this is a
# module-level constant, so a malformed value raises ValueError at IMPORT and
# takes the backend down over a typo in an env file. The clamped reader falls
# back to the default with a warning instead. A floor of 1 also refuses 0,
# which would prune the bundle that was just published (#15610).
_RELEASE_KEEP = env_int_clamped("SLM_FRONTEND_RELEASE_KEEP", 3, 1, 50)

# #22819: seconds a publish waits for another publish of the same frontend root to finish before it
# gives up. The shell and Ansible mirrors read the same variable with the same default. The default
# covers a full `npm ci` plus build (_NPM_TIMEOUT_SECONDS each) running ahead of this one.
_LOCK_WAIT_SECONDS = env_int_clamped("SLM_FRONTEND_PUBLISH_LOCK_WAIT_SECONDS", 900, 1, 3600)
_LOCK_POLL_SECONDS = 0.5


class PublishLockTimeout(RuntimeError):
    """Another publish held the per-root lock for the whole bounded wait (#22819)."""


def _try_flock(fd: int) -> bool:
    """One non-blocking exclusive ``flock``; False while another publish holds it."""
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


async def _take_lock(fd: int, lock_path: Path) -> None:
    """Take the exclusive ``flock`` on *fd*, polling ``LOCK_NB`` until ``_LOCK_WAIT_SECONDS`` elapse.

    A blocking ``flock`` would pin a worker thread with no bound; polling keeps the event loop free and
    gives the deadline. The first attempt is immediate; every retry is preceded by a deadline check and
    the sleep never runs past the deadline, so a lock freed after it is not taken. ``flock(1)`` in the
    shell and Ansible mirrors excludes this on the same file.
    """
    deadline = time.monotonic() + _LOCK_WAIT_SECONDS
    if _try_flock(fd):
        return
    while (remaining := deadline - time.monotonic()) > 0:
        await asyncio.sleep(min(_LOCK_POLL_SECONDS, remaining))
        if time.monotonic() >= deadline:
            break
        if _try_flock(fd):
            return
    msg = f"could not take the frontend publish lock {lock_path} within {_LOCK_WAIT_SECONDS}s"
    logger.error("SLM publish: %s -- `current` untouched (#22819)", msg)
    raise PublishLockTimeout(msg)


@asynccontextmanager
async def _publish_lock(root: Path) -> AsyncIterator[None]:
    """Hold the per-root publish lock for a whole build -> flip -> prune -> legacy-removal run (#22819).

    One lock per frontend root, shared with the shell and Ansible mirrors, so two publishes never
    interleave: a prune cannot delete a build another run is still writing, and ``previous`` stays the
    bundle that was really served before. Closing the descriptor releases the lock, on every exit.
    """
    lock_path = root / _PUBLISH_LOCK
    fd = os.open(lock_path, os.O_RDONLY | os.O_CREAT | os.O_CLOEXEC, 0o660)
    try:
        await _take_lock(fd, lock_path)
        yield
    finally:
        os.close(fd)


def _build_id() -> str:
    """A UTC id that sorts by build time.

    Same shape as the Ansible half's ``date -u +%Y%m%dT%H%M%S%3NZ``, so the two
    publishers' directories interleave in one order and pruning by name is
    pruning by age on a node both have written to.
    """
    now = datetime.now(timezone.utc)
    return f"{now:%Y%m%dT%H%M%S}{now.microsecond // 1000:03d}Z"


def _flip(root: Path, link_name: str, target: str) -> None:
    """Point *link_name* at *target* with a single ``rename(2)``.

    ``os.replace`` over a symlink is the whole fix for #15610: the name goes
    straight from its old target to its new one, so no request can observe it
    resolving to nothing. Unlinking and re-creating the symlink — what
    ``ln -sfn`` and ``Path.symlink_to`` after an ``unlink`` both do — is the
    window this replaced.
    """
    staged = root / f".{link_name}.next"
    if staged.is_symlink() or staged.exists():
        staged.unlink()
    staged.symlink_to(target)
    os.replace(staged, root / link_name)


def _seed_current_from_legacy_dist(root: Path) -> None:
    """Adopt a pre-#15610 ``dist/`` as the first ``current``.

    Runs before the build, not after it: on a node migrating to this layout the
    served path has to resolve from the moment the new nginx config can be
    read, including when the build that follows fails. That is the #15557
    invariant — a failed build leaves the previous bundle serving.
    """
    current = root / _CURRENT_LINK
    if current.is_symlink() or current.exists():
        return
    if (root / _LEGACY_DIR).is_dir():
        current.symlink_to(_LEGACY_DIR)


def _prune_old_builds(root: Path) -> None:
    """Keep the newest ``_RELEASE_KEEP`` bundles, plus whatever is reachable.

    The targets of ``current`` and ``previous`` are excluded by name rather
    than trusted to fall inside the kept window: a rollback points ``current``
    at an older bundle, and deleting the bundle being served is the outage this
    module exists to prevent.
    """
    reachable = {os.readlink(root / name) for name in (_CURRENT_LINK, _PREVIOUS_LINK) if (root / name).is_symlink()}
    builds = sorted(
        (p.name for p in root.iterdir() if p.name.startswith(_BUILD_PREFIX) and p.is_dir() and not p.is_symlink()),
        reverse=True,
    )
    for name in builds[_RELEASE_KEEP:]:
        if name in reachable:
            continue
        try:
            shutil.rmtree(root / name)
        except OSError as exc:
            logger.warning("SLM self-sync: could not prune old bundle %s: %s", name, exc)


def _remove_legacy_previous(root: Path) -> None:
    """Remove the pre-#15610 ``dist.previous/`` rollback dir (#16310).

    Only once ``current`` AND ``previous`` are both the new-layout symlinks --
    the same guard that governs anything else here that could delete: safe to
    remove because nothing under the current or #15610 layouts can still
    resolve a rollback to it.
    """
    if not (root / _CURRENT_LINK).is_symlink() or not (root / _PREVIOUS_LINK).is_symlink():
        return
    legacy = root / _LEGACY_PREVIOUS_DIR
    if not legacy.is_dir() or legacy.is_symlink():
        return
    try:
        shutil.rmtree(legacy)
        logger.info("SLM self-sync: removed legacy %s (#16310)", _LEGACY_PREVIOUS_DIR)
    except OSError as exc:
        logger.warning("SLM self-sync: could not remove legacy %s: %s", _LEGACY_PREVIOUS_DIR, exc)


def _installed_unit_files(unit_dir: Path) -> list[Path]:
    """Every ``*.service`` in *unit_dir* plus its ``*.service.d/*.conf`` drop-ins; raises OSError when unlistable.

    ``os.listdir`` raises on a directory that cannot be read, where ``Path.glob`` can return nothing for
    it, so an unlistable directory is refused rather than read as "no unit names it". A drop-in can
    override ``ExecStart`` or a probe, so it is read like the unit it overrides.
    """
    files: list[Path] = []
    for name in sorted(os.listdir(unit_dir)):
        if name.endswith(".service"):
            files.append(unit_dir / name)
        elif name.endswith(".service.d"):
            files.extend(unit_dir / name / n for n in sorted(os.listdir(unit_dir / name)) if n.endswith(".conf"))
    return files


def _unit_names_legacy_dist(root: Path) -> bool:
    """True when an installed systemd unit still names ``<root>/dist/index.html`` (#15648).

    The pre-#15610 slm-admin-ui health probe was ``test -f <root>/dist/index.html``;
    removing ``dist/`` under a unit that still runs it fails that unit at its next
    start. Every ``*.service`` and its ``*.service.d/*.conf`` drop-ins are read rather than one named
    unit, so the check carries no unit-name list to drift. A unit that cannot be read, or a unit
    directory that does not exist (a mistyped ``SLM_SYSTEMD_UNIT_DIR`` would otherwise
    read as "no unit names it"), counts as a reference: a removal that cannot be
    proven safe is refused.
    """
    needles = {str(root / _LEGACY_DIR / "index.html"), str(root.resolve() / _LEGACY_DIR / "index.html")}
    try:
        if not _UNIT_DIR.is_dir():
            return True
        units = _installed_unit_files(_UNIT_DIR)
    except OSError:
        return True
    for unit in units:
        try:
            text = unit.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return True
        if any(needle in text for needle in needles):
            return True
    return False


def _nginx_config_dump() -> str | None:
    """The effective nginx configuration (``sudo -n nginx -T``), or None when it cannot be read.

    ``nginx -T`` follows every ``include`` (sites-enabled and whatever else this host
    wires in), so no site-config path is spelled here. It must open nginx's logs and
    certificates, so it needs privilege: a backend running without passwordless sudo
    gets None, and the caller refuses the removal. Refusing is the safe outcome.
    """
    try:
        proc = subprocess.run(  # nosec B603 B607  # fixed sudo/nginx argv, no caller input
            ["sudo", "-n", "nginx", "-T"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_NGINX_DUMP_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.returncode == 0 else None


def _nginx_reload() -> bool:
    """Reload nginx (``sudo -n nginx -s reload``) so its workers hold the configuration on disc.

    A run that rendered the site config but failed before its handler reloaded nginx leaves the workers on
    the old root. False (no privilege, a failing reload) refuses the removal.
    """
    try:
        proc = subprocess.run(  # nosec B603 B607  # fixed sudo/nginx argv, no caller input
            ["sudo", "-n", "nginx", "-s", "reload"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_NGINX_DUMP_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def _nginx_serves_legacy_dist(root: Path) -> bool:
    """True when the enabled nginx configuration references ``<root>/dist`` as a path component (#15648).

    ``dist-<id>`` and ``dist.previous`` do not match: the name must not continue with a name
    character. An unreadable configuration counts as a reference. This is what keeps the removal
    from deleting a ``dist/`` nginx is still rooted at, e.g. a run that published but failed
    before the site config was re-rendered.
    """
    dump = _nginx_config_dump()
    if dump is None:
        return True
    prefixes = {str(root), str(root.resolve())}
    pattern = "|".join(re.escape(f"{p}/{_LEGACY_DIR}") for p in sorted(prefixes))
    return re.search(f"(?:{pattern})(?![A-Za-z0-9_.\\-])", dump) is not None


def _is_nonempty_file(path: Path) -> bool:
    """``test -f && test -s``: a regular file with a size above zero (a directory has a nonzero size)."""
    try:
        st = path.stat()
        return stat.S_ISREG(st.st_mode) and st.st_size > 0
    except OSError:
        return False


def _legacy_dist_is_removable(root: Path) -> bool:
    """The state in which nothing can still resolve to the pre-#15610 ``dist/``."""
    current, previous, legacy = root / _CURRENT_LINK, root / _PREVIOUS_LINK, root / _LEGACY_DIR
    if not current.is_symlink() or not previous.is_symlink():
        return False
    if not legacy.is_dir() or legacy.is_symlink():
        return False
    real_legacy = legacy.resolve()
    for link in (current, previous):
        target = link.resolve()
        if target == real_legacy or real_legacy in target.parents:
            return False
    if not _is_nonempty_file(current / "index.html"):
        return False
    return not _unit_names_legacy_dist(root) and not _nginx_serves_legacy_dist(root)


def _remove_legacy_dist(root: Path) -> None:
    """Remove the pre-#15610 ``dist/`` once nothing serves, rolls back to, or probes it (#15648).

    ``dist/`` is build output this publisher owns, the same as ``dist.previous`` and
    ``dist-<id>``. Removed only when ``current`` and ``previous`` are both symlinks that
    resolve elsewhere, ``current`` serves a non-empty ``index.html``, ``dist`` is a real directory,
    no installed unit names it, and the enabled nginx configuration does not reference it
    (``_legacy_dist_is_removable``). nginx is then reloaded, so its workers hold that configuration, before
    the removal. A failure only warns -- the flip has already happened.
    """
    try:
        if not _legacy_dist_is_removable(root):
            return
        if not _nginx_reload():
            logger.warning("SLM self-sync: nginx did not reload; keeping legacy %s (#15648)", _LEGACY_DIR)
            return
        shutil.rmtree(root / _LEGACY_DIR)
        logger.info("SLM self-sync: removed legacy %s (#15648)", _LEGACY_DIR)
    except OSError as exc:
        logger.warning("SLM self-sync: could not remove legacy %s: %s", _LEGACY_DIR, exc)


async def _chown_slm_frontend(frontend_dir: str) -> None:
    """Fix ownership before build — Ansible may have deployed as root (#1624)."""
    proc = await asyncio.create_subprocess_exec(
        *sudo_argv_within(_CHOWN_TIMEOUT_SECONDS, "chown", "-R", "autobot:autobot", frontend_dir),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    await communicate_within(proc, timeout=_CHOWN_TIMEOUT_SECONDS)


async def _run_npm(argv: list[str], frontend_dir: str, timeout: float) -> tuple[int | None, str]:
    """Run an npm command in its own process group; (returncode, output).

    On timeout or cancellation the whole group is killed and reaped before this returns, so the publish
    lock the caller holds is never released while an install or build is still writing (#22819).
    """
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=frontend_dir,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except BaseException:
        await kill_and_reap(proc, process_group=True, terminate_first=True, bounded=True, grace=KILL_GRACE_S)
        raise
    return proc.returncode, stdout.decode(errors="replace")[:2000]


async def _npm_ci_slm_frontend(frontend_dir: str) -> bool:
    """Install exact lockfile deps. False (loudly logged) on failure — never
    silently swallowed, so a broken self-sync can be attributed (#15462)."""
    returncode, output = await _run_npm(["npm", "ci"], frontend_dir, _NPM_TIMEOUT_SECONDS)
    if returncode != 0:
        logger.error("SLM self-sync: npm ci failed (%s): %s", returncode, output)
        return False
    return True


def _build_argv(build_script: str, build_id: str) -> list[str]:
    """The ``npm run`` argv that builds into this build's own ``dist-<id>/`` directory (#15462)."""
    return [
        "npm",
        "run",
        build_script,
        "--",
        "--outDir",
        f"{_BUILD_PREFIX}{build_id}",
        "--emptyOutDir",
    ]


async def _npm_build_slm(
    frontend_dir: str, build_id: str, build_script: str = _SLM_BUILD_SCRIPT, timeout: float | None = None
) -> bool:
    """Build into this build's own directory, never the served path (#15462).

    Mirrors the publish the shared Ansible task file performs (#15430,
    #15610): a build that fails or is interrupted leaves its own directory
    incomplete and `current` pointing exactly where it did, so the
    previously-working bundle keeps serving. Defaults to build:slm
    (VITE_API_URL=/slm) — the SLM UI is served under /slm, and the plain
    `build` script this path used to run bakes in the wrong API base.
    """
    returncode, output = await _run_npm(
        _build_argv(build_script, build_id), frontend_dir, timeout or _NPM_TIMEOUT_SECONDS
    )
    if returncode != 0:
        logger.error("SLM self-sync: frontend build failed (%s) — `current` untouched: %s", returncode, output)
        return False
    return True


def _point_previous_at(root: Path, replaced: str) -> None:
    """Keep the bundle `current` just replaced as ``previous``; a failure is reported, not raised.

    ``current`` has already flipped, so the new bundle IS published. Raising would make the caller report
    an untouched ``current`` and roll back a good publish; only the rollback pointer is stale.
    """
    try:
        _flip(root, _PREVIOUS_LINK, replaced)
    except OSError as exc:
        logger.error(
            "SLM self-sync: the new bundle is published but `%s` was not updated (%s) -- the rollback pointer is stale",
            _PREVIOUS_LINK,
            exc,
        )


async def _publish_build(frontend_dir: str, build_id: str) -> bool:
    """Point `current` at the new bundle, only if it has a real entry point.

    Refuses to publish a build that reports success but produced no
    index.html — the exact live incident (#15462) — and leaves the bundle it
    replaces reachable as `previous`, the rollback target `dist.previous` used
    to be. The publish itself is one rename(2) (#15610).
    """
    root = Path(frontend_dir)
    built_index = root / f"{_BUILD_PREFIX}{build_id}" / "index.html"
    if not built_index.is_file() or built_index.stat().st_size == 0:
        logger.error("SLM self-sync: build has no index.html — refusing to publish (#15462)")
        return False

    def _swap() -> None:
        current = root / _CURRENT_LINK
        replaced = os.readlink(current) if current.is_symlink() else ""
        _flip(root, _CURRENT_LINK, f"{_BUILD_PREFIX}{build_id}")
        if replaced:
            _point_previous_at(root, replaced)
        _prune_old_builds(root)
        _remove_legacy_previous(root)
        _remove_legacy_dist(root)

    await asyncio.to_thread(_swap)
    return True


async def publish_frontend_build(
    frontend_dir: str, build_script: str = _SLM_BUILD_SCRIPT, timeout: float | None = None
) -> bool:
    """Build *frontend_dir* into its own ``dist-<id>/`` and publish it by flipping ``current`` (#15889).

    The one staged publish for every caller that builds a frontend after its dependencies are
    installed: the self-sync's SLM build and the drift resolve's per-component rebuild. A build
    with no outDir writes vite's default ``dist/`` -- a directory nothing serves -- so the
    deploy would report success while the served bundle stayed old. False (loudly logged)
    on any failure, never raising.
    """
    root = Path(frontend_dir)
    try:
        async with _publish_lock(root):
            return await _build_and_publish_locked(frontend_dir, build_script, timeout)
    except Exception as exc:
        logger.error("frontend build of %s failed: %s", frontend_dir, exc)
        return False


async def _build_and_publish_locked(frontend_dir: str, build_script: str, timeout: float | None) -> bool:
    """The build -> flip -> prune -> removal sequence of ``publish_frontend_build``, under its lock (#22819)."""
    build_id = _build_id()
    await asyncio.to_thread(_seed_current_from_legacy_dist, Path(frontend_dir))
    if not await _npm_build_slm(frontend_dir, build_id, build_script, timeout):
        return False
    return await _publish_build(frontend_dir, build_id)


async def build_slm_frontend() -> bool:
    """Build and atomically publish the SLM frontend (#15462).

    Issue #1607: the Ansible path builds the frontend; the self-sync path
    was missing this step, serving stale files. Returns False on any
    failure — loudly logged, never swallowed — so the caller can fail the
    whole sync instead of marking the node up to date and restarting into a
    bundle that was never actually published.
    """
    frontend_dir = _SLM_FRONTEND_DIR
    try:
        # Before the lock, not under it: opening `.publish.lock` (O_CREAT) fails with EACCES on a
        # root-owned tree until the chown repair (#1624) has run. `chown -R` to one owner is idempotent.
        await _chown_slm_frontend(frontend_dir)
        async with _publish_lock(Path(frontend_dir)):
            if not await _install_build_publish_locked(frontend_dir):
                return False
        logger.info("SLM self-sync: frontend build published")
        return True
    except Exception as exc:
        logger.error("SLM self-sync: frontend build failed: %s", exc)
        return False


async def _install_build_publish_locked(frontend_dir: str) -> bool:
    """The install, build, flip, prune and removal run of ``build_slm_frontend``, under its lock (#22819)."""
    build_id = _build_id()
    await asyncio.to_thread(_seed_current_from_legacy_dist, Path(frontend_dir))
    if not await _npm_ci_slm_frontend(frontend_dir):
        return False
    if not await _npm_build_slm(frontend_dir, build_id):
        return False
    return await _publish_build(frontend_dir, build_id)


async def write_slm_deployed_commit_marker(commit: str) -> None:
    """Write .deployed_commit so a self-sync-from-code-source deploy is
    attributable (#15462) — the same marker update-all-nodes.yml writes
    (#12223, #12202). Without it, ``_get_slm_deployed_commit()`` always
    returns None after this path runs and a bad state cannot be identified.
    """
    marker = Path(get_release_component_dir("autobot-slm-backend")) / ".deployed_commit"
    try:
        await asyncio.to_thread(marker.write_text, commit, encoding="utf-8")
    except OSError as exc:
        logger.warning("SLM self-sync: could not write .deployed_commit marker: %s", exc)
