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

import repo_root_bootstrap  # noqa: E402,F401 - puts the repo root on sys.path (#22566)

from autobot_shared.generated_file_output import exclusive_file_lock, write_atomically  # noqa: E402
from autobot_shared.process_group import (  # noqa: E402
    ProcessGroupSurvivedError,
    boot_id,
    process_group_is_running,
    process_start_id,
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


def _judge(record: dict) -> Optional[bool]:
    """None: nothing of this record runs. True: its group runs and is certainly ours. False: it runs, cannot tell.

    While our group has a member its number is not handed out again, so a leader with another start id means
    ours is gone, as does a record of an earlier boot. Without a leader, without /proc, or for a record that
    holds no start id, nothing shows whose the group is.
    """
    pid = record.get("pid")
    if record.get("state") == "stopped" or not isinstance(pid, int) or pid <= 1:
        return None
    started = record.get("pid_started")
    if not isinstance(started, str):
        started = None
    boot = boot_id()
    if started and boot and not started.startswith(f"{boot}:"):
        return None
    if not process_group_is_running(pid):
        return None
    current = process_start_id(pid)
    if started is None or current is None:
        return False
    return True if current == started else None


def _running_groups(path: Path) -> Dict[str, Tuple[int, bool]]:
    """``{name: (pid, certainly ours)}`` of each record whose process group may still be running for us."""
    judged = {name: (record, _judge(record)) for name, record in _read_records(path).items()}
    return {name: (record["pid"], ours) for name, (record, ours) in judged.items() if ours is not None}


def write_state(path: Path, components: Dict[str, Any]) -> None:
    """Save *components*. A record that may still run and that this process knows nothing of is kept."""
    data = {name: asdict(component) for name, component in components.items()}
    with exclusive_file_lock(path):  # read and write as one: another coordinator writes this file too
        earlier = _read_records(path)
        for name in _running_groups(path):
            if name not in data or data[name]["pid"] is None:
                data[name] = earlier[name]
        write_atomically(path, json.dumps(data, indent=2, default=_encode))  # never a half-written only record


def adopt_ready_dependencies(path: Path, components: Dict[str, Any], targets: Set[str]) -> None:
    """Count a dependency outside *targets* as ready when an earlier run's ready group is certainly ours."""
    needed = {dep for name in targets for dep in components[name].dependencies} - targets
    for name, record in _read_records(path).items():
        if name in needed and name in components and record.get("state") == "ready" and _judge(record) is True:
            component = components[name]
            component.state = type(component.state).READY
            component.pid, component.pid_started = record["pid"], record["pid_started"]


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
    with exclusive_file_lock(path):  # no start may write a record between the reading and the removal
        try:
            records = _read_records(path)
        except (OSError, ValueError) as e:
            logger.error("Cannot read %s, so nothing is stopped: %s", path, e)
            return False
        for name, record in records.items():
            _stop_record(name, record, logger)
        return forget_state_if_idle(path, logger)


def _stop_record(name: str, record: dict, logger: logging.Logger) -> None:
    """Judge one record and signal it straight away: stopping the ones before it takes time."""
    ours = _judge(record)
    if ours is None:
        return
    pid = record["pid"]
    if not ours:
        logger.error("%s (PID %s) is running but may not be ours, so it is not signalled; check it", name, pid)
        return
    try:
        logger.info("Stopping %s (PID: %s)", name, pid)
        stop_process_group_id(pid)
        logger.info("%s stopped", name)
    except (ProcessGroupSurvivedError, OSError) as e:
        logger.error("%s is still running (PID %s): %s", name, pid, e)


def forget_state_if_idle(path: Path, logger: logging.Logger) -> bool:
    """Delete the state file only when nothing it records may still run; True when nothing does."""
    try:
        with exclusive_file_lock(path):
            if _running_groups(path):
                return False
            path.unlink(missing_ok=True)
    except (OSError, ValueError) as e:
        logger.error("Cannot read %s, so it is kept: %s", path, e)
        return False
    return True
