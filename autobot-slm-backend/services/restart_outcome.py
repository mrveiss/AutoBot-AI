# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What is known about a service after code sync restarted it (#24021).

Three answers, not two. A unit that systemd reports as ``failed`` is a failure, and only that rolls an update back
(#11413): a slow cold start must not undo a good one. A service that answered, or kept running for the settle time, is
confirmed. Everything else is "not confirmed", which used to be reported as success.

The answers travel in the step log every resolve already carries. The lines are written and read here only, so they
survive in a job row while the SLM backend restarts itself.
"""

from __future__ import annotations

import asyncio
import math
from contextvars import ContextVar
from typing import Awaitable, Callable, Dict, Iterable, List, NamedTuple, Optional, Tuple

from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.subprocess_reap import communicate_or_kill

logger = get_logger(__name__)

#: How long a service without a health URL must keep running before it counts as confirmed.
UNIT_SETTLE_S = env_float_clamped("AUTOBOT_UNIT_SETTLE_SECONDS", 30.0, min_v=1.0, max_v=600.0)
_MIN_INTERVAL_S = 0.5
_SYSTEMCTL_TIMEOUT_S = 5.0

#: Job status next to ``completed``, ``failed`` and ``blocked``; fits the column's String(20).
RESOLVE_STATUS_NOT_CONFIRMED = "not_confirmed"
OWN_RESTART_UNDER_WAY = "restart: this process is being stopped for its own restart"
ROLLBACK_STARTED = "rollback: started"
_NOT_CONFIRMED_PREFIX = "health: not confirmed: "
_UNKNOWN_UNIT_PREFIX = "restart: FAILED for "
#: What ``systemctl restart`` returns for a unit this machine does not have.
_NOT_INSTALLED = 5


class UnitReading(NamedTuple):
    """One ``systemctl show`` of a unit."""

    load: str
    active: str
    restarts: str


def not_confirmed_step(service: str, why: str) -> str:
    """The step line that says *service* was restarted and nothing shows that it works."""
    return f"{_NOT_CONFIRMED_PREFIX}{service}: {why}"


def not_confirmed_services(steps: Iterable[str]) -> List[str]:
    """The services the step log calls not confirmed, each once."""
    lines = (step[len(_NOT_CONFIRMED_PREFIX) :] for step in steps if step.startswith(_NOT_CONFIRMED_PREFIX))
    return list(dict.fromkeys(line.partition(":")[0] for line in lines))


def unknown_unit_step(roles: Iterable[str]) -> str:
    """The step line for *roles* whose service no manifest names, so that it was not restarted (#16025)."""
    return f"{_UNKNOWN_UNIT_PREFIX}{', '.join(roles)}: no usable role manifest names the service to restart"


def failed_before_own_restart(steps: Iterable[str]) -> bool:
    """Whether a saved step log already holds a failure: the start that finishes the job must not call it a success."""
    return any(step == ROLLBACK_STARTED or step.startswith(_UNKNOWN_UNIT_PREFIX) for step in steps)


def resolve_outcome(component: str, steps: List[str], ok: bool) -> Tuple[str, bool, str]:
    """(job status, success, message) of a finished resolve; only a confirmed one is a success."""
    if not ok:
        return "failed", False, f"The update of {component} failed — see post_steps"
    resynced = f"Resynced {component} from code_source"
    services = not_confirmed_services(steps)
    if OWN_RESTART_UNDER_WAY in steps:
        services.append("the SLM backend (restarting)")
    if services:
        return (
            RESOLVE_STATUS_NOT_CONFIRMED,
            False,
            f"{resynced}, but not confirmed: {', '.join(services)} did not show that it works — see post_steps",
        )
    return "completed", True, resynced


async def read_unit(unit: str) -> Optional[UnitReading]:
    """What systemd says about *unit*, or None when it could not be asked."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *("systemctl", "show", "-p", "LoadState,ActiveState,NRestarts", unit),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await communicate_or_kill(proc, timeout=_SYSTEMCTL_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 -- unknown is an answer here, and never "healthy"
        logger.warning("could not read the state of %s: %r", unit, exc)
        return None
    values: Dict[str, str] = dict(
        line.split("=", 1) for line in out.decode("utf-8", "replace").splitlines() if "=" in line
    )
    if not values.get("ActiveState"):
        return None
    return UnitReading(values.get("LoadState", ""), values["ActiveState"], values.get("NRestarts", ""))


def _absent_step(unit: str) -> str:
    return f"restart: {unit} is not installed on this machine — skipped"


async def installed_units(units: List[str], steps: List[str]) -> List[str]:
    """*units* without those this machine does not have; a unit whose state cannot be read stays in."""
    readings = await asyncio.gather(*(read_unit(unit) for unit in units))
    absent = [unit for unit, reading in zip(units, readings) if reading and reading.load == "not-found"]
    steps.extend(_absent_step(unit) for unit in absent)
    return [unit for unit in units if unit not in absent]


def _stopped_in_between(readings: List[Optional[UnitReading]]) -> bool:
    """Whether the unit was seen running and, later, not running."""
    states = [reading.active for reading in readings if reading is not None]
    since_up = states[states.index("active") :] if "active" in states else []
    return any(state not in ("active", "reloading") for state in since_up)


def _settled_step(unit: str, readings: List[Optional[UnitReading]], settle: float) -> str:
    """The step line for a unit that did not fail within *settle* seconds."""
    first, last = readings[0], readings[-1]
    if last is not None and last.load == "not-found":
        return _absent_step(unit)
    if first is None or last is None:
        return not_confirmed_step(unit, "its state could not be read")
    if last.active != "active":
        return not_confirmed_step(unit, f"unit is '{last.active}' after {settle:.0f}s")
    if last.restarts != first.restarts:
        return not_confirmed_step(unit, f"systemd had to start it again within {settle:.0f}s")
    if _stopped_in_between(readings):
        return not_confirmed_step(unit, f"it did not keep running for {settle:.0f}s")
    return f"health: {unit} still running after {settle:.0f}s"


async def _watch_unit(unit: str, interval: float, settle: float) -> Tuple[bool, str]:
    """(False on a failed unit, step line): watch *unit* for the settle time."""
    interval = max(interval, _MIN_INTERVAL_S)
    readings = [await read_unit(unit)]
    for _ in range(math.ceil(settle / interval)):
        if readings[-1] is not None and readings[-1].active == "failed":
            break
        await asyncio.sleep(interval)
        readings.append(await read_unit(unit))
    if readings[-1] is not None and readings[-1].active == "failed":
        logger.error("health: %s unit failed after its restart", unit)
        return False, f"health: {unit} unit entered 'failed' state"
    return True, _settled_step(unit, readings, settle)


async def watch_units(units: List[str], steps: List[str], *, interval: float, settle: Optional[float] = None) -> bool:
    """Watch just-restarted *units* side by side; False only when systemd reports one as failed.

    A unit this machine does not have (an optional one) is left out; when it has none of them, nothing was confirmed.
    """
    window = UNIT_SETTLE_S if settle is None else settle
    results = await asyncio.gather(*(_watch_unit(unit, interval, window) for unit in units))
    steps.extend(step for _, step in results)
    if units and all(step == _absent_step(unit) for unit, (_, step) in zip(units, results)):
        steps.append(not_confirmed_step(units[-1], "this machine has none of the component's services"))
    return all(ok for ok, _ in results)


#: Called with the step log just before this process restarts its own unit: nothing after that restart is sure to run.
_before_own_restart: ContextVar[Optional[Callable[[List[str]], Awaitable[None]]]] = ContextVar(
    "before_own_restart", default=None
)


def on_own_restart(save: Callable[[List[str]], Awaitable[None]]) -> None:
    """Have *save* called before this task restarts the unit it runs under; the last registration counts."""
    _before_own_restart.set(save)


async def announce_own_restart(steps: List[str]) -> bool:
    """Run the registered save; False when the restart must not follow, because the save failed.

    The next start would find an interrupted job and run the whole update a second time. The step log says so instead.
    """
    save = _before_own_restart.get()
    if save is None:
        return True
    try:
        await save(steps)
    except Exception:
        logger.exception("could not save the resolve job before the SLM backend restarts")
        steps.append(
            not_confirmed_step("the SLM backend", "not restarted, because this job's state could not be saved")
        )
        return False
    return True


def restart_step(unit: str, returncode: Optional[int], *, own: bool) -> Optional[str]:
    """The extra step line for a ``systemctl restart`` that returned, or None when it says nothing new.

    ``None`` as *returncode* is a restart that timed out or could not be started. Unless it succeeded, the process from
    before the update may be the one that answers the check. Our own unit's restart normally does not return at all: a
    signalled ``systemctl`` was stopped together with this process, so that restart is happening.
    """
    if own and returncode is not None and (returncode < 0 or returncode >= 128):
        return OWN_RESTART_UNDER_WAY
    if returncode == _NOT_INSTALLED or (returncode == 0 and not own):
        return None
    return not_confirmed_step(unit, "its restart did not succeed, so the code from before may still be running")
