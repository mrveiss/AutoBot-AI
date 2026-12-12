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

from pathlib import Path


class SecretFileError(RuntimeError):
    """A ``*_FILE`` variable is set but cannot supply a secret."""


def read_secret_file(var_name: str, path: str) -> str:
    """The secret in *path*, stripped; raises naming *var_name*, never the value."""
    try:
        value = Path(path).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise SecretFileError(f"{var_name} ({path}) is unreadable: {exc.strerror}") from None
    except UnicodeDecodeError:
        raise SecretFileError(f"{var_name} ({path}) is not valid UTF-8 text") from None
    if not value:
        raise SecretFileError(f"{var_name} ({path}) is empty")
    return value
