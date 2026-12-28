# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where the base permission ruleset is, and what of it is active (#17852).

One file is the policy: ``autobot-infrastructure/shared/config/permission_rules.yaml``.
A source checkout (``.git`` beside ``autobot_shared``) reads it there and nowhere else.
A deployed tree reads the first of these that is there:

1. ``<root>/autobot-backend/config/``: the container image's baked copy;
2. ``<root>/config/``: what Ansible delivers. In the image this is a writable volume,
   which the baked copy above therefore outranks;
3. ``infrastructure_dir()``: code_source's copy, else the one the first install left.

The ``{}`` stub that older installs hold in 1 or 2 is passed over, also when
``AUTOBOT_PERMISSION_RULES_FILE`` still names it. Any other file
that is there is the answer, even a broken one: it is never replaced by an older copy.

This guards against mistakes, not against the service's own account: on an Ansible host
that account owns these directories and this code, so it can replace either.

Only ``deny`` and ``ask`` load as written. An ``allow`` entry loads only when it says
``reviewed: true``; the shipped allow rules sit under ``allow_rules_pending_review``,
a key nothing reads.

A ruleset that cannot be read, or has no ``default_rules.deny`` list, raises
:class:`RulesetUnavailable`. It is never read as "there are no rules": an explicit
``deny: []`` says that.
"""

from pathlib import Path
from typing import Any, Dict, List

import yaml

from autobot_shared.logging_manager import get_logger
from autobot_shared.paths import infrastructure_dir, is_checkout_root, project_root

logger = get_logger(__name__)

_NAME = "permission_rules.yaml"
_SHARED_CONFIG = Path("shared") / "config" / _NAME
SOURCE_RULESET = Path("autobot-infrastructure") / _SHARED_CONFIG
DEPLOYED_RULESET = Path("config") / _NAME

#: What reading or parsing a ruleset can raise: PyYAML's constructors raise
#: ``ValueError`` for an impossible date, and deep nesting ``RecursionError``.
_UNREADABLE = (OSError, ValueError, RecursionError, yaml.YAMLError)


class RulesetUnavailable(Exception):
    """A ruleset is missing, unreadable or not a ruleset; ``reason`` is the kind, with no file content."""

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


def base_ruleset_path(root: Path | None = None) -> Path:
    """The base ruleset of the tree at *root* (the module docstring gives the order)."""
    root = root or project_root()
    if is_checkout_root(root):
        return root / SOURCE_RULESET
    candidates = (
        root / "autobot-backend" / DEPLOYED_RULESET,
        root / DEPLOYED_RULESET,
        infrastructure_dir(base_dir=root) / _SHARED_CONFIG,
    )
    present = [path for path in candidates if path.is_file()]
    for path in present:
        if not is_legacy_stub(path):
            return path
        logger.warning("Passing over the empty permission ruleset stub at %s", path)
    logger.error("No permission ruleset at any of: %s", ", ".join(map(str, candidates)))
    return present[0] if present else candidates[1]


def _load(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def is_legacy_stub(path: Path) -> bool:
    """Whether *path* is the ``{}`` file installs made before #17852 hold."""
    try:
        return _load(path) == {}
    except _UNREADABLE:
        return False  # it stays the answer, and read_rules reports why it cannot be used


def read_rules(path: Path) -> Dict[str, List[Dict[str, Any]]]:
    """The active ``allow``, ``ask`` and ``deny`` entries of the ruleset at *path*."""
    try:
        data = _load(path)
    except _UNREADABLE as exc:
        kind = type(exc).__name__
        raise RulesetUnavailable(f"cannot read {path}: {kind}", kind) from exc
    defaults = data.get("default_rules") if isinstance(data, dict) else None
    if not isinstance(defaults, dict) or not isinstance(defaults.get("deny"), list):
        raise RulesetUnavailable(f"{path} has no default_rules.deny list", "no_deny_list")
    return {
        "allow": _reviewed_only(_entries(defaults, "allow", path), path),
        "ask": _entries(defaults, "ask", path),
        "deny": _entries(defaults, "deny", path),
    }


def _entries(defaults: Dict[str, Any], action: str, path: Path) -> List[Dict[str, Any]]:
    """The entries under *action*; one malformed entry makes the whole ruleset unavailable."""
    entries = defaults.get(action, [])
    if not isinstance(entries, list) or not all(_is_rule(entry) for entry in entries):
        raise RulesetUnavailable(f"{path} has a malformed default_rules.{action} entry", "malformed_rule")
    return entries


def _is_rule(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    pattern, tool = entry.get("pattern"), entry.get("tool", "Bash")
    return isinstance(pattern, str) and bool(pattern) and isinstance(tool, str) and bool(tool)


def _reviewed_only(entries: List[Dict[str, Any]], path: Path) -> List[Dict[str, Any]]:
    reviewed = [entry for entry in entries if entry.get("reviewed") is True]
    if len(reviewed) != len(entries):
        logger.warning("%s: %d allow rules not marked reviewed, not loaded", path, len(entries) - len(reviewed))
    return reviewed
