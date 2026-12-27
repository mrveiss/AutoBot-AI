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
import sys
from typing import Any, Callable, Dict

from fastapi.encoders import jsonable_encoder
from fastapi.params import Depends
from pydantic import BaseModel, ValidationError

from autobot_shared.async_compat import run_or_schedule
from autobot_shared.auth.jwt_core import JWTDecodeError, JWTExpiredError
from autobot_shared.logging_manager import get_logger, setup_logging
from autobot_shared.ssot_config import config
from services.mcp_tool_routes import GET_TOOLS, TOOL_ROUTE_NAMES

logger = get_logger("mcp_worker")

# Run-scoped JWT is enforced on every ``call`` request when MCP_RUN_JWT_ENFORCE
# is "1" (#6473). It shipped defaulting ON; the #7437 config migration dropped
# the default to "" and silently turned it OFF (#13263).
# #13265 removed the blocker: services/mcp_dispatch.py now mints and forwards a
# run JWT on every isolated call, and the parent provisions RUN_JWT_SECRET into
# this scrubbed child's environment so the token can actually be verified.
# Flipping the default back to "1" belongs to #13263.
_JWT_ENFORCE = config.mcp_run_jwt_enforce == "1"

_JSONRPC = "2.0"


class ToolArgumentsError(Exception):
    """The arguments do not fit the tool's body model; the message names fields only."""


def _apply_rlimits() -> None:
    """Apply RLIMIT_CPU, RLIMIT_AS, RLIMIT_NOFILE from env (#3229)."""
    from services.mcp_isolation_config import apply_rlimits

    apply_rlimits(
        cpu_seconds=int(config.mcp_worker_cpu_seconds or 0),
        memory_mb=int(config.mcp_worker_mem_mb or 0),
        nofile=int(config.mcp_worker_nofile or 0),
    )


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
    """*arguments* as the handler declares its body: validated into a model, else unchanged."""
    if not (isinstance(annotation, type) and issubclass(annotation, BaseModel)):
        return arguments
    try:
        return annotation.model_validate(arguments)
    except ValidationError as exc:
        fields = sorted({".".join(str(part) for part in error["loc"]) or "body" for error in exc.errors()})
        raise ToolArgumentsError(f"invalid arguments for {tool_name}: {', '.join(fields)}") from None


def _endpoint_kwargs(bridge: Any, endpoint: Callable, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """The keyword arguments for *endpoint*, as FastAPI would build them from a JSON body.

    No route or router dependency runs here, so none of them checks this call. It is authorised before it
    reaches the worker: the dispatcher judges the role (for an admin-only bridge the turn's and the account's)
    and commits the ``admitted`` record, and when run tokens are enforced ``_validate_run_jwt_param`` has
    verified this request's token. An admin-gate parameter therefore gets None. Any other dependency supplies a
    value the handler needs and that does not exist here, so the call is refused.
    """
    admin_gate = getattr(bridge, "check_admin_permission", None)
    kwargs: Dict[str, Any] = {}
    for name, parameter in inspect.signature(endpoint, eval_str=True).parameters.items():
        if not isinstance(parameter.default, Depends):
            kwargs[name] = _body_argument(parameter.annotation, tool_name, arguments)
        elif admin_gate is not None and parameter.default.dependency is admin_gate:
            kwargs[name] = None
        else:
            raise RuntimeError(f"tool {tool_name} needs a request dependency a worker cannot supply")
    return kwargs


async def _invoke_tool(bridge: Any, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Dispatch *tool_name* on *bridge* module.

    Prefers a module-level ``mcp_call_tool(name, arguments)`` coroutine.
    Otherwise calls the handler of the tool's route (GET for the tools in ``GET_TOOLS``) with its arguments
    built by :func:`_endpoint_kwargs`.
    """
    if hasattr(bridge, "mcp_call_tool"):
        return await bridge.mcp_call_tool(tool_name, arguments)

    endpoint = _tool_endpoint(bridge, tool_name)
    result = endpoint(**_endpoint_kwargs(bridge, endpoint, tool_name, arguments))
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
        await _validate_run_jwt_param(params)
    except PermissionError as exc:
        logger.warning("worker: JWT auth rejected: %s", exc)
        return {
            "jsonrpc": _JSONRPC,
            "id": req_id,
            "error": {"code": -32001, "message": str(exc)},
        }

    tool = params.get("tool")
    args = params.get("arguments") or {}
    try:
        result = await _invoke_tool(bridge, tool, args)
        return {"jsonrpc": _JSONRPC, "id": req_id, "result": result}
    except ToolArgumentsError as exc:
        return {"jsonrpc": _JSONRPC, "id": req_id, "error": {"code": -32602, "message": str(exc)}}
    except Exception as exc:  # surface to parent via RPC error
        logger.exception("worker: tool %s raised", tool)
        return {
            "jsonrpc": _JSONRPC,
            "id": req_id,
            "error": {"code": -32000, "message": str(exc)[:500]},
        }


async def _serve(bridge_module: str) -> None:
    """Stdio serve loop: read one JSON line, dispatch, write one JSON line."""
    bridge = _load_bridge(bridge_module)
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    protocol = asyncio.StreamReaderProtocol(reader)
    try:
        await loop.connect_read_pipe(lambda: protocol, sys.stdin)
    except Exception as exc:
        logger.error("worker: failed to connect stdin: %s", exc)
        raise

    try:
        writer_transport, writer_protocol = await loop.connect_write_pipe(asyncio.streams.FlowControlMixin, sys.stdout)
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
            err = {
                "jsonrpc": _JSONRPC,
                "id": None,
                "error": {"code": -32700, "message": f"parse error: {exc}"},
            }
            writer.write((json.dumps(err) + "\n").encode("utf-8"))
            await writer.drain()
            continue

        resp = await _handle_request(bridge, req)
        writer.write((json.dumps(resp) + "\n").encode("utf-8"))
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
