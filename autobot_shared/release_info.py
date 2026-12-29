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
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from autobot_shared.env_utils import env_int
from autobot_shared.git_probe import run_git
from autobot_shared.logging_manager import get_logger
from autobot_shared.paths import is_install_root, project_root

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
_CACHE: dict[tuple[str, str, bool], tuple[float, ReleaseInfo]] = {}
_NOTES_CACHE: dict[tuple[str, str, str], tuple[float, str | None]] = {}
# The version routes reach the caches from worker threads: one lock makes each prune-and-insert atomic.
_CACHE_LOCK = threading.Lock()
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
    """The commit a deploy recorded in a tree that has no ``.git``; an unreadable marker is no commit."""
    try:
        marker = (root / DEPLOYED_COMMIT_MARKER).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        logger.debug("deployed-commit marker in %s not usable: %s", root, exc)
        return None
    return marker if _SHA.match(marker) else None


_PRE_RANK = {"dev": 0, "alpha": 1, "a": 1, "beta": 2, "b": 2, "rc": 3}


def _version_order(version: str) -> tuple:
    """Sort key: numeric core, a release above its pre-releases, the pre-release label (alpha < beta < rc), its
    numbers, then the text."""
    core, _, pre = version.partition("-")
    nums = tuple(int(part) for part in core.split("."))
    leading = re.match(r"[a-z]+", pre.lower())  # the leading letters: "rc" of "rc.1"
    label = leading.group() if leading else ""
    rank = _PRE_RANK.get(label, len(_PRE_RANK))
    return nums, not pre, rank, tuple(int(part) for part in re.findall(r"\d+", pre)), version


def _release_tag_at(root: Path, sha: str) -> str | None:
    """The highest release version among every tag on ``sha``; tags that are not releases (``nightly``) are ignored."""
    tags = (_git_output(root, "tag", "--points-at", sha) or "").splitlines()
    versions = [version for version in map(normalize_version, tags) if version]
    return max(versions, key=_version_order) if versions else None


def _owns_worktree(root: Path) -> bool:
    """``root`` is itself the git worktree root, not a subdirectory of an enclosing checkout."""
    top = _git_output(root, "rev-parse", "--show-toplevel")
    if not top:
        return False
    return Path(top).resolve() == root.resolve()


def _lookup_release(root: Path | None, commit: str | None = None, own_root: bool = False) -> ReleaseInfo:
    """One uncached answer. The commit is resolved once (or is the caller's ``commit``) and the tags are asked of it."""
    resolved = root or project_root()
    if own_root and not _owns_worktree(resolved):
        return ReleaseInfo(version=None, commit=None)
    if commit and not _SHA.match(commit):
        logger.debug("release_info: %r is not a commit sha; no release is bound to it", commit)
        return ReleaseInfo(version=None, commit=None)
    head = commit or _git_output(resolved, "rev-parse", "HEAD")
    if head and _SHA.match(head):
        tag = _release_tag_at(resolved, head)
        return ReleaseInfo(version=tag, commit=head, from_tag=tag is not None)
    # Git cannot answer (no .git, or it failed): only now may the operator stamp speak, for its own tree.
    stamped = _configured_version() if root is None else None
    return ReleaseInfo(version=stamped, commit=_marker_commit(resolved))


def _store(cache: dict, key: tuple, value: object, now: float) -> None:
    """Cache ``value`` for the TTL, first dropping expired entries: a key per commit must not grow without bound."""
    with _CACHE_LOCK:
        for stale in [k for k, (expires, _) in cache.items() if expires <= now]:
            del cache[stale]
        cache[key] = (now + RELEASE_INFO_CACHE_TTL_SECONDS, value)


def get_release_info(root: Path | None = None, *, commit: str | None = None, own_root: bool = False) -> ReleaseInfo:
    """Version and commit of the tree at ``root``; default is this installation's own tree.

    An exact release tag at the commit outranks the operator stamp (several tags: the highest version);
    the stamp applies only when git cannot answer and only to the default tree (another tree, such as the
    SLM code source, is judged by its own tag). ``commit`` binds the answer to a sha the caller already
    read, instead of whatever HEAD is by now. ``own_root`` answers only when ``root`` is itself the git
    worktree root, so a subdirectory never reports its enclosing checkout's release.
    Cached for ``RELEASE_INFO_CACHE_TTL_SECONDS`` so the unauthenticated version route spawns no git per hit.
    """
    key = (str(root) if root else "", commit or "", own_root)
    now = time.monotonic()
    hit = _CACHE.get(key)
    if hit and hit[0] > now:
        return hit[1]
    info = _lookup_release(root, commit, own_root)
    _store(_CACHE, key, info, now)
    return info


def _decode_notes(data: bytes) -> str | None:
    """Strictly decode capped notes bytes (one decoder for file and ref sources); raises on malformed UTF-8.

    The byte cap may split a character: that partial tail alone is dropped, and only when the cap cut the input.
    """
    cut = len(data) > RELEASE_NOTES_MAX_BYTES
    text = codecs.getincrementaldecoder("utf-8")().decode(data[:RELEASE_NOTES_MAX_BYTES], final=not cut)
    return text.strip() or None


def _read_file_notes(path: Path) -> str | None:
    """The compiled changelog file in the checkout, capped; unreadable or undecodable is no notes."""
    try:
        with path.open("rb") as handle:
            return _decode_notes(handle.read(RELEASE_NOTES_MAX_BYTES + 1))
    except (OSError, UnicodeDecodeError) as exc:
        logger.debug("changelog file %s not usable for release notes: %s", path, exc)
        return None


def _lookup_ref_notes(version: str, root: Path, commit: str | None = None) -> str | None:
    """``changelog/v<version>.md`` as committed at the first of ``commit`` and ``NOTES_REFS`` that has it.

    ``release.yml`` tags the pushed commit, before the changelog commit that adds this file exists
    (#11826), so a tree at the tag lacks it; the file reaches ``main`` and ``release`` afterwards, and
    the code-sync ``git fetch origin`` brings those refs to the node. The file is version-named, so a
    ref can only answer with this release's own section, never another's. ``version`` passed
    ``normalize_version``, so the argv is fixed shape. An undecodable ref is skipped for the next.
    """
    for ref in (*((commit,) if commit else ()), *NOTES_REFS):
        try:
            argv = ["show", f"{ref}:{CHANGELOG_DIR}/v{version}.md"]
            shown = run_git(argv, cwd=root, timeout=10, text=False, encoding=None)
            text = _decode_notes(shown.stdout[: RELEASE_NOTES_MAX_BYTES + 1]) if shown.returncode == 0 else None
        except (OSError, ValueError, subprocess.SubprocessError, UnicodeDecodeError) as exc:
            logger.debug("git show of release notes at %s failed: %s", ref, exc)
            continue
        if text:
            return text
    return None


def _read_ref_notes(version: str, root: Path, commit: str | None = None) -> str | None:
    """:func:`_lookup_ref_notes`, reused for the TTL (a ``None`` answer too), so a status poll spawns no git."""
    key = (str(root), version, commit or "")
    now = time.monotonic()
    hit = _NOTES_CACHE.get(key)
    if hit and hit[0] > now:
        return hit[1]
    notes = _lookup_ref_notes(version, root, commit)
    _store(_NOTES_CACHE, key, notes, now)
    return notes


def get_release_notes(
    version: str | None, root: Path | None = None, *, tagged: bool = False, commit: str | None = None
) -> str | None:
    """The changelog section of release ``version``, or ``None`` if there is none to show.

    The checkout's file first (unless ``commit`` binds the answer to that sha, then the file as committed
    there). Only for a version git proved is the tag at the commit (``tagged``) is it looked up on the
    fetched refs; a stamped or untagged tree never triggers a ref lookup.
    """
    version = normalize_version(version)
    if version is None:
        return None
    root = root or project_root()
    notes = None if commit else _read_file_notes(root / CHANGELOG_DIR / f"v{version}.md")
    return notes or (_read_ref_notes(version, root, commit) if tagged else None)


async def read_release(
    root: Path | None = None, *, commit: str | None = None, own_root: bool = False
) -> tuple[ReleaseInfo, str | None]:
    """:func:`get_release_info` and its notes for ``root`` (at ``commit``) without blocking the event loop."""
    return await asyncio.to_thread(_release_and_notes, root, commit, own_root)


def _release_and_notes(root: Path | None, commit: str | None, own_root: bool) -> tuple[ReleaseInfo, str | None]:
    info = get_release_info(root, commit=commit, own_root=own_root)
    bound = info.commit if commit else None
    return info, get_release_notes(info.version, root, tagged=info.from_tag, commit=bound)


def _tree_of(root: Path) -> tuple[str, Path]:
    """``(kind, top directory)`` of the tree *root* is in."""
    from autobot_shared.ssot_config import config

    checkout = next((path for path in (root, *root.parents) if (path / ".git").exists()), None)
    # Unset, the code_source setting is this checkout itself, which would call every checkout a deployed copy.
    if "code_source_dir" in config.path.model_fields_set:
        code_source = config.path.code_source_path.resolve()
        nested = checkout is not None and checkout != code_source and checkout.is_relative_to(code_source)
        if root.is_relative_to(code_source) and not nested:
            return "code_source", code_source
    if checkout != root and is_install_root(root):
        return "install", root
    return ("repository", checkout) if checkout else ("directory", root)


def describe_analyzed_tree(root: Path) -> dict[str, str | None]:
    """Which tree a report read (#17583): its kind and commit. It holds no path, so an API answer may carry it.

    Kinds: ``code_source`` (the configured deployed copy), ``repository`` (a git checkout), ``install`` (a deployed
    install root, which holds more than one copy) and ``directory`` (none of these). The commit comes from git, or
    from the marker a deploy wrote; a tree of any kind with neither has ``None``. Blocking, like this module.
    """
    kind, tree = _tree_of(Path(root).resolve())
    # Without a .git of its own git would answer for an enclosing checkout, so only the tree's marker counts then.
    commit = get_release_info(tree).commit if (tree / ".git").exists() else _marker_commit(tree)
    return {"kind": kind, "commit": commit[:12] if commit else None}
