# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Entrypoint for an isolated MCP bridge worker subprocess (#3229).

Spawned by :mod:`services.mcp_isolated_runtime` with one positional argument:
the bridge module name (e.g. ``filesystem_mcp``).  Applies rlimits and then
serves a line-delimited JSON-RPC loop on stdin/stdout.

Protocol (one JSON object per line):

    -> {"jsonrpc": "2.0", "id": 1, "method": "call",
        "params": {"tool": "<name>", "arguments": {...}}}
    <- {"jsonrpc": "2.0", "id": 1, "result": {...}}
    <- {"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "..."}}

Method ``ping`` returns ``{"pong": true}`` and is used for health checks.
Method ``shutdown`` closes the worker cleanly.

Bridge resolution strategy:
    The worker imports ``api.<bridge_module>`` and looks for a function named
    ``mcp_call_tool`` or, failing that, iterates FastAPI routes on the
    module-level ``router`` and calls the matching handler directly.  This
    keeps the existing in-process bridge code reusable without rewrites.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import logging
import os
import sys
from typing import Any, Callable, Dict, get_origin

from autobot_shared.stream_logging import route_console_to_stderr

# Stdout is the JSON-RPC pipe. Before anything that logs or imports a bridge: the protocol keeps a private handle
# to it, and file descriptor 1 (console logs, a stray print) points at stderr (#22474).
_PROTOCOL_FD = 1
if __name__ == "__main__":
    route_console_to_stderr()
    _PROTOCOL_FD = os.dup(1)
    os.dup2(2, 1)

from fastapi import HTTPException  # noqa: E402
from fastapi.encoders import jsonable_encoder  # noqa: E402
from fastapi.params import Depends  # noqa: E402
from pydantic import BaseModel, ValidationError  # noqa: E402

from autobot_shared.async_compat import run_or_schedule  # noqa: E402
from autobot_shared.auth.jwt_core import JWTDecodeError, JWTExpiredError  # noqa: E402
from autobot_shared.auth.mcp_tool_permissions import required_permission  # noqa: E402
from autobot_shared.auth.permissions import is_admin_role, role_has_permission  # noqa: E402
from autobot_shared.env_utils import parse_flag_or_default  # noqa: E402
from autobot_shared.logging_manager import get_logger, setup_logging  # noqa: E402
from autobot_shared.security.failure_description import describe_failure  # noqa: E402
from autobot_shared.security.redaction import safe_log_text  # noqa: E402
from autobot_shared.ssot_config import config  # noqa: E402
from services.mcp_isolation_config import (  # noqa: E402
    RESULT_TOO_LARGE_CODE,
    RPC_LINE_LIMIT_BYTES,
    apply_rlimits,
    renew_cpu_allowance,
)
from services.mcp_tool_routes import (  # noqa: E402
    ADMIN_GATED_BRIDGES,
    GET_TOOLS,
    TOOL_ROUTE_NAMES,
    WRITE_REFUSAL,
    invalid_arguments_text,
    run_task_id,
)
from services.worker_call_context import sent_call_context  # noqa: E402
from utils.workspaces_root import bind_workspace_claim  # noqa: E402

logger = get_logger("mcp_worker")

# Run-scoped JWT is enforced on every ``call`` request when MCP_RUN_JWT_ENFORCE
# is on (#6473). It shipped defaulting ON; the #7437 config migration dropped
# the default to "" and silently turned it OFF (#13263).
# #13265 removed the blocker: services/mcp_dispatch.py now mints and forwards a
# run JWT on every isolated call, and the parent provisions RUN_JWT_SECRET into
# this scrubbed child's environment so the token can actually be verified.
# Flipping the default back to "1" belongs to #13263.
_JWT_ENFORCE = parse_flag_or_default("MCP_RUN_JWT_ENFORCE", config.mcp_run_jwt_enforce, False)

_JSONRPC = "2.0"


class ToolArgumentsError(Exception):
    """The arguments do not fit the tool's body model; the message names fields only."""


class CallerRefusedError(Exception):
    """No caller was passed with the call, or it may not use the tool."""


def _apply_rlimits() -> None:
    """Apply the memory, file and CPU limits (#3229). No process limit: see ``external_nproc_limit`` (#22474)."""
    apply_rlimits(
        cpu_seconds=0,  # renewed per request instead, so it never adds up over the worker's life (#22474)
        memory_mb=int(config.mcp_worker_mem_mb or 0),
        nofile=int(config.mcp_worker_nofile or 0),
    )
    renew_cpu_allowance(int(config.mcp_worker_cpu_seconds or 0))


def _load_bridge(bridge_module: str) -> Any:
    """Import and return the bridge module object."""
    mod_path = f"api.{bridge_module}"
    logger.info("worker: importing %s", mod_path)
    return importlib.import_module(mod_path)


def _tool_endpoint(bridge: Any, tool_name: str) -> Callable:
    """The handler of the route that serves *tool_name* on *bridge*."""
    router = getattr(bridge, "router", None)
    if router is None:
        raise RuntimeError(f"bridge {bridge.__name__} exposes no router or mcp_call_tool")

    suffix = f"/mcp/{TOOL_ROUTE_NAMES.get(tool_name, tool_name)}"
    method = "GET" if tool_name in GET_TOOLS else "POST"
    for route in router.routes:
        if method in (getattr(route, "methods", None) or set()) and getattr(route, "path", "").endswith(suffix):
            return route.endpoint
    raise RuntimeError(f"tool {tool_name} not found on bridge {bridge.__name__}")


def _body_argument(annotation: Any, tool_name: str, arguments: Dict[str, Any]) -> Any:
    """*arguments* as the handler declares its body: validated into a model, or as they are for a plain dict.

    Any other declaration (the request itself, an ``Annotated`` dependency, a single value) is something FastAPI
    would supply and a worker cannot, so the call is refused.
    """
    if annotation is inspect.Parameter.empty or annotation is dict or get_origin(annotation) is dict:
        return arguments
    if not (isinstance(annotation, type) and issubclass(annotation, BaseModel)):
        raise RuntimeError(f"tool {tool_name} declares a parameter a worker cannot supply")
    try:
        return annotation.model_validate(arguments)
    except ValidationError as exc:
        raise ToolArgumentsError(invalid_arguments_text(tool_name, [error["loc"] for error in exc.errors()])) from None


def _require_caller(bridge_name: str, tool_name: str, caller: Any) -> str:
    """The role of the call's caller; raises unless that role may use *tool_name*.

    This stands in for the route's and router's dependencies, which do not run here: the tool's declared
    permission (``check_mcp_tool_permission``) and, on an admin-only bridge, an administrator
    (``check_admin_permission``). *caller* is what the dispatcher judged, never anything from the arguments.
    """
    role = caller.get("role") if isinstance(caller, dict) else None
    permission = required_permission(tool_name)
    allowed = isinstance(role, str) and permission is not None and role_has_permission(role, permission.value)
    if allowed and bridge_name in ADMIN_GATED_BRIDGES:
        allowed = is_admin_role(role)
    if not allowed:
        raise CallerRefusedError(f"{tool_name}: no caller who may use this tool")
    return str(role)


def _endpoint_kwargs(
    bridge: Any, endpoint: Callable, tool_name: str, arguments: Dict[str, Any], role: str
) -> Dict[str, Any]:
    """The keyword arguments for *endpoint*, as FastAPI would build them from a JSON body.

    A parameter filled by ``Depends`` gets the value the dependency would return, or the call is refused; it is
    never left to its default. The admin gate returns True for an administrator, so it gets True when *role* is
    one. Any other dependency supplies a value that does not exist here.
    """
    admin_gate = getattr(bridge, "check_admin_permission", None)
    kwargs: Dict[str, Any] = {}
    for name, parameter in inspect.signature(endpoint, eval_str=True).parameters.items():
        if not isinstance(parameter.default, Depends):
            kwargs[name] = _body_argument(parameter.annotation, tool_name, arguments)
        elif admin_gate is not None and parameter.default.dependency is admin_gate and is_admin_role(role):
            kwargs[name] = True
        else:
            raise RuntimeError(f"tool {tool_name} needs a request dependency a worker cannot supply")
    return kwargs


async def _invoke_tool(bridge: Any, tool_name: str, arguments: Dict[str, Any], caller: Any = None) -> Dict[str, Any]:
    """Dispatch *tool_name* on *bridge* module for *caller* (``{"role": ...}``).

    A call without a caller who may use the tool is refused first. Then a module-level
    ``mcp_call_tool(name, arguments)`` coroutine is preferred; otherwise the handler of the tool's route (GET for
    the tools in ``GET_TOOLS``) is called with its arguments built by :func:`_endpoint_kwargs`.
    """
    role = _require_caller(bridge.__name__.rsplit(".", 1)[-1], tool_name, caller)
    if hasattr(bridge, "mcp_call_tool"):
        return await bridge.mcp_call_tool(tool_name, arguments)

    endpoint = _tool_endpoint(bridge, tool_name)
    result = endpoint(**_endpoint_kwargs(bridge, endpoint, tool_name, arguments, role))
    if inspect.isawaitable(result):
        result = await result
    return jsonable_encoder(result)


async def _validate_run_jwt_param(params: Dict[str, Any]) -> Dict[str, Any] | None:
    """Validate the ``run_jwt`` field in RPC params, returning claims or None.

    Returns ``None`` when JWT enforcement is disabled (``MCP_RUN_JWT_ENFORCE``
    is not ``"1"``).  Raises ``PermissionError`` with a descriptive message
    when enforcement is on but the token is absent, expired, or revoked.
    """
    if not _JWT_ENFORCE:
        return None

    token = params.get("run_jwt") or config.mcp_run_jwt
    if not token:
        raise PermissionError("run_jwt: no token provided and MCP_RUN_JWT is unset")

    # Import lazily — keeps the module importable even when the service layer
    # is not on PYTHONPATH (e.g. unit tests that mock validate_unbound_run_jwt).
    from services.run_jwt import validate_unbound_run_jwt

    try:
        return await validate_unbound_run_jwt(token)
    except JWTExpiredError as exc:
        raise PermissionError(f"run_jwt: token expired — {exc}") from exc
    except JWTDecodeError as exc:
        raise PermissionError(f"run_jwt: invalid token — {exc}") from exc
    except RuntimeError as exc:
        # #13265: _secret() raises RuntimeError when no signing secret resolves.
        # _handle_request only catches PermissionError, so letting this escape
        # kills the serve loop and the parent restarts the worker until the
        # restart budget is exhausted. Fail closed on the request instead, with
        # the reason preserved in the response and the log.
        raise PermissionError(f"run_jwt: cannot verify token — {exc}") from exc


async def _handle_request(bridge: Any, req: Dict[str, Any]) -> Dict[str, Any]:
    """Process a single JSON-RPC request object."""
    req_id = req.get("id")
    method = req.get("method")
    params = req.get("params") or {}

    if method == "ping":
        return {"jsonrpc": _JSONRPC, "id": req_id, "result": {"pong": True}}
    if method == "shutdown":
        return {"jsonrpc": _JSONRPC, "id": req_id, "result": {"shutdown": True}}
    if method != "call":
        return {
            "jsonrpc": _JSONRPC,
            "id": req_id,
            "error": {"code": -32601, "message": f"unknown method {method}"},
        }

    try:
        claims = await _validate_run_jwt_param(params)
        if claims is not None and claims.get("task_id") != run_task_id(str(params.get("tool"))):
            raise PermissionError("run_jwt: the token is for another tool")
    except PermissionError as exc:
        logger.warning("worker: JWT auth rejected: %s", safe_log_text(exc))
        return _error(req_id, -32001, "run_jwt: the call's token was not accepted")

    # #22474: what the main process verified in this call's token; rebound every call, so none outlives its own
    bind_workspace_claim(params.get("workspace_claim"))
    tool = params.get("tool")
    args = params.get("arguments") or {}
    try:
        with sent_call_context(params.get("call_context")):  # #24191: what the backend read; no Redis here
            result = await _invoke_tool(bridge, tool, args, params.get("caller"))
        return {"jsonrpc": _JSONRPC, "id": req_id, "result": result}
    except ToolArgumentsError as exc:
        return _error(req_id, -32602, str(exc))
    except CallerRefusedError as exc:
        logger.warning("worker: tool %s refused: %s", tool, type(exc).__name__)
        return _error(req_id, -32000, str(exc))
    except HTTPException as exc:  # the handler's own refusal: neither the caller nor the log gets its detail
        logger.info("worker: tool %s refused with %s: %s", tool, exc.status_code, describe_failure(exc))
        fixed = exc.detail == WRITE_REFUSAL  # a fixed public text, the only detail that is passed on
        return _error(req_id, -32000, WRITE_REFUSAL if fixed else f"{tool}: refused with status {exc.status_code}")
    except Exception as exc:
        logger.error("worker: tool %s raised %s", tool, describe_failure(exc))
        return _error(req_id, -32000, f"{tool}: the tool failed")


def _error(req_id: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": _JSONRPC, "id": req_id, "error": {"code": code, "message": message}}


def _encode(response: Dict[str, Any]) -> bytes:
    """*response* as one protocol line, or an error under the same id when it is over the line limit."""
    line = (json.dumps(response) + "\n").encode("utf-8")
    if len(line) <= RPC_LINE_LIMIT_BYTES:
        return line
    too_large = "the result is too large to return; the call may have run"
    return (json.dumps(_error(response.get("id"), RESULT_TOO_LARGE_CODE, too_large)) + "\n").encode("utf-8")


async def _serve(bridge_module: str) -> None:
    """Stdio serve loop: read one JSON line, dispatch, write one JSON line."""
    bridge = _load_bridge(bridge_module)
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=RPC_LINE_LIMIT_BYTES)
    protocol = asyncio.StreamReaderProtocol(reader)
    try:
        await loop.connect_read_pipe(lambda: protocol, sys.stdin)
    except Exception as exc:
        logger.error("worker: failed to connect stdin: %s", exc)
        raise

    try:
        protocol_out = os.fdopen(_PROTOCOL_FD, "wb", buffering=0)
        writer_transport, writer_protocol = await loop.connect_write_pipe(
            asyncio.streams.FlowControlMixin, protocol_out
        )
    except Exception as exc:
        logger.error("worker: failed to connect stdout: %s", exc)
        raise
    writer = asyncio.StreamWriter(writer_transport, writer_protocol, None, loop)

    while True:
        line = await reader.readline()
        if not line:
            logger.info("worker: stdin closed, exiting")
            return
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            logger.warning("worker: unreadable request: %s", exc)
            writer.write(_encode(_error(None, -32700, "parse error")))
            await writer.drain()
            continue

        renew_cpu_allowance(int(config.mcp_worker_cpu_seconds or 0))
        resp = await _handle_request(bridge, req)
        writer.write(_encode(resp))
        await writer.drain()

        if req.get("method") == "shutdown":
            logger.info("worker: shutdown requested")
            return


def main() -> None:
    """CLI entrypoint: worker_entrypoint.py <bridge_module>."""
    logging.basicConfig(
        level=config.mcp_worker_log_level,
        format="%(asctime)s mcp_worker[%(process)d] %(levelname)s %(message)s",
        stream=sys.stderr,
    )
    setup_logging()  # service startup: file logging on (#20894)
    if len(sys.argv) != 2:
        logger.error("usage: worker_entrypoint.py <bridge_module>")
        sys.exit(2)
    _apply_rlimits()
    run_or_schedule(_serve(sys.argv[1]))


if __name__ == "__main__":
    main()
