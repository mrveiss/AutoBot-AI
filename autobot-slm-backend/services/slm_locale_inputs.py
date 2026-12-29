# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Sync the inputs of the SLM locale generator for the self-sync path (#22744).

The ten non-English SLM locales are untracked build output. ``npm run build:slm`` generates them through its entry
point, ``autobot-slm-frontend/scripts/gen-locales.sh``, which reads ``autobot-frontend``'s locale files and owns the
interpreter choice. The self-sync rsyncs only the ``_SLM_COMPONENTS`` trees, so the generator's other inputs would
never reach the install root. The list of them is NOT kept here: it is ``scripts/locale-inputs.txt`` in the frontend
package -- the one declaration the build entry point, the ansible task and the shell syncs read too. This module
reads it from the install root (the component rsync has just delivered it) and owns the rsync that copies the paths
(kept out of ``api/code_sync.py``, which is over its line ceiling).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional, Sequence, Tuple

from autobot_shared.fleet_constants import FLEET_INSTALL_ROOT
from autobot_shared.logging_manager import get_logger
from autobot_shared.subprocess_reap import kill_and_reap
from services.deploy_artifacts import RSYNC_ARCHIVE_ARGS
from services.ssh_utils import ssh_remote_path

logger = get_logger(__name__)

#: The ssh/rsync timeout matches ``_rsync_component`` (the same kind of copy).
_RSYNC_TIMEOUT_SECONDS = 120.0
_DECLARATION = ("autobot-slm-frontend", "scripts", "locale-inputs.txt")


def validate_locale_input(entry: str) -> str:
    """*entry* when it is a safe repo-relative path; ValueError otherwise.

    Same rules as ``locale_input_valid`` in ``autobot-slm-frontend/scripts/locale-inputs-lib.sh``: no empty entry, no
    absolute path, no leading ``-``, no ``.`` or ``..`` segment.
    """
    if not entry or entry.startswith(("/", "-")) or {".", ".."} & set(entry.split("/")):
        raise ValueError(f"invalid locale input entry {entry!r} in locale-inputs.txt")
    return entry


def read_slm_locale_inputs(install_root: Optional[str] = None) -> Tuple[str, ...]:
    """The repo-relative paths declared in ``locale-inputs.txt`` (blank lines and ``#`` comments skipped)."""
    root = install_root or FLEET_INSTALL_ROOT
    text = Path(root, *_DECLARATION).read_text(encoding="utf-8")
    lines = (line.strip() for line in text.splitlines())
    return tuple(validate_locale_input(line) for line in lines if line and not line.startswith("#"))


def _rsync_inputs_cmd(
    repo_path: str, source_user: str, source_ip: str, ssh_key: Optional[str], inputs: Sequence[str]
) -> list[str]:
    """rsync argv copying each of *inputs* to the same relative path under the install root.

    ``/./`` anchors ``--relative`` at the repo root, so only the named path is created below the install root
    (``--mkpath`` makes the parents). ``--delete`` acts only inside the synced locales directory. A local source
    (``ssh_key`` is None) needs no ssh.
    """
    cmd = ["rsync", *RSYNC_ARCHIVE_ARGS, "--relative", "--mkpath", "--delete", "--no-group", "--no-owner"]
    if ssh_key is None:
        sources = [f"{repo_path}/./{rel}" for rel in inputs]
    else:
        cmd.extend(["-e", f"ssh -i {ssh_key} -o StrictHostKeyChecking=accept-new", "--rsync-path=sudo rsync"])
        sources = [ssh_remote_path(source_user, source_ip, f"{repo_path}/./{rel}") for rel in inputs]
    return [*cmd, "--", *sources, f"{FLEET_INSTALL_ROOT}/"]


async def _run_rsync(cmd: Sequence[str]) -> Tuple[Optional[int], bytes]:
    """Run *cmd*; on timeout or cancellation the child is killed and reaped before the exception propagates."""
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=_RSYNC_TIMEOUT_SECONDS)
    except BaseException:
        await kill_and_reap(proc)
        raise
    return proc.returncode, stdout


async def sync_slm_locale_inputs(repo_path: str, source_user: str, source_ip: str, ssh_key: Optional[str]) -> bool:
    """Copy the generator and its translation source from the code source; False (logged) when it fails.

    It writes into other components' directories, so it takes them first; one that is in use fails it (#23746).
    """
    from api._tree_copies import copy_window  # lazy: the record of running copies belongs to the api layer

    try:
        inputs = read_slm_locale_inputs()
        cmd = _rsync_inputs_cmd(repo_path, source_user, source_ip, ssh_key, inputs)
        trees = {Path(FLEET_INSTALL_ROOT, entry.split("/", 1)[0]) for entry in inputs}
        async with copy_window(trees, "the copy of the locale inputs"):
            returncode, stdout = await _run_rsync(cmd)
    except asyncio.TimeoutError:
        logger.error("SLM self-sync: rsync of the locale inputs timed out")
        return False
    except Exception as exc:
        logger.error("SLM self-sync: rsync of the locale inputs failed: %s", exc)
        return False
    if returncode != 0:
        output = stdout.decode("utf-8", errors="replace")[:500]
        logger.error("SLM self-sync: rsync of the locale inputs failed: %s", output)
        return False
    logger.info("rsync succeeded for the SLM locale inputs")
    return True
