# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Application-log API (#11302, #22159)

The error logs of AutoBot's own services live on the managed nodes as FILES, written through the
units' ``StandardError=append:``. They never reach journald, so the journalctl-based
``/nodes/{node_id}/services/{service_name}/logs`` cannot show them. These routes list the services
of a node that log this way and tail one of their files with the guarded execute primitives of
``api.nodes_execution`` (#3406). ``api/__init__.py`` mounts the router on the monitoring router, so
they are served as ``/api/monitoring/app-logs`` behind monitoring's guards and their own admin one.
"""

import asyncio
import re
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Dict, Iterable, List
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from typing_extensions import Annotated

from api.nodes_execution import _is_local_ip, _require_online_node, _run_command, _run_via_ssh
from autobot_shared.auth.permissions import Permission
from autobot_shared.env_utils import env_int_clamped, env_raw
from autobot_shared.fleet_constants import FLEET_INSTALL_ROOT
from autobot_shared.logging_manager import get_logger
from autobot_shared.secret_redaction import redact_text
from autobot_shared.ssot_ssh import effective_ssh_port, effective_ssh_user
from models.database import Node, Service
from services.auth import require_permission
from services.database import get_db

logger = get_logger(__name__)
router = APIRouter(prefix="/app-logs")

# Where the units append their logs on a node, the roles' ``*_log_dir`` values. Read in this order: a service
# (the SLM backend) or an install that keeps its log below the install root has no file in the first one.
_DEFAULT_LOG_DIRS = ("/var/log/autobot", f"{FLEET_INSTALL_ROOT}/logs")


def _log_dirs(raw: str | None) -> tuple[str, ...]:
    """The directories in *raw* (separated by ``:``); the default ones when it names no absolute path."""
    entries = [entry for entry in (raw or "").split(":") if entry]
    absolute = tuple(entry.rstrip("/") for entry in entries if entry.startswith("/"))
    if len(absolute) < len(entries):
        logger.warning("SLM_APP_LOG_DIRS: %d entries are no absolute path, ignored", len(entries) - len(absolute))
    return absolute or _DEFAULT_LOG_DIRS


APP_LOG_DIRS = _log_dirs(env_raw("SLM_APP_LOG_DIRS"))
# ``tail``'s own exit code for a file it could not open, and the execute helpers' for a command that took too long.
_TAIL_FILE_UNREADABLE = 1
_TIMED_OUT = 124

# Lines read through ``tail``: the whole file is never loaded.
APP_LOG_TAIL_LINES = env_int_clamped("SLM_APP_LOG_TAIL_LINES", 2000, min_v=1, max_v=50_000)
APP_LOG_TAIL_TIMEOUT_SECONDS = env_int_clamped("SLM_APP_LOG_TAIL_TIMEOUT_SECONDS", 15, min_v=1)

# Every unit template of ours follows one rule: ``autobot-<name>.service`` appends its errors to
# ``<name>-error.log``, and an instance ``autobot-<name>@<instance>`` to ``<name>-<instance>-error.log``.
# So the registry of a node's units names its log files, and a new service needs no entry here.
_UNIT_PREFIX = "autobot-"
# A registered name is node-controlled input: one that could leave the directory names no file.
_LOG_SERVICE_RE = re.compile(r"[A-Za-z0-9_-]{1,64}(?:@[A-Za-z0-9_-]{1,64})?")

# The time a log line starts with, e.g. "2026-07-23 10:00:00,123" or "2026-07-23T10:00:00.123Z"; the task
# queue's workers write theirs in a bracket: "[2026-07-23 10:00:00,123: INFO/MainProcess]".
_APP_LOG_TS_RE = re.compile(r"\[?(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?)")
_APP_LOG_LEVEL_RE = re.compile(r"\b(CRITICAL|ERROR|WARNING|WARN|INFO|DEBUG)\b")


class AppLogEntry(BaseModel):
    """A single parsed line from an on-node application log file (Issue #11302)."""

    line_number: int
    # None: neither this line nor one before it in the part of the file that was read has a time
    timestamp: datetime | None = None
    # True when the line has no time of its own, so it is the time of the last line before it that has one
    timestamp_inherited: bool = False
    severity: str | None = None
    message: str


class AppLogsResponse(BaseModel):
    """Paginated application-log query response (Issue #11302)."""

    entries: List[AppLogEntry]
    total: int
    page: int
    per_page: int
    node_id: str
    service: str
    # False when the file is not there or could not be read: no entries is then not the same as nothing logged
    log_available: bool


class AppLogServicesResponse(BaseModel):
    """The services of a node whose application log can be asked for (#22159)."""

    node_id: str
    services: List[str]


def app_log_files(unit_names: Iterable[str]) -> Dict[str, str]:
    """Service name -> log file name, for the AutoBot units among *unit_names*, sorted by service."""
    files: Dict[str, str] = {}
    for unit in unit_names:
        service = unit.removesuffix(".service")
        if not service.startswith(_UNIT_PREFIX):
            continue
        service = service.removeprefix(_UNIT_PREFIX)
        if _LOG_SERVICE_RE.fullmatch(service):
            files[service] = f"{service.replace('@', '-')}-error.log"
    return dict(sorted(files.items()))


async def _registered_log_files(db: AsyncSession, node_id: str) -> Dict[str, str]:
    """The log files of the services registered for *node_id*: the one list both routes use. 404 without the node."""
    units = (await db.execute(select(Service.service_name).where(Service.node_id == node_id))).scalars().all()
    if not units:
        node = await db.execute(select(Node.node_id).where(Node.node_id == node_id))
        if node.scalar_one_or_none() is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Node {node_id!r} not found")
    return app_log_files(units)


def _parse_app_log_timestamp(prefix: str, zone: tzinfo = timezone.utc) -> datetime | None:
    """Best-effort parse of a log line's time, in *zone* when it names none itself; None if unparseable."""
    candidate = prefix.replace(",", ".")
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=zone)
    return parsed


def _parse_app_log_line(raw: str, line_number: int, zone: tzinfo = timezone.utc) -> AppLogEntry:
    """Parse one raw log line into an AppLogEntry (best-effort timestamp/level, redacted message).

    Every returned line passes the one redactor (#12242, #17336): the viewer never shows a secret a service logged.
    """
    ts_match = _APP_LOG_TS_RE.match(raw)
    timestamp = _parse_app_log_timestamp(ts_match.group(1), zone) if ts_match else None

    level_match = _APP_LOG_LEVEL_RE.search(raw[:200])
    severity = level_match.group(1).upper() if level_match else None
    if severity == "WARN":
        severity = "WARNING"

    return AppLogEntry(
        line_number=line_number,
        timestamp=timestamp,
        severity=severity,
        message=redact_text(raw),
    )


async def _run_on_node(node: Node, tokens: List[str]) -> tuple[int, str, str]:
    """Run *tokens* on *node* through the guarded local/SSH helpers of api.nodes_execution (#3406, #23785)."""
    if _is_local_ip(node.ip_address or ""):
        return await _run_command(tokens, APP_LOG_TAIL_TIMEOUT_SECONDS)
    ssh_user = effective_ssh_user(node.ssh_user)
    ssh_port = effective_ssh_port(node.ssh_port)
    return await _run_via_ssh(node.ip_address, ssh_user, ssh_port, tokens, APP_LOG_TAIL_TIMEOUT_SECONDS)


async def _tail_app_log_file(node: Node, filename: str) -> List[str] | None:
    """The last APP_LOG_TAIL_LINES lines of *filename* in the first log directory that has it, else None.

    None means that ``tail`` ran and could not open the file. A node that did not run it at all is a 502 or a 504:
    nothing is known about its log then.
    """
    for directory in APP_LOG_DIRS:
        exit_code, stdout, stderr = await _run_on_node(
            node, ["tail", "-n", str(APP_LOG_TAIL_LINES), f"{directory}/{filename}"]
        )
        if exit_code == 0:
            return stdout.splitlines()
        logger.info(
            "app-logs: tail non-zero exit for %s/%s on node=%s (exit=%d): %s",
            directory,
            filename,
            node.node_id,
            exit_code,
            stderr.strip(),
        )
        if exit_code == _TIMED_OUT:
            raise HTTPException(status.HTTP_504_GATEWAY_TIMEOUT, detail="The node did not answer in time")
        if exit_code != _TAIL_FILE_UNREADABLE:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail="The log could not be read on the node")
    return None


async def _named_node_zone(node: Node) -> tzinfo | None:
    """The zone the node's clock is set to, with its clock changes; None when it gives no name known here."""
    exit_code, stdout, _ = await _run_on_node(node, ["readlink", "-f", "/etc/localtime"])
    _, found, name = stdout.strip().partition("/zoneinfo/")
    if exit_code != 0 or not found:
        return None
    try:
        return ZoneInfo(name)
    except (LookupError, ValueError, OSError):  # not in this machine's zone data, or no zone's name at all
        return None


async def _node_time_zone(node: Node) -> tzinfo:
    """The node's time zone: the services write local time without naming one.

    The zone by its name, so that a line from before a clock change has the offset of its own day. Without a name
    the offset the node has now, and UTC when it does not give that either.
    """
    if zone := await _named_node_zone(node):
        return zone
    exit_code, stdout, _ = await _run_on_node(node, ["date", "+%z"])
    try:
        if exit_code == 0:
            return datetime.strptime(stdout.strip(), "%z").tzinfo or timezone.utc
    except ValueError:
        pass  # not an offset: reported below like a command that failed
    logger.warning("app-logs: node=%s did not give its time zone (exit=%d), UTC is used", node.node_id, exit_code)
    return timezone.utc


def _filter_app_log_entries(
    entries: List[AppLogEntry],
    severity: str | None,
    q: str | None,
    cutoff: datetime,
) -> List[AppLogEntry]:
    """Apply severity/text/since filters to parsed app-log entries."""
    filtered = entries
    if severity:
        want = severity.upper()
        want = "WARNING" if want == "WARN" else want
        filtered = [e for e in filtered if e.severity == want]
    if q:
        needle = q.lower()
        filtered = [e for e in filtered if needle in e.message.lower()]
    filtered = [e for e in filtered if e.timestamp is None or e.timestamp >= cutoff]
    return filtered


def _paginate_app_log_entries(entries: List[AppLogEntry], page: int, per_page: int) -> tuple[List[AppLogEntry], int]:
    """Return (page slice, total count) for the newest-first entry list."""
    total = len(entries)
    start = (page - 1) * per_page
    return entries[start : start + per_page], total


def _build_app_log_entries(raw_lines: List[str], zone: tzinfo = timezone.utc) -> List[AppLogEntry]:
    """Parse raw tailed lines into newest-first AppLogEntry objects.

    A line without a time (a traceback, a web server's line) was written after the line before it: it takes that
    line's time and says so. One with no timed line before it keeps none.
    """
    entries: List[AppLogEntry] = []
    last_time: datetime | None = None
    for line_number, raw in enumerate(raw_lines, start=1):
        entry = _parse_app_log_line(raw, line_number, zone)
        if entry.timestamp is None and last_time is not None:
            entry.timestamp, entry.timestamp_inherited = last_time, True
        last_time = entry.timestamp
        entries.append(entry)
    entries.reverse()  # newest-first, matching /logs ordering
    return entries


async def _app_log_file_of(db: AsyncSession, node_id: str, service: str) -> str:
    """The log file of a service registered on the node; 400 for any other name.

    Only a registered name reaches the file system, as the file name derived from it: never the request's text.
    """
    filename = (await _registered_log_files(db, node_id)).get(service)
    if filename is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown service {service!r}: it is not registered on this node",
        )
    return filename


async def _get_app_logs_core(
    db: AsyncSession,
    node_id: str,
    service: str,
    severity: str | None = None,
    hours: int = 1,
    q: str | None = None,
    page: int = 1,
    per_page: int = 100,
) -> AppLogsResponse:
    """Core app-logs implementation with plain (non-Query) defaults — unit-testable in isolation (#11302)."""
    filename = await _app_log_file_of(db, node_id, service)
    node = await _require_online_node(node_id, db)
    zone, raw_lines = await asyncio.gather(_node_time_zone(node), _tail_app_log_file(node, filename))
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    filtered = _filter_app_log_entries(_build_app_log_entries(raw_lines or [], zone), severity, q, cutoff)
    page_entries, total = _paginate_app_log_entries(filtered, page, per_page)
    return AppLogsResponse(
        entries=page_entries,
        total=total,
        page=page,
        per_page=per_page,
        node_id=node_id,
        service=service,
        log_available=raw_lines is not None,
    )


@router.get("/services", response_model=AppLogServicesResponse)
async def get_app_log_services(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(require_permission(Permission.ADMIN_SYSTEM))],
    node_id: str = Query(...),
) -> AppLogServicesResponse:
    """The AutoBot services registered on a node (#22159); one that logs to the journal answers no log available."""
    return AppLogServicesResponse(node_id=node_id, services=list(await _registered_log_files(db, node_id)))


@router.get("", response_model=AppLogsResponse)
async def get_app_logs(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(require_permission(Permission.ADMIN_SYSTEM))],
    node_id: str = Query(...),
    service: str = Query(...),
    severity: str | None = Query(None),
    hours: int = Query(1, ge=1, le=168),
    q: str | None = Query(None, max_length=256),
    page: int = Query(1, ge=1),
    per_page: int = Query(100, ge=1, le=500),
) -> AppLogsResponse:
    """Tail an application-log file on a node, filtered/paginated (Issue #11302)."""
    return await _get_app_logs_core(db, node_id, service, severity, hours, q, page, per_page)
