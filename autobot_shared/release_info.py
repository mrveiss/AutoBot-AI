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
import codecs
import re
import subprocess  # nosec B404  # only the exception type
import time
from dataclasses import dataclass
from pathlib import Path

from autobot_shared.env_utils import env_int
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
#: Refs the code-sync fetch of ``origin`` leaves on a node; the changelog commit lands on both.
NOTES_REFS = ("origin/release", "origin/main")

_SEMVER = re.compile(r"^\d+\.\d+\.\d+(?:-(?:rc|beta)(?:\.?\d+(?:\.\d+)*)?)?$")
#: Seconds a git answer is reused; a HEAD change shows within this long. Env-backed per the TTL rule.
RELEASE_INFO_CACHE_TTL_SECONDS = env_int("AUTOBOT_RELEASE_INFO_CACHE_TTL_SECONDS", 30)
_CACHE: dict[str, tuple[float, ReleaseInfo]] = {}
_NOTES_CACHE: dict[tuple[str, str], tuple[float, str | None]] = {}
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


def _read_file_notes(path: Path) -> str | None:
    """The compiled changelog file in the checkout, capped; unreadable or undecodable is no notes."""
    try:
        with path.open("rb") as handle:
            data = handle.read(RELEASE_NOTES_MAX_BYTES + 1)
        cut = len(data) > RELEASE_NOTES_MAX_BYTES
        # A cut may split a character: drop only that partial tail; malformed bytes still raise.
        text = codecs.getincrementaldecoder("utf-8")().decode(data[:RELEASE_NOTES_MAX_BYTES], final=not cut)
        return text.strip() or None
    except (OSError, UnicodeDecodeError) as exc:
        logger.debug("changelog file %s not usable for release notes: %s", path, exc)
        return None


def _lookup_ref_notes(version: str, root: Path) -> str | None:
    """``changelog/v<version>.md`` as committed at the first of ``NOTES_REFS`` that has it.

    ``release.yml`` tags the pushed commit, before the changelog commit that adds this file exists
    (#11826), so a tree at the tag lacks it; the file reaches ``main`` and ``release`` afterwards, and
    the code-sync ``git fetch origin`` brings those refs to the node. The file is version-named, so a
    ref can only answer with this release's own section, never another's. ``version`` passed
    ``normalize_version``, so the argv is fixed shape.
    """
    for ref in NOTES_REFS:
        try:
            shown = run_git(["show", f"{ref}:{CHANGELOG_DIR}/v{version}.md"], cwd=root, timeout=10, errors="replace")
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            logger.debug("git show of release notes at %s failed: %s", ref, exc)
            continue
        text = shown.stdout.encode("utf-8")[:RELEASE_NOTES_MAX_BYTES].decode("utf-8", errors="ignore").strip()
        if shown.returncode == 0 and text:
            return text
    return None


def _read_ref_notes(version: str, root: Path) -> str | None:
    """:func:`_lookup_ref_notes`, reused for the TTL (a ``None`` answer too), so a status poll spawns no git."""
    key = (str(root), version)
    now = time.monotonic()
    hit = _NOTES_CACHE.get(key)
    if hit and hit[0] > now:
        return hit[1]
    notes = _lookup_ref_notes(version, root)
    _NOTES_CACHE[key] = (now + RELEASE_INFO_CACHE_TTL_SECONDS, notes)
    return notes


def get_release_notes(version: str | None, root: Path | None = None, *, tagged: bool = False) -> str | None:
    """The changelog section of release ``version``, or ``None`` if there is none to show.

    The checkout's file first. Only for a version git proved is the tag at HEAD (``tagged``) is it
    then looked up on the fetched refs; a stamped or untagged tree never triggers a ref lookup.
    """
    version = normalize_version(version)
    if version is None:
        return None
    root = root or project_root()
    notes = _read_file_notes(root / CHANGELOG_DIR / f"v{version}.md")
    return notes or (_read_ref_notes(version, root) if tagged else None)


async def read_release(root: Path | None = None) -> tuple[ReleaseInfo, str | None]:
    """:func:`get_release_info` and its notes for ``root`` without blocking the event loop."""
    return await asyncio.to_thread(_release_and_notes, root)


def _release_and_notes(root: Path | None) -> tuple[ReleaseInfo, str | None]:
    info = get_release_info(root)
    return info, get_release_notes(info.version, root, tagged=info.from_tag)
