# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Transcriber Upload Security
# Issue #9214: Fix arbitrary file read vulnerability

"""Secure file upload handling for transcriber module."""

import logging
import os
import sqlite3
import uuid
from pathlib import Path

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from autobot_shared.ssot_config import config
from autobot_shared.ssot_constants import SecurityConstants

logger = get_logger(__name__)

# The transcriber's store lives under the configured data dir (AUTOBOT_DATA_DIR), and its database file in it
# (#23454, #23511). The old default was base_dir-relative, i.e. inside the code tree.
TRANSCRIBER_DATA_SUBDIR = "transcriber"
LEGACY_TRANSCRIBER_DATA_SUBDIR = "data/transcriber"
TRANSCRIBER_DB_NAME = "transcriber.db"
#: In a store that was in use beside an older one with data; see _keep_choice.
_CHOSEN_MARKER = ".store-in-use"
#: ``(new, old)`` default locations -> the store this process opened its database in; see active_store_dir.
_opened: dict[tuple[Path, Path], Path] = {}

# Allowed audio file extensions — canonical set, shared with the route guard
# and the ffmpeg processing guard so the three cannot drift (#13512).
ALLOWED_EXTENSIONS = SecurityConstants.ALLOWED_AUDIO_EXTENSIONS

# Maximum file size: 500MB
MAX_FILE_SIZE = 500 * 1024 * 1024


class UploadSecurityError(Exception):
    """Exception raised for upload security violations."""


def _data_dir_setting() -> str | None:
    """``TRANSCRIBER_DATA_DIR`` as it is set now; this module's one read of it."""
    return os.getenv("TRANSCRIBER_DATA_DIR")


def transcriber_data_dir() -> Path:
    """The transcriber's data directory, absolute: ``create_recording`` rejects relative paths (#12310).

    ``TRANSCRIBER_DATA_DIR`` (SSOT ``base_dir``-relative unless absolute), else ``transcriber`` under the
    configured data dir, never the process's working directory or the code tree: the backend and Celery
    must land on one directory, and a test run must not write into the checkout (#23454, #23511).
    """
    configured = _data_dir_setting()
    if configured:
        return config.path.resolve(configured).resolve()
    return (config.path.data_path / TRANSCRIBER_DATA_SUBDIR).resolve()


def store_location_overridden() -> bool:
    """True when an explicit setting pins where the store lives, so nothing moved under the default.

    ``TRANSCRIBER_DATA_DIR``, ``AUTOBOT_TRANSCRIBER_DB_PATH`` and the upload-dir key each choose a location
    themselves; a relocation proposal or a legacy-store warning about the DEFAULT would be wrong for them.
    """
    return bool(
        _data_dir_setting()
        or (env("AUTOBOT_TRANSCRIBER_DB_PATH") or "").strip()
        or (_configured_upload_dir() or "").strip()
    )


def legacy_data_dir() -> Path:
    """Where the store lived before #23511: ``data/transcriber`` under the SSOT base_dir."""
    return config.path.resolve(LEGACY_TRANSCRIBER_DATA_SUBDIR).resolve()


def _holds_data(store: Path) -> bool:
    """True when the store's database has a project or a recording; an empty one counts as none."""
    from services.transcriber_store_transfer import db_has_rows

    return db_has_rows(store / TRANSCRIBER_DB_NAME)


def _relocated(store: Path) -> bool:
    """True when an approved relocation put its verified copy at *store* (#23526)."""
    from services.transcriber_store_transfer import STAGED_MARKER

    return (store / STAGED_MARKER).is_file()


def _chosen(store: Path) -> bool:
    """True once *store* was opened while it held data and an older store lay beside it."""
    return (store / _CHOSEN_MARKER).is_file()


def _keep_choice(store: Path) -> None:
    """Remember that *store* is the one in use, so that deleting its last project does not switch back.

    A process started after that deletion would otherwise open the old store while others still use this one.
    """
    if store != transcriber_data_dir() or _chosen(store) or not _holds_data(store):
        return
    if (legacy_data_dir() / TRANSCRIBER_DB_NAME).is_file():
        (store / _CHOSEN_MARKER).touch()


def active_store_dir() -> Path:
    """The one store in use: database, uploads, processed files and exports (#23459).

    The old location while it holds a database, no approved relocation has been applied and the new location
    holds no project or recording and was never in use beside the old one; otherwise
    :func:`transcriber_data_dir`. An explicit ``TRANSCRIBER_DATA_DIR`` always wins. Nothing is moved, merged or
    deleted by choosing: the backend and Celery both ask here, so neither opens an empty store beside data a
    human has not yet approved moving (#17038). Once this process opened its database in a store, that stays the
    answer until it restarts, so its database and upload paths never part (#23764).
    """
    new = transcriber_data_dir()
    if _data_dir_setting():
        return new
    legacy = legacy_data_dir()
    if opened := _opened.get((new, legacy)):
        return opened
    if legacy == new or not (legacy / TRANSCRIBER_DB_NAME).is_file():
        return new
    if _relocated(new) or _chosen(new) or _holds_data(new):
        return new
    return legacy


def split_stores() -> tuple[Path, Path] | None:
    """``(old, new)`` when the new store is in use, the old one holds data and no relocation joined them (#23459)."""
    if store_location_overridden():
        return None
    legacy, new = legacy_data_dir(), transcriber_data_dir()
    if legacy == new or _relocated(new) or not ((_chosen(new) or _holds_data(new)) and _holds_data(legacy)):
        return None
    return legacy, new


def emptied_beside_old() -> tuple[Path, Path] | None:
    """``(old, new)`` when the old store is in use beside a new one that was used and holds no data now (#23764).

    Such a new store is not copied over, since it holds files, so the owner is told instead.
    """
    from services.transcriber_store_transfer import destination_is_unused

    if store_location_overridden():
        return None
    legacy, new = legacy_data_dir(), transcriber_data_dir()
    if legacy == new or _relocated(new) or _chosen(new) or _holds_data(new) or destination_is_unused(new):
        return None
    return (legacy, new) if _holds_data(legacy) else None


def _warn_if_legacy_store_unmoved() -> None:
    """Say, once per process, that the old store is in use, or that data sits in both places.

    Nothing is moved or copied here: relocating stored data is only ever proposed to a human (#17038).
    """
    if store_location_overridden():
        return
    try:
        split = split_stores()
    except sqlite3.Error as exc:  # the store in use does not depend on the other one being readable
        log_once(
            logger,
            logging.WARNING,
            "legacy-store-unreadable",
            "Could not read whether transcriber data exists in two places: %s",
            type(exc).__name__,
        )
        return
    if split:
        log_once(
            logger,
            logging.ERROR,
            "split-store",
            "Transcriber data exists in BOTH %s and %s. %s stays in use; nothing is merged or deleted. "
            "An owner has to decide which store to keep (#23459, #17038)",
            *split,
            split[1],
        )
        return
    current = transcriber_data_dir()
    if (active := active_store_dir()) != current:
        log_once(
            logger,
            logging.WARNING,
            "legacy-store-unmoved",
            "Transcriber store is in use at the old location %s, not the new one %s; "
            "it is NOT moved automatically, relocation needs human approval (#23511, #17038)",
            active,
            current,
        )


def _keep_store(store: Path) -> None:
    """From here on this process stays with *store*, and a store chosen beside an older one stays chosen."""
    _keep_choice(store)
    if not _data_dir_setting():
        _opened[(transcriber_data_dir(), legacy_data_dir())] = store


def transcriber_db_path() -> Path:
    """The transcriber's SQLite file: the one path the backend and the Celery pipeline both open (#23454).

    ``AUTOBOT_TRANSCRIBER_DB_PATH`` (SSOT ``base_dir``-relative unless absolute), else ``transcriber.db``
    in :func:`active_store_dir`. Its directory is created here, so whichever process opens the file
    first (the backend at startup, or Celery) never fails on a missing parent.
    """
    configured = (env("AUTOBOT_TRANSCRIBER_DB_PATH") or "").strip()
    if configured:
        path = config.path.resolve(configured).resolve()
        _keep_store(active_store_dir())  # uploads and exports still go by the store, wherever the database is
    else:
        _warn_if_legacy_store_unmoved()
        path = active_store_dir() / TRANSCRIBER_DB_NAME
        _keep_store(path.parent)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _configured_upload_dir() -> str:
    return config.path.upload_dir


def get_upload_base_dir() -> Path:
    """The one upload directory: uploads are written here and the path guard allows exactly this (#19823).

    Returns:
        Absolute path to the upload base directory

    Raises:
        RuntimeError: If upload directory cannot be created
    """
    configured = (_configured_upload_dir() or "").strip()
    # base_dir-relative like every SSOT path, never the working directory (#23454)
    upload_path = config.path.resolve(configured).resolve() if configured else active_store_dir() / "uploads"

    # Create directory if it doesn't exist
    try:
        upload_path.mkdir(parents=True, exist_ok=True, mode=0o750)
    except OSError as exc:
        raise RuntimeError(f"Failed to create upload directory: {exc}")

    return upload_path


def get_user_upload_dir(user_id: int) -> Path:
    """Get or create user-specific upload directory.

    Args:
        user_id: User ID

    Returns:
        Path to user upload directory

    Raises:
        RuntimeError: If directory cannot be created
    """
    base_dir = get_upload_base_dir()
    # Use int() explicitly so static analysis sees an integer, not user-controlled data
    user_dir = base_dir / f"user_{int(user_id)}" / "recordings"

    try:
        user_dir.mkdir(parents=True, exist_ok=True, mode=0o750)
    except OSError as exc:
        raise RuntimeError(f"Failed to create user upload directory: {exc}")

    return user_dir


def generate_secure_filename(original_filename: str) -> str:
    """Generate a secure UUID-based filename preserving extension.

    Args:
        original_filename: Original uploaded filename

    Returns:
        Secure filename in format: {uuid}.{ext}

    Raises:
        UploadSecurityError: If extension is not allowed
    """
    # Look up extension from fixed allowlist — result is from ALLOWED_EXTENSIONS, not user string
    suffix = Path(original_filename).suffix.lower()
    ext = next((e for e in ALLOWED_EXTENSIONS if e == suffix), None)
    if ext is None:
        raise UploadSecurityError(
            f"File extension '{suffix}' not allowed. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
        )

    # Generate UUID filename (ext sourced from allowlist, not user input)
    secure_name = f"{uuid.uuid4()}{ext}"
    return secure_name


def validate_upload_path(file_path: str, user_id: int) -> Path:
    """Validate that a file path is within the user's upload directory.

    Security checks:
    - String-prefix check against upload base before any Path operations
    - Resolves symlinks and relative paths
    - Verifies resolved path is within user upload directory
    - Rejects symlinks (checked on resolved path, not raw input)

    Args:
        file_path: Path to validate
        user_id: User ID (for directory boundary check)

    Returns:
        Validated resolved Path object

    Raises:
        UploadSecurityError: If path validation fails
    """
    user_upload_dir = get_user_upload_dir(user_id)

    # String-prefix guard: reject input that cannot possibly be within the upload dir.
    # This is a fast early-exit and provides a CodeQL-visible sanitization boundary
    # before any Path/os operations receive the user-controlled value.
    upload_dir_str = str(user_upload_dir)
    if not file_path.startswith(upload_dir_str + os.sep) and file_path != upload_dir_str:
        raise UploadSecurityError("Path traversal attempt detected: path is outside upload directory")

    try:
        # Resolve symlinks and canonicalize — use only this resolved path hereafter
        path = Path(file_path).resolve()
    except (OSError, ValueError) as exc:
        raise UploadSecurityError(f"Invalid file path: {exc}")

    # Confirm resolved path is still within user upload directory (catches symlink escapes)
    try:
        path.relative_to(user_upload_dir)
    except ValueError:
        raise UploadSecurityError("Path traversal attempt detected: resolved path is outside upload directory")

    # Reject symlinks — check on the resolved path object, not the raw input
    if path.is_symlink():
        raise UploadSecurityError("Symlinks not allowed")

    # Verify file exists and is a regular file
    if not path.exists():
        raise UploadSecurityError("File not found")

    if not path.is_file():
        raise UploadSecurityError("Not a regular file")

    return path


def save_uploaded_file(file_content: bytes, original_filename: str, user_id: int) -> str:
    """Save uploaded file with secure path and filename.

    Args:
        file_content: Raw file bytes
        original_filename: Original filename from upload
        user_id: User ID for directory scoping

    Returns:
        Absolute path to saved file

    Raises:
        UploadSecurityError: If save operation fails security checks
        RuntimeError: If file write fails
    """
    # Validate file size
    if len(file_content) > MAX_FILE_SIZE:
        raise UploadSecurityError(f"File too large: {len(file_content)} bytes (max: {MAX_FILE_SIZE})")

    # Generate secure filename
    secure_filename = generate_secure_filename(original_filename)

    from media.audio.container import ContainerMismatchError, require_bytes_match  # not inert (#17138)

    try:
        require_bytes_match(file_content, original_filename)  # #17993: before anything is written
    except ContainerMismatchError as exc:
        raise UploadSecurityError(str(exc)) from exc

    # Get user upload directory
    user_dir = get_user_upload_dir(user_id)

    # Full path
    file_path = user_dir / secure_filename

    # Write file
    try:
        file_path.write_bytes(file_content)
        # Set restrictive permissions: owner read/write only
        file_path.chmod(0o600)
        logger.info(f"Saved uploaded file: {file_path} (user: {user_id})")
    except OSError as exc:
        raise RuntimeError(f"Failed to save uploaded file: {exc}")

    return str(file_path)
