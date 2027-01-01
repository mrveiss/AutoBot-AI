# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which paths the SLM admin file browser may open (#984, #22149, #23641, #23684, #23693).

One gate for list, read and raw download: the path must resolve under a browse root and must not be
secret material. Secrets are reached only through the secrets manager (owner decision 2026-12-23).
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from fastapi import HTTPException

from autobot_shared.key_material import holds_key_material
from autobot_shared.log_dir import resolve_logs_dir
from autobot_shared.logging_manager import get_logger
from autobot_shared.paths import project_root
from autobot_shared.secret_file_names import is_secret_file_name
from autobot_shared.security.path_http import (
    PATH_REFUSED_DETAIL,
    PATH_REFUSED_STATUS,
    require_contained_path,
    require_outside_checkouts,
)
from autobot_shared.security.path_validator import canonicalize_path, enters_code_sources
from autobot_shared.ssot_config import config

logger = get_logger(__name__)

#: The most links Linux follows in one path; a chain that is longer cannot be opened.
_MAX_LINKS = 40


def _admin_roots() -> list[str]:
    """Browse roots of the SLM admin file browser: the install base and the logs directory (#22149).

    The system config directory is deliberately not a root (owner decision 2026-12-23): its env files
    hold secrets.
    """
    return [str(config.path.base_dir), str(resolve_logs_dir(config.path.logs_dir))]


def _requests_secret(requested: Path, bases: list[Path]) -> bool:
    """Whether the path as asked for has a secret name below a root, a linked directory under its link's name.

    A name sits below a root when the directory holding it resolves into one, however the root was spelled.
    The name is judged first, so only a secret name costs a resolve: an ordinary path costs none, however deep.
    """
    return any(
        is_secret_file_name(part.name)
        and any(Path(os.path.realpath(part.parent)).is_relative_to(base) for base in bases)
        for part in (requested, *requested.parents)
        if part.name
    )


def _leads_through_secret(requested: Path, resolved: Path, bases: list[Path]) -> bool:
    """Whether a link on the way to *resolved* names a secret below a root, or the links do not end (#23693).

    With ``alias -> .kube -> ordinary``, ``.kube`` is in neither path. The way is walked as the system walks it:
    ``here`` holds no link, so it is the directory in which the next name is. Without a link, nothing is walked.
    """
    if requested == resolved:
        return False
    requested = requested if requested.is_absolute() else Path.cwd() / requested
    here, ahead, links = Path(os.sep), [*reversed(requested.parts[1:])], 0
    while ahead:
        name = ahead.pop()
        if is_secret_file_name(name) and any(here.is_relative_to(base) for base in bases):
            return True
        here = here.parent if name == ".." else here / name
        if not os.path.islink(here):
            continue
        links += 1
        try:
            target = here.parent / os.readlink(here)
        except OSError:  # gone or changed since: not judged is not allowed
            return True
        if links > _MAX_LINKS:
            return True
        here, ahead = Path(os.sep), [*ahead, *reversed(target.parts[1:])]
    return False


def _is_secret_path(requested: Path, resolved: Path) -> bool:
    """Whether a name below a root, in the path as asked for or as it resolves, names a secret, or the file is a key.

    A link with an innocent name to a secret file is a secret, and so is a secret name linking elsewhere,
    a directory name included: ``.kube/config`` stays a secret when ``.kube`` is a link.
    Only the parts below a root are judged, so a root's own name never hides the root itself.
    The system config directory (its env files hold secrets) is refused even when a browse root reaches it.
    """
    if resolved.is_relative_to(os.path.realpath(config.path.system_config_dir)):
        return True
    bases = [Path(os.path.realpath(root)) for root in _admin_roots()]
    names = [] if resolved in bases and requested.name == resolved.name else [requested.name, resolved.name]
    for base in bases:
        if resolved.is_relative_to(base):
            names.extend(resolved.relative_to(base).parts)
    if any(is_secret_file_name(name) for name in names if name) or _requests_secret(requested, bases):
        return True
    return _leads_through_secret(requested, resolved, bases) or holds_key_material(resolved)


def _validate_admin_path(path: str) -> Path:
    """Resolve *path*; refuse it when it leaves the roots, names secret material or is in a source checkout."""
    # #13579: one refusal for every reason, so the caller never learns which boundary it hit.
    resolved = require_outside_checkouts(require_contained_path(path, allowed_roots=_admin_roots()))
    if _is_secret_path(Path(canonicalize_path(path)), resolved):
        logger.warning("admin file browser refused a secret path: %r", path)
        raise HTTPException(status_code=PATH_REFUSED_STATUS, detail=PATH_REFUSED_DETAIL)
    return resolved


def _entry_to_file_item(entry: Path) -> dict:
    """Convert a filesystem entry to a FileItem dict (Issue #984)."""
    try:
        st = entry.stat()
        is_dir = entry.is_dir()
        return {
            "name": entry.name,
            "path": str(entry),
            "type": "directory" if is_dir else "file",
            "size": 0 if is_dir else st.st_size,
            "modified": datetime.fromtimestamp(st.st_mtime).isoformat(),
            "permissions": oct(st.st_mode & 0o777)[2:],
        }
    except OSError:
        return {
            "name": entry.name,
            "path": str(entry),
            "type": "file",
            "size": 0,
            "modified": "",
            "permissions": "",
        }


def _visible_items(directory: Path) -> list[dict]:
    """What a listing of *directory* shows, directories first. It asks the disk for each entry: run it in a thread."""
    root = project_root()  # #12358: a source checkout belongs to its own source, so none is listed here
    listed = (e for e in directory.iterdir() if not enters_code_sources(e, root))
    entries = (e for e in listed if not _is_secret_path(e, Path(os.path.realpath(e))))
    return [_entry_to_file_item(e) for e in sorted(entries, key=lambda e: (not e.is_dir(), e.name.lower()))]
