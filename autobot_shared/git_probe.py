# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Run git so that it cannot be run wrong (#15783).

``scrubbed_git_env()`` is the canonical *value*; this module is the canonical
*call*. The difference matters: a helper you must remember to pass is one a
fifth author forgets, and four independent fixes for one defect
(#13882/#13983, #15176, #15245/#15303, #15777) is the evidence that they do.
Here the scrub is not an argument — there is no spelling of these functions
that inherits the ambient git environment.

The environment is **strict** by default -- every ``GIT_`` variable removed but the commit identity
(``GIT_IDENTITY_VARS``), not only the four that pick the work tree. Callers that fetch, pull or resolve
refs over a transport are the reason (#15783 review, CWE-15): ``GIT_CONFIG_*``
can set ``core.sshCommand``, which git then executes. ``strict=False`` narrows
it back to the ambient scrub and has to be spelled out, so forgetting the
argument yields the safer environment rather than the weaker one.

``argv`` never carries ``"git"``: the subcommand is the first element, so a
call site cannot accidentally address a different binary, and the argv reads
as the git command it is.

Defaults are the shape every converted call site already asked for — captured
output, text mode, UTF-8 — so a conversion drops lines rather than adding
them. Anything unusual still goes through as a keyword.
"""

from __future__ import annotations

import asyncio
import subprocess  # nosec B404  # fixed argv, shell=False, scrubbed env
import weakref
from pathlib import Path
from typing import Any, Sequence

from autobot_shared.env_utils import env_int
from autobot_shared.logging_manager import get_logger
from autobot_shared.paths import scrubbed_git_env, strict_git_env
from autobot_shared.process_group import ProcessGroupSurvivedError, stop_process_group

logger = get_logger(__name__)

#: Ceiling for a probe that would otherwise hang on a lock or a prompt. Env-var
#: backed rather than literal, per the repository's TTL rule.
GIT_PROBE_TIMEOUT_SECONDS = env_int("AUTOBOT_GIT_PROBE_TIMEOUT_SECONDS", 30)


def _reject_env(kwargs: dict[str, Any]) -> None:
    """An ``env=`` here would be the defect this module exists to remove.

    Refused explicitly rather than left to collide with the scrubbed value as a
    duplicate keyword: the TypeError Python raises for that names the argument
    but not the reason, and a caller who wants extra variables wants them
    *added* to the scrub, which is what ``os.environ`` already gives them.
    """
    if "env" in kwargs:
        raise TypeError("run_git/start_git scrub the environment themselves; passing env= would defeat that (#15783)")


def _env_for(strict: bool) -> dict[str, str]:
    """Strict by default: forgetting the argument gives the safer environment."""
    return strict_git_env() if strict else scrubbed_git_env()


def run_git(
    argv: Sequence[str],
    *,
    cwd: str | Path | None = None,
    timeout: float | None = None,
    check: bool = False,
    strict: bool = True,
    **kwargs: Any,
) -> subprocess.CompletedProcess:
    """Run ``git <argv>`` synchronously with the git environment scrubbed.

    ``argv`` excludes the ``git`` itself: ``run_git(["log", "-1"])``.
    """
    _reject_env(kwargs)
    options: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
    }
    options.update(kwargs)
    return _run_in_session(
        ["git", *argv],
        timeout=GIT_PROBE_TIMEOUT_SECONDS if timeout is None else timeout,
        check=check,
        cwd=cwd,
        env=_env_for(strict),
        **options,
    )


def _stop_session(proc: subprocess.Popen) -> bool:
    """Stop git's whole session (git's pid is its group id); False when something survived the kill.

    A survivor is logged, not raised: this runs while a timeout or an interrupt is on its way to the caller,
    which must arrive as itself (#19898).
    """
    try:
        stop_process_group(proc)
    except ProcessGroupSurvivedError as exc:
        logger.error("git was not stopped and may still write into its checkout: %s", exc)
        return False
    return True


def _release(proc: subprocess.Popen, stopped: bool) -> None:
    """``Popen``'s own exit closes the pipes and then waits without limit; after a survivor only close them."""
    if stopped:
        proc.__exit__(None, None, None)
        return
    for pipe in (proc.stdin, proc.stdout, proc.stderr):
        if pipe is not None:
            try:
                pipe.close()
            except OSError as exc:  # must not replace the timeout that is on its way
                logger.debug("closing a pipe of a surviving git failed: %s", exc)


def _run_in_session(
    cmd: list[str], *, timeout: float, check: bool, input: Any = None, capture_output: bool = False, **popen: Any
) -> subprocess.CompletedProcess:
    """``subprocess.run`` with git in its own session, so a timeout ends git AND everything it started (#23263).

    ``subprocess.run`` kills only the direct child on timeout; a ``post-checkout`` hook git started keeps running
    and can write into a checkout the caller has already discarded and recreated. Same contract otherwise: the
    ``TimeoutExpired`` carries what was captured, ``check`` raises ``CalledProcessError``, and any other exception
    (a ``KeyboardInterrupt`` included, which no longer reaches git's own session from a terminal) stops the group
    before it propagates. The stop is ``stop_process_group``'s SIGTERM, then SIGKILL after its grace period.
    """
    _pipe_options(popen, capture_output=capture_output, has_input=input is not None)
    proc = subprocess.Popen(cmd, start_new_session=True, **popen)  # nosec B603 B607  # fixed argv, no shell
    stopped = True
    try:
        out, err = proc.communicate(input, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        stopped = _stop_session(proc)
        exc.output, exc.stderr = _captured_after_stop(proc, timeout)
        raise
    except BaseException:
        stopped = _stop_session(proc)
        raise
    finally:
        _release(proc, stopped)
    if check and proc.returncode:
        raise subprocess.CalledProcessError(proc.returncode, cmd, out, err)
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def _pipe_options(popen: dict[str, Any], *, capture_output: bool, has_input: bool) -> None:
    """The pipe arguments ``subprocess.run`` derives, refusing the same conflicting combinations it refuses."""
    if capture_output:
        if "stdout" in popen or "stderr" in popen:
            raise ValueError("stdout and stderr arguments may not be used with capture_output.")
        popen["stdout"] = popen["stderr"] = subprocess.PIPE
    if has_input:
        if "stdin" in popen:
            raise ValueError("stdin and input arguments may not both be used.")
        popen["stdin"] = subprocess.PIPE


def _captured_after_stop(proc: subprocess.Popen, bound: float) -> tuple[Any, Any]:
    """What git wrote before it was stopped, read for at most *bound* seconds (the caller's own timeout).

    Bounded because a process that left the group (``setsid``, a daemonising hook) can still hold the pipes open;
    reading to EOF would then never return. Past the bound the output is reported as not captured (``None``).
    """
    try:
        return proc.communicate(timeout=bound)
    except subprocess.TimeoutExpired:
        return None, None


def committed_text(commit: str, path: str, *, cwd: str | Path | None = None) -> str:
    """The text of *path* as committed at *commit* (``git show``), never the working tree (#21535).

    The one reader of committed text for the header checks (the train content gate), so they
    decode alike: invalid UTF-8 becomes U+FFFD instead of raising, which a check on the ASCII top of a file survives.
    """
    return run_git(["show", f"{commit}:{path}"], cwd=cwd, check=True, errors="replace").stdout


async def start_git(*argv: str, strict: bool = True, **kwargs: Any) -> asyncio.subprocess.Process:
    """Start ``git <argv>`` asynchronously with the git environment scrubbed.

    Both pipes are captured by default because every call site converted to
    this helper wanted them; ``communicate()`` stays the caller's to await, so
    the streaming shapes are unaffected.
    """
    _reject_env(kwargs)
    options: dict[str, Any] = {
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "start_new_session": True,  # as run_git: its own group, so a kill also stops its hook children
    }
    options.update(kwargs)
    proc = await asyncio.create_subprocess_exec("git", *argv, env=_env_for(strict), **options)
    if options.get("start_new_session"):
        _GROUP_LEADERS.add(proc)  # communicate_git stops its whole group, hook children included
    return proc


# Gits started in their own session: a kill signals the group, so a hook child cannot outlive its git.
_GROUP_LEADERS: "weakref.WeakSet[asyncio.subprocess.Process]" = weakref.WeakSet()


async def _stop_git(proc: asyncio.subprocess.Process) -> None:
    """Kill and reap *proc*; its whole process group when :func:`start_git` gave it its own session.

    Imported here, not at module top: ``subprocess_reap`` reads the settings (pydantic), and the bare-interpreter
    scripts that import this module for ``run_git`` (pipeline-scripts/branch_sync.py, train_content_gate.py) have
    none -- repo_tests/bare_interpreter_git_scripts_16218_test.py holds that line.
    """
    from autobot_shared.subprocess_reap import kill_and_reap  # noqa: PLC0415 (stdlib-only import path, #16218)

    await kill_and_reap(proc, bounded=True, process_group=proc in _GROUP_LEADERS)


def git_verb(argv: Sequence[str]) -> str:
    """The subcommand in *argv*, skipping ``-C <path>`` / ``-c <k=v>`` so a log line names the verb, not a path."""
    args = iter(argv)
    for arg in args:
        if arg in ("-C", "-c"):
            next(args, None)
        elif not arg.startswith("-"):
            return arg
    return "git"


async def communicate_git(
    proc: asyncio.subprocess.Process, verb: str, *, timeout: float | None = None
) -> tuple[bytes, bytes]:
    """``proc.communicate()`` bounded by *timeout* (default ``GIT_PROBE_TIMEOUT_SECONDS``) (#16218 AC3).

    On a timeout the git is killed and reaped (it must not outlive its caller; started with
    ``start_new_session=True`` its whole group goes, so a hook child cannot outlive it either), a warning naming *verb*
    is logged, and ``asyncio.TimeoutError`` is re-raised for the caller to map onto its own failure value.
    A cancelled caller kills and reaps it too, then the cancellation propagates unchanged.
    """
    limit = GIT_PROBE_TIMEOUT_SECONDS if timeout is None else timeout
    try:
        return await asyncio.wait_for(proc.communicate(), timeout=limit)
    except asyncio.TimeoutError:
        logger.warning("git %s timed out after %.1fs; killing it", verb, limit)
        await _stop_git(proc)
        raise
    except asyncio.CancelledError:
        await _stop_git(proc)
        raise
