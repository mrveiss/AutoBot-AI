# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Process Management API (#1406)

Endpoints for spawning background processes, querying their status,
streaming logs, sending signals, and listing processes per agent.
"""

import asyncio
import codecs
import os
from collections.abc import Iterator

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse

from api.schemas_common import DataResponse
from api.schemas_system import (
    AgentProcessesData,
    ProcessSignalData,
    ProcessStatusData,
    SignalRequest,
    SpawnRequest,
    SpawnResponse,
)
from api.ws_security import enforce_ws_admin, enforce_ws_origin
from auth_middleware import check_admin_permission
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.websocket_subprotocol import accept_websocket
from constants.threshold_constants import TimingConstants
from services.process_adapter_service import ProcessAdapterService

logger = get_logger(__name__)
router = APIRouter()

_LOG_PART_MAX = 256 * 1024  # bytes of a log sent in one message

# Module-level singleton; initialised by application lifespan or DI.
_process_svc: ProcessAdapterService | None = None


def set_process_adapter_service(svc: ProcessAdapterService) -> None:
    """Register the ProcessAdapterService singleton (#1406)."""
    global _process_svc
    _process_svc = svc


def _get_service() -> ProcessAdapterService:
    """Return the active ProcessAdapterService or raise 503 (#1406)."""
    if _process_svc is None:
        raise HTTPException(status_code=503, detail="Process adapter service unavailable")
    return _process_svc


# -- Endpoints -------------------------------------------------------------


@router.post("/processes/spawn", response_model=SpawnResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="spawn_process",
    error_code_prefix="PROCESS_MANAGEMENT",
)
async def spawn_process(
    body: SpawnRequest,
    _admin: bool = Depends(check_admin_permission),
) -> SpawnResponse:
    """Start a new background process for an agent (#1406)."""
    svc = _get_service()
    process_id = await svc.spawn_process(
        agent_id=body.agent_id,
        command=body.command,
        args=body.args,
        timeout_seconds=body.timeout_seconds,
        task_id=body.task_id,
    )
    logger.info("Spawned process %s for agent %s", process_id, body.agent_id)
    return SpawnResponse(
        process_id=process_id,
        status="queued",
        message="Process queued for execution",
    )


@router.get("/processes/{process_id}", response_model=DataResponse[ProcessStatusData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_process_status",
    error_code_prefix="PROCESS_MANAGEMENT",
)
async def get_process_status(
    process_id: str,
    _admin: bool = Depends(check_admin_permission),
) -> JSONResponse:
    """Return status and log excerpt for a process (#1406)."""
    svc = _get_service()
    data = await svc.get_process_status(process_id)
    if data is None:
        raise HTTPException(status_code=404, detail=f"Process {process_id!r} not found")
    return JSONResponse(status_code=200, content=data)


@router.get("/processes/{process_id}/logs", response_model=None)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_process_logs",
    error_code_prefix="PROCESS_MANAGEMENT",
)
async def get_process_logs(
    process_id: str,
    _admin: bool = Depends(check_admin_permission),
) -> Response:
    """Return the log output of a process so far (#1406)."""
    svc = _get_service()
    data = await svc.get_process_status(process_id)
    if data is None:
        raise HTTPException(status_code=404, detail=f"Process {process_id!r} not found")
    log_path = data.get("log_path")
    size = await asyncio.to_thread(_log_size, log_path)
    if size is None:
        return PlainTextResponse(content=data.get("log_excerpt") or "", status_code=200)
    return StreamingResponse(_log_parts(log_path, size), media_type="text/plain")


@router.post("/processes/{process_id}/signal", response_model=DataResponse[ProcessSignalData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="signal_process",
    error_code_prefix="PROCESS_MANAGEMENT",
)
async def signal_process(
    process_id: str,
    body: SignalRequest,
    _admin: bool = Depends(check_admin_permission),
) -> JSONResponse:
    """Send a POSIX signal to a running process (#1406)."""
    svc = _get_service()
    try:
        delivered = await svc.signal_process(process_id, body.signal)
    except ValueError:
        raise HTTPException(status_code=400, detail="Request failed")
    if not delivered:
        raise HTTPException(
            status_code=409,
            detail=f"Process {process_id!r} is not running or already exited",
        )
    return JSONResponse(
        status_code=200,
        content={"process_id": process_id, "signal": body.signal, "delivered": True},
    )


@router.get("/agents/{agent_id}/processes", response_model=DataResponse[AgentProcessesData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_agent_processes",
    error_code_prefix="PROCESS_MANAGEMENT",
)
async def list_agent_processes(
    agent_id: str,
    status: str | None = Query(default=None, description="Filter by status"),
    limit: int = Query(default=20, ge=1, le=200),
    _admin: bool = Depends(check_admin_permission),
) -> JSONResponse:
    """List recent processes for an agent with optional status filter (#1406)."""
    svc = _get_service()
    processes = await svc.get_agent_processes(agent_id=agent_id, status_filter=status, limit=limit)
    return JSONResponse(
        status_code=200,
        content={"agent_id": agent_id, "processes": processes, "total": len(processes)},
    )


@router.websocket("/processes/{process_id}/stream")
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="stream_process_logs",
    error_code_prefix="PROCESS_MANAGEMENT",
)
async def stream_process_logs(
    websocket: WebSocket,
    process_id: str,
) -> None:
    """Stream log output for a running process via WebSocket (#1777).

    Tails the log file and pushes new lines to the client every 500ms.
    Closes when the process completes or the client disconnects.

    #14965, #24129: an administrator, as on the other routes of this file. The
    SLM's nginx checks the admin session first (#16374) and hands it on in
    ``Authorization``; the subprotocol it sends is the literal ``bearer``, which
    must be echoed on ``accept()``: RFC 6455 4.2.2 requires the server to
    choose one of the client's offered subprotocols, and a browser fails the
    handshake if none is echoed (matches the convention in
    ``autobot-slm-backend/api/websocket.py``'s ``ConnectionManager.connect``).

    #16457 review: the echo selection used to be a local ``startswith("bearer")``
    check, which echoed ``bearer`` for an offer like ``bearerX`` that was never
    actually made -- the browser would then refuse the handshake it caused.
    ``accept_websocket`` does the exact-match negotiation instead.
    """
    # The SLM origin is on the allowlist; a same-origin match alone still admits nobody here (#23205).
    if not await enforce_ws_origin(websocket, same_origin=False):
        return
    if not await enforce_ws_admin(websocket):
        return
    await accept_websocket(websocket)
    svc = _get_service()
    tail, excerpt_sent = _LogTail(), False
    try:
        while True:
            data = await svc.get_process_status(process_id)
            if data is None:
                await websocket.send_json({"error": "Process not found"})
                break
            ended = data.get("status") in ("completed", "failed", "timed_out", "cancelled")
            log_path = data.get("log_path")
            if log_path and await asyncio.to_thread(os.path.isfile, log_path):
                while added := await asyncio.to_thread(tail.read_added, log_path):
                    await websocket.send_text(added)
                if ended and (rest := tail.finish()):
                    await websocket.send_text(rest)
            elif data.get("log_excerpt") and not excerpt_sent and not tail.position:
                await websocket.send_text(data["log_excerpt"])
                excerpt_sent = True
            if ended:
                await websocket.send_json({"done": True, "status": data["status"]})
                break
            await asyncio.sleep(TimingConstants.SHORT_DELAY)
    except Exception:
        pass
    finally:
        try:
            await websocket.close()
        except Exception:
            pass


# -- Internal helpers ------------------------------------------------------


class _LogTail:
    """Reads what a log file gained since the last read, for one viewer (#24129)."""

    def __init__(self) -> None:
        self.position = 0
        # Keeps the first half of a character that a read cut in two until the other half arrives.
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    def read_added(self, log_path: str) -> str:
        """The next part of what was added since the last call, or "" when there is no more."""
        try:
            with open(log_path, "rb") as fh:
                fh.seek(self.position)
                added = fh.read(_LOG_PART_MAX)
        except OSError as exc:
            logger.warning("Could not read log file %s: %s", log_path, exc)
            return ""
        self.position += len(added)
        return self._decoder.decode(added)

    def finish(self) -> str:
        """What stands for a character that stayed cut when the output ended."""
        return self._decoder.decode(b"", True)


def _log_size(log_path: str | None) -> int | None:
    """How many bytes the log holds now, or None when there is no such file."""
    return os.path.getsize(log_path) if log_path and os.path.isfile(log_path) else None


def _log_parts(log_path: str, size: int) -> Iterator[str]:
    """A log in parts, until *size* bytes are reached: it can be large, and may still grow (#24129)."""
    tail = _LogTail()
    while tail.position < size and (added := tail.read_added(log_path)):
        yield added
    yield tail.finish() if tail.position or not size else "Log file unavailable"
