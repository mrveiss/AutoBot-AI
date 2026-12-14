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
import time
from dataclasses import dataclass
from pathlib import Path

from autobot_shared.env_utils import env_int
from autobot_shared.frontmatter import split_frontmatter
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

_SEMVER = re.compile(r"^\d+\.\d+\.\d+(?:-(?:rc|beta)(?:\.?\d+(?:\.\d+)*)?)?$")
#: Seconds a git answer is reused; a HEAD change shows within this long. Env-backed per the TTL rule.
RELEASE_INFO_CACHE_TTL_SECONDS = env_int("AUTOBOT_RELEASE_INFO_CACHE_TTL_SECONDS", 30)
_CACHE: dict[str, tuple[float, ReleaseInfo]] = {}
_SHA = re.compile(r"^[0-9a-f]{7,64}$")


@dataclass(frozen=True)
class ReleaseInfo:
    """Release version (``None`` = unreleased) and commit (``None`` = unknown) of one tree."""

    version: str | None
    commit: str | None
    #: git proved ``version`` is the tag at HEAD (not an operator stamp).
    from_tag: bool = False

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


def _marker_commit(root: Path) -> str | None:
    """The commit a deploy recorded in a tree that has no ``.git``."""
    try:
        marker = (root / DEPLOYED_COMMIT_MARKER).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return marker if _SHA.match(marker) else None


def _lookup_release(root: Path | None) -> ReleaseInfo:
    """One uncached answer. HEAD is resolved once and the tag is asked of that sha, so the pair agrees."""
    resolved = root or project_root()
    head = _git_output(resolved, "rev-parse", "HEAD")
    if head and _SHA.match(head):
        tag = normalize_version(_git_output(resolved, "describe", "--tags", "--exact-match", head))
        return ReleaseInfo(version=tag, commit=head, from_tag=tag is not None)
    # Git cannot answer (no .git, or it failed): only now may the operator stamp speak, for its own tree.
    stamped = _configured_version() if root is None else None
    return ReleaseInfo(version=stamped, commit=_marker_commit(resolved))


def get_release_info(root: Path | None = None) -> ReleaseInfo:
    """Version and commit of the tree at ``root``; default is this installation's own tree.

    An exact tag at HEAD outranks the operator stamp; the stamp applies only when git cannot answer and
    only to the default tree (another tree, such as the SLM code source, is judged by its own tag).
    Cached for ``RELEASE_INFO_CACHE_TTL_SECONDS`` so the unauthenticated version route spawns no git per hit.
    """
    key = str(root) if root else ""
    now = time.monotonic()
    hit = _CACHE.get(key)
    if hit and hit[0] > now:
        return hit[1]
    info = _lookup_release(root)
    _CACHE[key] = (now + RELEASE_INFO_CACHE_TTL_SECONDS, info)
    return info


def _fragment_notes(version: str, root: Path) -> str | None:
    """Notes built from the release's own changelog fragments.

    ``release.yml`` tags the commit that was pushed, before the changelog commit that holds
    ``changelog/v<version>.md`` exists (#11826); that commit's tree still holds exactly the fragments
    the release compiles, so a tree at the tag can state its notes from them. Callers use this only
    for a version git proved is the tag at HEAD, so the fragments are never another release's.
    """
    lines = []
    for path in sorted((root / CHANGELOG_DIR / "unreleased").glob("*.md")):
        if path.name == "TEMPLATE.md":
            continue
        _, body = split_frontmatter(path.read_text(encoding="utf-8").strip())
        if body.strip():
            lines.append("- " + body.strip())
    return f"## [v{version}]\n\n" + "\n".join(lines) if lines else None


def get_release_notes(version: str | None, root: Path | None = None, *, tagged: bool = False) -> str | None:
    """The changelog section of release ``version``, or ``None`` if there is none to show.

    ``tagged`` says git proved ``version`` is the tag at this tree's HEAD, which allows the fragment fallback.
    """
    version = normalize_version(version)
    if version is None:
        return None
    root = root or project_root()
    path = root / CHANGELOG_DIR / f"v{version}.md"
    try:
        with path.open("rb") as handle:
            data = handle.read(RELEASE_NOTES_MAX_BYTES)
    except OSError:
        logger.debug("no changelog file for release %s at %s", version, path)
        return _fragment_notes(version, root) if tagged else None
    return data.decode("utf-8", errors="replace").strip() or None


async def read_release(root: Path | None = None) -> tuple[ReleaseInfo, str | None]:
    """:func:`get_release_info` and its notes for ``root`` without blocking the event loop."""
    return await asyncio.to_thread(_release_and_notes, root)


def _release_and_notes(root: Path | None) -> tuple[ReleaseInfo, str | None]:
    info = get_release_info(root)
    return info, get_release_notes(info.version, root, tagged=info.from_tag)
