# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every exception handler the app factory registers keeps one contract (#20946).

* the answer is a 4xx or 5xx JSON body under ``detail``; a client that left gets an empty 499;
* a 4xx never says "Internal server error" and is never logged as unhandled;
* a 5xx leaves a record at WARNING or above, and a client that left leaves nothing above DEBUG.

The handlers are read from the app, so one registered later is judged without a change here.
"""

import inspect
import json
import logging
from enum import Enum
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

#: Keys a canonical error body may carry; the two beside ``detail`` are the upload rejection's stable code.
_BODY_KEYS = {"detail", "detail_code", "detail_params"}
_CLIENT_LEFT = 499


def _argument(parameter: inspect.Parameter):
    annotation = parameter.annotation
    if isinstance(annotation, type) and issubclass(annotation, Enum):
        return next(iter(annotation))
    if annotation is Path:
        return Path("probe")
    return [] if "Sequence" in str(annotation) else "probe"


def _instance(exc_class: type) -> BaseException:
    """An instance built from the required arguments the class declares."""
    try:
        parameters = inspect.signature(exc_class, eval_str=True).parameters.values()
    except ValueError:  # a C-level constructor declares nothing
        return exc_class("probe")
    required = (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    return exc_class(*[_argument(p) for p in parameters if p.kind in required and p.default is p.empty])


def _registered_handlers() -> dict:
    """What ``_register_exception_handlers`` adds to a bare app (the framework's own defaults left out)."""
    from app_factory import _register_exception_handlers

    app = FastAPI()
    defaults = list(app.exception_handlers.values())
    _register_exception_handlers(app)
    return {key: handler for key, handler in app.exception_handlers.items() if handler not in defaults}


def _violations(status: int, body: bytes, records: list) -> list:
    """Which parts of the contract one answer breaks."""
    levels = [record.levelno for record in records]
    if status == _CLIENT_LEFT:
        broken = [("an answer body for a client that left", bool(body)), ("logged", max(levels, default=0) > 10)]
        return [reason for reason, failed in broken if failed]
    if status < 400:
        return [f"status {status} is not an error"]
    payload = json.loads(body)
    found = []
    if "detail" not in payload or set(payload) - _BODY_KEYS:
        found.append(f"body keys {sorted(payload)}")
    if status < 500 and payload.get("detail") == "Internal server error":
        found.append("a 4xx that says Internal server error")
    if status < 500 and any(record.getMessage().startswith("Unhandled") for record in records):
        found.append("a 4xx logged as unhandled")
    if status >= 500 and max(levels, default=0) < logging.WARNING:
        found.append("a 5xx nothing logs")
    return found


async def _judge(handler, exc: BaseException, caplog) -> list:
    request = Request({"type": "http", "method": "POST", "path": "/probe", "headers": [], "query_string": b""})
    caplog.clear()
    response = await handler(request, exc)
    return _violations(response.status_code, response.body, list(caplog.records))


def test_the_factory_registers_handlers_to_judge():
    names = {getattr(key, "__name__", key) for key in _registered_handlers()}

    assert {"Exception", "IntegrityError", "RequestValidationError", "ClientDisconnect"} <= names


@pytest.mark.asyncio
async def test_every_registered_handler_keeps_the_contract(caplog):
    caplog.set_level(logging.DEBUG)
    broken = {}
    for exc_class, handler in _registered_handlers().items():
        found = await _judge(handler, _instance(exc_class), caplog)
        if found:
            broken[f"{exc_class.__module__}.{exc_class.__name__}"] = found

    assert broken == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "content", "reason"),
    [
        (200, {"detail": "fine"}, "status 200 is not an error"),
        (409, {"error": "taken"}, "body keys ['error']"),
        (422, {"detail": "Internal server error"}, "a 4xx that says Internal server error"),
        (503, {"detail": "down"}, "a 5xx nothing logs"),
    ],
)
async def test_a_handler_outside_the_contract_is_named(caplog, status, content, reason):
    async def _handler(request, exc):
        return JSONResponse(status_code=status, content=content)

    assert await _judge(_handler, ValueError("probe"), caplog) == [reason]
