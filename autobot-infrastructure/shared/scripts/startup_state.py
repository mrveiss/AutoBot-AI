# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The startup coordinator's state file: what an earlier run recorded, and what of it still runs (#19898)."""

import json
import logging
from dataclasses import asdict
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Set

import psutil
import repo_root_bootstrap  # noqa: E402,F401 - puts the repo root on sys.path (#22566)

from autobot_shared.process_group import (  # noqa: E402
    ProcessGroupSurvivedError,
    process_group_is_running,
    stop_process_group_id,
)


def _encode(value: Any) -> str:
    """An enum is saved as its value, which is what loading it again expects."""
    return value.value if isinstance(value, Enum) else str(value)


def _read_records(path: Path) -> Dict[str, dict]:
    """The saved components; {} without a file. An unreadable file raises (OSError, ValueError)."""
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _still_ours(record: dict, written_at: float) -> bool:
    """True when the recorded process group still runs and is not a later one under a reused pid."""
    pid = record.get("pid")
    if record.get("state") == "stopped" or not isinstance(pid, int) or pid <= 1:
        return False
    if not process_group_is_running(pid):
        return False
    try:
        return psutil.Process(pid).create_time() <= written_at
    except psutil.NoSuchProcess:
        return True  # the leader is gone and its group lives on


def running_components(path: Path) -> Dict[str, int]:
    """``{name: pid}`` of each recorded component whose process group is still running."""
    records = _read_records(path)
    if not records:
        return {}
    written_at = path.stat().st_mtime
    return {name: record["pid"] for name, record in records.items() if _still_ours(record, written_at)}


def write_state(path: Path, components: Dict[str, Any]) -> None:
    """Save *components*. A record that still runs and that this process knows nothing of is kept."""
    data = {name: asdict(component) for name, component in components.items()}
    earlier = _read_records(path)
    for name in running_components(path):
        if name in data and data[name]["pid"] is None:
            data[name] = earlier[name]
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, default=_encode)


def blocked_by_earlier_run(path: Path, targets: Set[str], logger: logging.Logger) -> bool:
    """True when a target's process group from an earlier run still runs: a second copy would collide with it."""
    try:
        running = running_components(path)
    except (OSError, ValueError) as e:
        logger.error("Cannot read %s, so nothing is started: %s", path, e)
        return True
    blockers = sorted(targets & set(running))
    for name in blockers:
        logger.error("%s is still running from an earlier run (PID %s); stop it with --stop", name, running[name])
    return bool(blockers)


def stop_recorded(path: Path, logger: logging.Logger) -> bool:
    """Stop every recorded group that still runs; True when none is left and the file is gone."""
    try:
        running = running_components(path)
    except (OSError, ValueError) as e:
        logger.error("Cannot read %s, so nothing is stopped: %s", path, e)
        return False
    for name, pid in running.items():
        try:
            logger.info("Stopping %s (PID: %s)", name, pid)
            stop_process_group_id(pid)
            logger.info("%s stopped", name)
        except (ProcessGroupSurvivedError, OSError) as e:
            logger.error("%s is still running (PID %s): %s", name, pid, e)
    return forget_state_if_idle(path, logger)


def forget_state_if_idle(path: Path, logger: logging.Logger) -> bool:
    """Delete the state file only when nothing it records still runs; True when nothing does."""
    try:
        if running_components(path):
            return False
    except (OSError, ValueError) as e:
        logger.error("Cannot read %s, so it is kept: %s", path, e)
        return False
    path.unlink(missing_ok=True)
    return True
