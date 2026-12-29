# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Once, move an operator's values from the old config.yaml into the one the backend reads (#23815).

Usage: ``adopt_config_yaml.py OLD HOME``, with the shipped default's text in ``SHIPPED_CONFIG_YAML``.
Only values that differ from the shipped default are taken, and only where HOME has none: on a
conflict HOME, the file in effect, wins. OLD stays as it is, and HOME is backed up before it is
rewritten. Only key names are printed.

The shipped default is the code source's current copy. That is safe while its values do not change:
no update overwrites OLD any more, so OLD holds the default deployed last, and the tracked values
have been the same since #3226. ``installed_config_home_23815_test.py`` pins them: a change there
must first say what a host that has not moved yet does.
"""

import itertools
import os
import stat
import sys
from pathlib import Path

import yaml

from autobot_shared.generated_file_output import exclusive_file_lock, write_atomically

SHIPPED_ENV = "SHIPPED_CONFIG_YAML"
#: Written beside HOME after the move, so a key an operator removes later does not come back.
MARKER_NAME = "config.yaml.adopted"
BACKUP_SUFFIX = ".before-adopt"


def _mapping(text: str) -> dict:
    loaded = yaml.safe_load(text)
    if loaded is None:  # an empty document; false, 0 and [] are not one
        return {}
    if not isinstance(loaded, dict):
        raise ValueError("not a mapping")
    return loaded


def _own_values(old: dict, shipped: dict) -> dict:
    """The values of *old* that the shipped default does not have."""
    own = {}
    for key, value in old.items():
        if isinstance(value, dict) and isinstance(shipped.get(key), dict):
            value = _own_values(value, shipped[key])
            if not value:
                continue
        elif key in shipped and shipped[key] == value:
            continue
        own[key] = value
    return own


def _add_missing(home: dict, values: dict, prefix: str = "") -> tuple[list[str], list[str]]:
    """Add to *home* what it lacks. Returns the key names added, and those where *home* differs and stays."""
    added: list[str] = []
    kept: list[str] = []
    for key, value in values.items():
        name = f"{prefix}{key}"
        if key not in home:
            home[key] = value
            added.append(name)
        elif isinstance(value, dict) and isinstance(home[key], dict):
            more_added, more_kept = _add_missing(home[key], value, f"{name}.")
            added += more_added
            kept += more_kept
        elif home[key] != value:
            kept.append(name)
    return added, kept


def _back_up(path: Path) -> None:
    """Copy *path* beside itself with the same owner and mode, never over an earlier copy."""
    text, info = path.read_bytes(), path.stat()
    for number in itertools.count():
        backup = path.with_name(f"{path.name}{BACKUP_SUFFIX}.{number}")
        try:
            descriptor = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(descriptor, "wb") as handle:
            os.fchown(handle.fileno(), info.st_uid, info.st_gid)
            os.fchmod(handle.fileno(), stat.S_IMODE(info.st_mode))
            handle.write(text)
        return


def _write_home(home: Path, content: str, old_mode: int) -> None:
    """Write *home* readable by nobody the old file kept out: its values may be secrets."""
    fresh = not home.exists()
    if fresh:
        os.close(os.open(home, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        mode = old_mode
    else:
        _back_up(home)
        mode = old_mode & stat.S_IMODE(home.stat().st_mode)
    try:
        home.chmod(mode | 0o600)  # write_atomically keeps the mode it finds
        write_atomically(home, content, keep_owner=True)
    except BaseException:
        if fresh:
            home.unlink(missing_ok=True)
        raise


def adopt(old: Path, home: Path, shipped: str) -> str:
    """Move *old*'s own values into *home* and say what was done."""
    marker = home.with_name(MARKER_NAME)
    unmarked = ""
    with exclusive_file_lock(home):  # the lock every save of the backend takes
        if marker.exists() or not old.exists():
            return "nothing to move"
        if not shipped.strip():
            return "NOT moved: the code source has no shipped config.yaml to compare with"
        current = _mapping(home.read_text(encoding="utf-8")) if home.exists() else {}
        own = _own_values(_mapping(old.read_text(encoding="utf-8")), _mapping(shipped))
        added, kept = _add_missing(current, own)
        if added:
            content = yaml.safe_dump(current, default_flow_style=False, indent=2)
            _write_home(home, content, stat.S_IMODE(old.stat().st_mode))
        try:
            write_atomically(marker, f"values moved from {old}\n")
        except OSError as exc:  # the values are in place all the same, and the restart must follow
            unmarked = f"; {MARKER_NAME} could not be written ({type(exc).__name__}), so the next update looks again"
    said = f"moved: {', '.join(added) or 'none'}; kept as they are, the old file differs: {', '.join(kept) or 'none'}"
    return said + unmarked


def main(old: str, home: str) -> None:
    try:
        said = adopt(Path(old), Path(home), os.environ.get(SHIPPED_ENV, ""))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        # The type only: a YAML error's text quotes the line, which may hold a secret.
        said = f"NOT moved: a config.yaml cannot be read or written ({type(exc).__name__}); see {old} and {home}"
    sys.stdout.write(said + "\n")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
