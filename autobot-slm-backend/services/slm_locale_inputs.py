# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Sync the inputs of the SLM locale generator for the self-sync path (#22744).

The ten non-English SLM locales are untracked build output. ``npm run build:slm`` generates them through
``prebuild:slm`` -> ``scripts/lift_locale_translations.py``, which reads ``autobot-frontend``'s locale files. The
self-sync rsyncs only the ``_SLM_COMPONENTS`` trees, so these two paths would never reach the install root and the
build would fail on the first self-sync after the locales stopped being tracked. This module owns the list and the
rsync that delivers it (kept out of ``api/code_sync.py``, which is over its line ceiling).
"""

from __future__ import annotations

import asyncio
from typing import Optional, Tuple

from autobot_shared.fleet_constants import FLEET_INSTALL_ROOT
from autobot_shared.logging_manager import get_logger
from services.deploy_artifacts import RSYNC_ARCHIVE_ARGS
from services.ssh_utils import ssh_remote_path

logger = get_logger(__name__)

#: Repo-relative paths the generator reads, in addition to the ``_SLM_COMPONENTS`` trees. The ssh/rsync timeout
#: matches ``_rsync_component`` (the same kind of copy).
SLM_LOCALE_INPUTS: Tuple[str, ...] = (
    "scripts/lift_locale_translations.py",
    "autobot-frontend/src/i18n/locales",
)
_RSYNC_TIMEOUT_SECONDS = 120.0


def _rsync_inputs_cmd(repo_path: str, source_user: str, source_ip: str, ssh_key: Optional[str]) -> list[str]:
    """rsync argv copying each ``SLM_LOCALE_INPUTS`` path to the same relative path under the install root.

    ``/./`` anchors ``--relative`` at the repo root, so only the named path is created below the install root
    (``--mkpath`` makes the parents). ``--delete`` acts only inside the synced locales directory. A local source
    (``ssh_key`` is None) needs no ssh.
    """
    cmd = ["rsync", *RSYNC_ARCHIVE_ARGS, "--relative", "--mkpath", "--delete", "--no-group", "--no-owner"]
    if ssh_key is None:
        sources = [f"{repo_path}/./{rel}" for rel in SLM_LOCALE_INPUTS]
    else:
        cmd.extend(["-e", f"ssh -i {ssh_key} -o StrictHostKeyChecking=accept-new", "--rsync-path=sudo rsync"])
        sources = [ssh_remote_path(source_user, source_ip, f"{repo_path}/./{rel}") for rel in SLM_LOCALE_INPUTS]
    return [*cmd, "--", *sources, f"{FLEET_INSTALL_ROOT}/"]


async def sync_slm_locale_inputs(repo_path: str, source_user: str, source_ip: str, ssh_key: Optional[str]) -> bool:
    """Copy the generator and its translation source from the code source; False (logged) when it fails."""
    cmd = _rsync_inputs_cmd(repo_path, source_user, source_ip, ssh_key)
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=_RSYNC_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        logger.error("SLM self-sync: rsync of the locale inputs timed out")
        return False
    except Exception as exc:
        logger.error("SLM self-sync: rsync of the locale inputs failed: %s", exc)
        return False
    if proc.returncode != 0:
        output = stdout.decode("utf-8", errors="replace")[:500]
        logger.error("SLM self-sync: rsync of the locale inputs failed: %s", output)
        return False
    logger.info("rsync succeeded for the SLM locale inputs")
    return True
