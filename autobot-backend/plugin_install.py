# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Plugin Install Service

Issue #6464 - Install 3rd-party plugins from ZIP upload or Git URL.

Note: Uses asyncio.create_subprocess_exec (no shell, args passed as a list)
which is the safe equivalent of execFile — no shell injection possible.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from fastapi import HTTPException, UploadFile, status
from pydantic import ValidationError

import archive_safety as _arch
from autobot_shared.logging_manager import get_logger
from autobot_shared.paths import hardened_clone_args, strict_git_env
from autobot_shared.plugin_sdk.base import PluginManifest, base_version_refusal
from autobot_shared.ssot_config import config
from autobot_shared.subprocess_reap import kill_and_reap
from security.upload_filename_policy import ZIP_EXTENSIONS, is_safe_file

logger = get_logger(__name__)

_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
_GIT_URL_SCHEMES = {"http", "https"}
# Disallow leading '-' (so '-foo' can't be mistaken for an option) and '..' segments.
_GIT_REF_PATTERN = re.compile(r"^(?!-)(?!.*\.\.)[A-Za-z0-9._/\-]{1,128}$")
_MAX_UPLOAD_BYTES = _arch.MAX_UPLOAD_BYTES  # 512 MB hard cap on the raw upload
_GIT_CLONE_TIMEOUT_SECONDS = 120
_MAX_MANIFEST_ERRORS = 10  # in one answer
_MAX_FIELD_PATH = 80  # characters; a path can hold a key the manifest chose

# Per-plugin install lock prevents two concurrent installs of the same name
# from racing past the directory-existence check (TOCTOU).
_install_locks: dict[str, asyncio.Lock] = {}
_install_locks_guard = asyncio.Lock()


async def _acquire_install_lock(name: str) -> asyncio.Lock:
    async with _install_locks_guard:
        lock = _install_locks.get(name)
        if lock is None:
            lock = asyncio.Lock()
            _install_locks[name] = lock
    return lock


@dataclass
class InstallResult:
    name: str
    version: str
    path: str
    source: str  # "zip" | "git"


def _community_plugins_dir() -> Path:
    target = config.path.plugins_path / "community-plugins"
    target.mkdir(parents=True, exist_ok=True)
    return target


def _builtin_plugin_names() -> set[str]:
    """Names declared by the built-in ``core-plugins`` manifests (#18094), read from disk, not a list."""
    names: set[str] = set()
    for manifest_file in (config.path.plugins_path / "core-plugins").rglob("plugin.json"):
        try:
            declared = json.loads(manifest_file.read_text(encoding="utf-8")).get("name")
        except (OSError, ValueError, AttributeError):
            logger.warning("Unreadable built-in plugin manifest: %s", manifest_file)
            continue
        if isinstance(declared, str):
            names.add(declared)
    return names


def _sanitize_plugin_name(name: str) -> str:
    if name in _builtin_plugin_names():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Plugin name is reserved by a built-in plugin.",
        )
    if not _NAME_PATTERN.match(name):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Invalid plugin name: must be lowercase alphanumeric with dashes/"
                "underscores, start with letter or digit, max 63 chars."
            ),
        )
    return name


def _manifest_fault(exc: Exception) -> str:
    """What the caller is told is wrong with a manifest: positions, field paths and rules, no exception text."""
    if isinstance(exc, json.JSONDecodeError):
        return f"plugin.json is not valid JSON (line {exc.lineno}, column {exc.colno})"
    if not isinstance(exc, ValidationError):
        return "plugin.json could not be read as a manifest"
    errors = exc.errors(include_url=False, include_input=False, include_context=False)[:_MAX_MANIFEST_ERRORS]
    named = [(".".join(str(part) for part in e["loc"]) or "manifest", e["msg"]) for e in errors]
    return "Invalid plugin manifest: " + "; ".join(f"{path[:_MAX_FIELD_PATH]}: {msg}" for path, msg in named)


def _read_manifest(plugin_root: Path) -> PluginManifest:
    manifest_path = plugin_root / "plugin.json"
    if not manifest_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="plugin.json not found at plugin root",
        )
    try:
        with manifest_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        manifest = PluginManifest(**data)
    except Exception as exc:
        logger.warning("Plugin manifest refused at install", exc_info=True)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_manifest_fault(exc)) from exc
    if reason := base_version_refusal(manifest.base_version):  # #23843: never installed to be refused later
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Plugin {manifest.name} {reason}")
    return manifest


def _claim_install_target(name: str) -> Path:
    """Atomically reserve `community-plugins/<name>/` by creating an empty
    placeholder directory. Raises 409 if the name is already taken. The caller
    is responsible for cleaning up the placeholder on any subsequent failure.
    """
    target = _community_plugins_dir() / name
    try:
        target.mkdir(parents=False, exist_ok=False)
    except FileExistsError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Plugin '{name}' already installed. Unload and remove first.",
        ) from exc
    return target


# Delegate zip-safety primitives to the shared archive_safety module (#10472).
# Private wrappers preserved so call sites inside this file need no changes.
_is_zip_symlink = _arch.is_zip_symlink
_validate_zip_metadata = _arch.validate_zip_metadata
_safe_extract = _arch.safe_extract
_move_into_target = _arch.move_into_target
_stream_upload_to = _arch.stream_upload_to


def _find_plugin_root(extract_dir: Path) -> Path:
    return _arch.find_package_root(extract_dir, "plugin.json")


async def install_from_zip(upload: UploadFile) -> InstallResult:
    if not upload.filename or not is_safe_file(upload.filename, ZIP_EXTENSIONS):  # #19088: bare name, .zip only
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Upload must be a .zip file",
        )
    with tempfile.TemporaryDirectory(prefix="plugin-install-") as tmp:
        tmp_path = Path(tmp)
        zip_path = tmp_path / "upload.zip"
        await _stream_upload_to(upload, zip_path)
        extract_dir = tmp_path / "extracted"
        extract_dir.mkdir()
        try:
            # Open + extract are blocking I/O; offload from the event loop.
            await asyncio.to_thread(_extract_archive, zip_path, extract_dir)
        except zipfile.BadZipFile as exc:
            logger.warning("Plugin upload is not a readable ZIP archive", exc_info=True)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Not a valid ZIP archive",
            ) from exc
        plugin_root = _find_plugin_root(extract_dir)
        manifest = _read_manifest(plugin_root)
        name = _sanitize_plugin_name(manifest.name)
        lock = await _acquire_install_lock(name)
        async with lock:
            target = _claim_install_target(name)
            try:
                await asyncio.to_thread(_move_into_target, plugin_root, target)
            except Exception:
                shutil.rmtree(target, ignore_errors=True)
                raise
        logger.info("Installed plugin '%s' v%s from ZIP upload", name, manifest.version)
        return InstallResult(name=name, version=manifest.version, path=str(target), source="zip")


def _extract_archive(zip_path: Path, extract_dir: Path) -> None:
    """Synchronous wrapper for offloading via asyncio.to_thread."""
    with zipfile.ZipFile(zip_path) as zf:
        _validate_zip_metadata(zf, extract_dir)
        _safe_extract(zf, extract_dir)


def _validate_git_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in _GIT_URL_SCHEMES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only http(s) Git URLs are supported",
        )
    if not parsed.netloc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Git URL is missing host",
        )


def _validate_git_ref(ref: str | None) -> str | None:
    if ref is None or ref == "":
        return None
    if not _GIT_REF_PATTERN.match(ref):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid git ref",
        )
    return ref


def _clone_argv(url: str, ref: str | None, dest: Path) -> list[str]:
    """The exact ``git`` argv for a plugin clone (pure, so tests exercise the real one)."""
    cmd = ["git", *hardened_clone_args()]
    if ref:
        cmd += ["--branch", ref]
    return cmd + ["--", url, str(dest)]


async def _git_clone(url: str, ref: str | None, dest: Path) -> None:
    cmd = _clone_argv(url, ref, dest)
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        # strict_git_env, not scrubbed_git_env: this is a TRANSPORT call against a
        # caller-supplied URL. The ambient scrub answers "which repository", which is
        # not the question here -- GIT_CONFIG_COUNT/KEY/VALUE survive it and can set
        # credential.helper or core.sshCommand, which git executes (#16179 review).
        env=strict_git_env(),  # #16179
    )
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=_GIT_CLONE_TIMEOUT_SECONDS)
    except asyncio.TimeoutError as exc:
        await kill_and_reap(proc, bounded=True)
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="git clone timed out",
        ) from exc
    if proc.returncode != 0:
        stderr_text = stderr.decode(errors="replace")
        logger.warning("git clone failed for %s: %s", url, stderr_text)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"git clone failed: {stderr_text[:500]}",
        )


async def install_from_git(url: str, ref: str | None) -> InstallResult:
    _validate_git_url(url)
    ref = _validate_git_ref(ref)
    with tempfile.TemporaryDirectory(prefix="plugin-git-") as tmp:
        clone_dir = Path(tmp) / "clone"
        await _git_clone(url, ref, clone_dir)
        manifest = _read_manifest(clone_dir)
        name = _sanitize_plugin_name(manifest.name)
        # Strip .git so the installed plugin is a plain directory.
        git_dir = clone_dir / ".git"
        if git_dir.exists():
            await asyncio.to_thread(shutil.rmtree, git_dir, ignore_errors=True)
        lock = await _acquire_install_lock(name)
        async with lock:
            target = _claim_install_target(name)
            try:
                await asyncio.to_thread(_move_into_target, clone_dir, target)
            except Exception:
                shutil.rmtree(target, ignore_errors=True)
                raise
        logger.info("Installed plugin '%s' v%s from git %s", name, manifest.version, url)
        return InstallResult(name=name, version=manifest.version, path=str(target), source="git")
