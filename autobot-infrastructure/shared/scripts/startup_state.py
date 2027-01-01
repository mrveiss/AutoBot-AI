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
from typing import Any, Dict, Optional, Set, Tuple

import psutil
import repo_root_bootstrap  # noqa: E402,F401 - puts the repo root on sys.path (#22566)

from autobot_shared.generated_file_output import write_atomically  # noqa: E402
from autobot_shared.process_group import (  # noqa: E402
    ProcessGroupSurvivedError,
    process_group_is_running,
    stop_process_group_id,
)

#: How far two readings of one process's start time may differ: the kernel's boot time moves with the clock.
_SAME_START_S = 1.0


def _encode(value: Any) -> str:
    """An enum is saved as its value, which is what loading it again expects."""
    return value.value if isinstance(value, Enum) else str(value)


def _read_records(path: Path) -> Dict[str, dict]:
    """The saved components; {} without a file. An unreadable file raises (OSError, ValueError)."""
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _judge(record: dict, written_at: float) -> Optional[bool]:
    """None: nothing of this record runs. True: its group runs and is certainly ours. False: it runs, cannot tell.

    While our group has a member its number is not handed out again, so a leader with another start time means
    ours is gone. Without a leader nothing shows whose the group is. A record from before ``pid_started`` counts
    as ours only when the leader is no younger than the file that recorded it.
    """
    pid = record.get("pid")
    if record.get("state") == "stopped" or not isinstance(pid, int) or pid <= 1:
        return None
    if not process_group_is_running(pid):
        return None
    try:
        created = psutil.Process(pid).create_time()
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False
    started = record.get("pid_started")
    if started is None:
        return created <= record.get("recorded_at", written_at)
    return True if abs(created - started) <= _SAME_START_S else None


def _running_groups(path: Path) -> Dict[str, Tuple[int, bool]]:
    """``{name: (pid, certainly ours)}`` of each record whose process group may still be running for us."""
    records = _read_records(path)
    if not records:
        return {}
    written_at = path.stat().st_mtime
    judged = {name: (record, _judge(record, written_at)) for name, record in records.items()}
    return {name: (record["pid"], ours) for name, (record, ours) in judged.items() if ours is not None}


def write_state(path: Path, components: Dict[str, Any]) -> None:
    """Save *components*. A record that may still run and that this process knows nothing of is kept."""
    data = {name: asdict(component) for name, component in components.items()}
    earlier = _read_records(path)
    for name in _running_groups(path):
        if name not in data or data[name]["pid"] is None:
            # An old record is judged by the time it was written, which this save moves on: keep that time.
            data[name] = {"recorded_at": path.stat().st_mtime, **earlier[name]}
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomically(path, json.dumps(data, indent=2, default=_encode))  # never a half-written only record


def blocked_by_earlier_run(path: Path, targets: Set[str], logger: logging.Logger) -> bool:
    """True when a target's process group from an earlier run still runs: a second copy would collide with it."""
    try:
        running = _running_groups(path)
    except (OSError, ValueError) as e:
        logger.error("Cannot read %s, so nothing is started: %s", path, e)
        return True
    blockers = sorted(targets & set(running))
    for name in blockers:
        pid, ours = running[name]
        advice = "stop it with --stop" if ours else "it may not be ours: check it and stop it by hand"
        logger.error("%s may still be running from an earlier run (PID %s); %s", name, pid, advice)
    return bool(blockers)


def stop_recorded(path: Path, logger: logging.Logger) -> bool:
    """Stop every recorded group that is certainly ours; True when none is left and the file is gone."""
    try:
        running = _running_groups(path)
    except (OSError, ValueError) as e:
        logger.error("Cannot read %s, so nothing is stopped: %s", path, e)
        return False
    for name, (pid, ours) in running.items():
        if not ours:
            logger.error("%s (PID %s) is running but may not be ours, so it is not signalled; check it", name, pid)
            continue
        try:
            logger.info("Stopping %s (PID: %s)", name, pid)
            stop_process_group_id(pid)
            logger.info("%s stopped", name)
        except (ProcessGroupSurvivedError, OSError) as e:
            logger.error("%s is still running (PID %s): %s", name, pid, e)
    return forget_state_if_idle(path, logger)


def forget_state_if_idle(path: Path, logger: logging.Logger) -> bool:
    """Delete the state file only when nothing it records may still run; True when nothing does."""
    try:
        if _running_groups(path):
            return False
    except (OSError, ValueError) as e:
        logger.error("Cannot read %s, so it is kept: %s", path, e)
        return False
    path.unlink(missing_ok=True)
    return True
