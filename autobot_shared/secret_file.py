# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one reader for a ``*_FILE`` secret: a path in an env var, the value in the file (#19368).

The hardened compose overlay mounts each secret as a file and sets ``<NAME>_FILE`` to its path.
Every reader goes through ``read_secret_file`` so the failure mode is one: a path that is set but
unreadable or empty raises ``SecretFileError`` naming the variable and the path, never the value,
and the caller never falls back to a weaker default. Deliberately stdlib-only: the SLM reads it
before logging is configured.
"""

import os
import secrets
from pathlib import Path


class SecretFileError(RuntimeError):
    """A ``*_FILE`` variable is set but cannot supply a secret."""


def read_secret_file(var_name: str, path: str) -> str:
    """The secret in *path*, stripped; raises naming *var_name*, never the value."""
    try:
        value = Path(path).read_text(encoding="utf-8").strip()
    except OSError as exc:
        reason = exc.strerror or str(exc) or type(exc).__name__  # never the file's contents
        raise SecretFileError(f"{var_name} ({path}) is unreadable: {reason}") from None
    except UnicodeDecodeError:
        raise SecretFileError(f"{var_name} ({path}) is not valid UTF-8 text") from None
    if not value:
        raise SecretFileError(f"{var_name} ({path}) is empty")
    return value


def _fsync_dir(directory: Path) -> None:
    """Make the rename durable: fsync the directory entry (best effort where a directory cannot be opened)."""
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_private_file(path: Path, content: str) -> None:
    """Write *content* to *path* as mode 0600, atomically and without following a symlink at *path*.

    A temp file in the same directory is created ``O_EXCL`` with mode 0600 (so the content is never
    world-readable, not even briefly), fsynced, then renamed over *path* (directory fsynced).
    ``os.replace`` replaces a symlink at *path* instead of writing through it,
    and a crash before the rename leaves the old file intact.
    """
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        _fsync_dir(path.parent)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


#: The env files the SLM's settings read, the later over the earlier, and both under the environment. A relative
#: name is looked up in the SLM's working directory, its own code directory.
SLM_ENV_FILE_CANDIDATES = (".env", "/etc/autobot/db-credentials.env")

#: The file in the SLM's data directory that holds the keys the SLM generated for itself (#1726).
SLM_KEYS_FILE = ".slm_keys"


def read_persisted_keys(path: Path) -> dict:
    """``NAME=value`` pairs of the SLM's persisted-keys file; ``{}`` only when the file is MISSING.

    Only reads: it creates nothing. A file that exists but cannot be read or parsed raises
    ``SecretFileError`` naming the path, never the contents: taking it for empty would let generated
    keys replace it and destroy the persisted encryption key (#19368).
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        reason = getattr(exc, "strerror", None) or type(exc).__name__
        raise SecretFileError(f"SLM keys file {path} exists but cannot be read: {reason}") from None
    pairs: dict = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep:
            raise SecretFileError(f"SLM keys file {path} is corrupt: a line is not NAME=value")
        pairs[key.strip()] = value.strip()
    return pairs
