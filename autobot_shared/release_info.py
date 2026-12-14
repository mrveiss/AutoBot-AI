# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one answer to "which release is this tree, and what changed" (#23171).

The release authority is the git tag ``release.yml`` mints (``v<major>.<minor>.<patch>``);
its notes are the per-release file ``changelog/v<version>.md`` the same workflow writes.
Nothing is declared by hand, so nothing can drift from the tag.

* version -- the operator-stamped ``AUTOBOT_OTEL_SERVICE_VERSION`` (the release the
  deployment says it runs, #17821) if set, else the tag that points exactly at ``HEAD``.
  Anything else is **unreleased**: ``version`` is ``None``, never an invented literal.
* commit -- ``git rev-parse HEAD``, else the ``.deployed_commit`` marker deploys write
  into trees that have no ``.git``, else ``None``.

All functions do blocking file/git work; async callers wrap them in ``asyncio.to_thread``.
"""

from __future__ import annotations

import asyncio
import re
import subprocess  # nosec B404  # only the exception type
from dataclasses import dataclass
from pathlib import Path

from autobot_shared.git_probe import run_git
from autobot_shared.logging_manager import get_logger
from autobot_shared.paths import project_root

logger = get_logger(__name__)

#: What the API says when no release version is known; a state, not a version number.
UNRELEASED = "unreleased"
CHANGELOG_DIR = "changelog"
DEPLOYED_COMMIT_MARKER = ".deployed_commit"
#: A changelog section larger than this is cut, so one oversized file cannot bloat an API response.
RELEASE_NOTES_MAX_BYTES = 64 * 1024

_SEMVER = re.compile(r"^\d+\.\d+\.\d+(?:-(?:rc|beta)(?:\.?\d+)*)?$")
_SHA = re.compile(r"^[0-9a-f]{7,64}$")


@dataclass(frozen=True)
class ReleaseInfo:
    """Release version (``None`` = unreleased) and commit (``None`` = unknown) of one tree."""

    version: str | None
    commit: str | None

    @property
    def label(self) -> str:
        """The version, or ``"unreleased"``."""
        return self.version or UNRELEASED


def normalize_version(raw: str | None) -> str | None:
    """``v0.11.0`` / ``0.11.0`` -> ``0.11.0``; anything that is not a release version -> ``None``."""
    version = (raw or "").strip().removeprefix("v")
    return version if _SEMVER.match(version) else None


def _git_output(root: Path, *argv: str) -> str | None:
    try:
        result = run_git(list(argv), cwd=root, timeout=10)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        logger.debug("git %s unavailable in release lookup: %s", argv[0], exc)
        return None
    return result.stdout.strip() if result.returncode == 0 and result.stdout.strip() else None


def _configured_version() -> str | None:
    from autobot_shared.ssot_config import config

    return normalize_version(config.misc.otel_service_version)


def _commit(root: Path) -> str | None:
    commit = _git_output(root, "rev-parse", "HEAD")
    if commit is None:
        try:
            commit = (root / DEPLOYED_COMMIT_MARKER).read_text(encoding="utf-8").strip() or None
        except OSError:
            return None
    return commit if commit and _SHA.match(commit) else None


def get_release_info(root: Path | None = None) -> ReleaseInfo:
    """Version and commit of the tree at ``root``; default is this installation's own tree.

    The operator stamp describes the running installation, so it applies only to the default
    tree: another tree (the SLM's code source) is judged by its own tag alone.
    """
    stamped = _configured_version() if root is None else None
    root = root or project_root()
    tag = _git_output(root, "describe", "--tags", "--exact-match", "HEAD")
    version = stamped or normalize_version(tag)
    return ReleaseInfo(version=version, commit=_commit(root))


def get_release_notes(version: str | None, root: Path | None = None) -> str | None:
    """The changelog section of release ``version``, or ``None`` if there is none to show."""
    version = normalize_version(version)
    if version is None:
        return None
    path = (root or project_root()) / CHANGELOG_DIR / f"v{version}.md"
    try:
        with path.open("rb") as handle:
            data = handle.read(RELEASE_NOTES_MAX_BYTES)
    except OSError:
        logger.debug("no changelog section for release %s at %s", version, path)
        return None
    return data.decode("utf-8", errors="replace").strip() or None


async def read_release(root: Path | None = None) -> tuple[ReleaseInfo, str | None]:
    """:func:`get_release_info` and its notes for ``root`` without blocking the event loop."""
    return await asyncio.to_thread(_release_and_notes, root)


def _release_and_notes(root: Path | None) -> tuple[ReleaseInfo, str | None]:
    info = get_release_info(root)
    return info, get_release_notes(info.version, root)
