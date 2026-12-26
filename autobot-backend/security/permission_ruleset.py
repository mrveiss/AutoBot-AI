# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where the base permission ruleset is, and what of it is active (#17852).

One file is the policy: ``autobot-infrastructure/shared/config/permission_rules.yaml``.
A source checkout reads it there. A deployed tree reads the copy put in place for it:
Ansible writes ``<base>/config/``, the container image ``<base>/autobot-backend/config/``.

Only ``deny`` and ``ask`` load as written. An ``allow`` entry loads only when it says
``reviewed: true``; the shipped allow rules sit under ``allow_rules_pending_review``,
a key nothing reads.

A ruleset that cannot be read, or has no ``default_rules.deny`` list, raises
:class:`RulesetUnavailable`. It is never read as "there are no rules": an explicit
``deny: []`` says that.
"""

from pathlib import Path
from typing import Any, Dict, List, Tuple

import yaml

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

_BACKEND_DIR = Path(__file__).resolve().parents[1]

SOURCE_RULESET = Path("autobot-infrastructure/shared/config/permission_rules.yaml")
DEPLOYED_RULESET = Path("config/permission_rules.yaml")


class RulesetUnavailable(Exception):
    """The base ruleset is missing, unreadable or not a ruleset."""


def ruleset_candidates(backend_dir: Path = _BACKEND_DIR) -> Tuple[Path, ...]:
    """Source checkout, Ansible install, container image: the first that exists wins."""
    base = backend_dir.parent
    return (base / SOURCE_RULESET, base / DEPLOYED_RULESET, backend_dir / DEPLOYED_RULESET)


def base_ruleset_path(backend_dir: Path = _BACKEND_DIR) -> Path:
    """The base ruleset of the tree *backend_dir* is in."""
    candidates = ruleset_candidates(backend_dir)
    found = next((path for path in candidates if path.is_file()), None)
    if found is None:
        logger.error("No permission ruleset at any of: %s", ", ".join(map(str, candidates)))
        return candidates[0]
    return found


def read_rules(path: Path) -> Dict[str, List[Dict[str, Any]]]:
    """The active ``allow``, ``ask`` and ``deny`` entries of the ruleset at *path*."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise RulesetUnavailable(f"cannot read {path}: {type(exc).__name__}") from exc
    defaults = data.get("default_rules") if isinstance(data, dict) else None
    if not isinstance(defaults, dict) or not isinstance(defaults.get("deny"), list):
        raise RulesetUnavailable(f"{path} has no default_rules.deny list")
    return {
        "allow": _reviewed_only(_entries(defaults, "allow", path), path),
        "ask": _entries(defaults, "ask", path),
        "deny": _entries(defaults, "deny", path),
    }


def _entries(defaults: Dict[str, Any], action: str, path: Path) -> List[Dict[str, Any]]:
    """The entries under *action*; one malformed entry makes the whole ruleset unavailable."""
    entries = defaults.get(action, [])
    if not isinstance(entries, list) or not all(_is_rule(entry) for entry in entries):
        raise RulesetUnavailable(f"{path} has a malformed default_rules.{action} entry")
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
