# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No MCP path hands on a server's text without a content firewall verdict (#23752).

Covers every module named ``*mcp*`` under ``services``, ``skills`` and ``skills/sync``, so a new one is read as it is added.
``repo_tests/_mcp_text_flow.py`` states what the detector follows and what it cannot see.
"""

from __future__ import annotations

import pytest
from repo_tests._mcp_text_flow import scan
from repo_tests._paths import repo_root

from autobot_shared.testfile_names import is_test_filename

_BACKEND = repo_root() / "autobot-backend"
#: 23 modules when this was written; far fewer means a folder moved and the guard reads next to nothing.
_MIN_MODULES = 15
#: Below the judgement by design, with the number of exits that may be: each hands the server's answer to a caller
#: that this guard reads. A further raw exit in one of them fails too.
_RAW_BY_DESIGN = {
    ("services/mcp_isolated_runtime.py", "IsolatedBridgeClient._drain_and_read"): 1,  # the worker's wire itself
    ("services/mcp_isolated_runtime.py", "IsolatedBridgeClient._raw_request"): 1,  # the same, parsed
    ("services/mcp_isolated_runtime.py", "IsolatedBridgeClient.call_tool"): 2,  # read by the dispatcher
    ("skills/mcp_process.py", "MCPProcessManager._recv"): 1,  # the skill's wire: read by every method there
    ("skills/sync/mcp_transport.py", "StdioTransport.receive"): 1,  # the server's wire: read by the client
    ("skills/sync/mcp_client.py", "MCPClient._reply"): 1,  # read by ``_call``
    ("skills/sync/mcp_client.py", "MCPClient._call"): 1,  # its result: read by every method that returns one
    ("skills/sync/mcp_transport.py", "MCPTransport.request"): 1,  # the wire itself
}


def _modules() -> list[str]:
    found = [f for folder in ("services", "skills", "skills/sync") for f in (_BACKEND / folder).glob("*mcp*.py")]
    return sorted(f.relative_to(_BACKEND).as_posix() for f in found if not is_test_filename(f.name))


def _read(module: str) -> str:
    return (_BACKEND / module).read_text(encoding="utf-8")


def test_no_mcp_path_hands_on_unjudged_server_text() -> None:
    modules = _modules()
    found = {(module, name): len(lines) for module in modules for name, lines in scan(_read(module)).items()}

    assert len(modules) >= _MIN_MODULES, f"read {len(modules)} modules, below the floor of {_MIN_MODULES}"
    assert found == _RAW_BY_DESIGN


def test_two_methods_of_one_name_are_each_reported() -> None:
    method = "    async def receive(self):\n        return await self.reader.readline()\n"

    assert set(scan(f"class A:\n{method}\nclass B:\n{method}")) == {"A.receive", "B.receive"}


@pytest.mark.parametrize(
    ("module", "screen"),
    [
        ("services/mcp_dispatch.py", "screened_outcome"),
        ("services/realtime_mcp_bridge.py", "screened_value"),
        ("skills/sync/mcp_client.py", "screened_value"),
        ("skills/sync/mcp_client.py", "_screened"),
        ("skills/sync/mcp_client.py", "_passing_entries"),
        ("skills/mcp_process.py", "_checked_answer"),
    ],
)
def test_each_path_fails_the_guard_without_its_check(module: str, screen: str) -> None:
    """The same source with one check replaced by a call that judges nothing."""
    source = _read(module)

    assert f"await {screen}(" in source
    assert set(scan(source.replace(f"await {screen}(", "await handed_on("))) - set(scan(source))


@pytest.mark.parametrize(
    "body",
    [
        "    return await isolated.call_tool(name, arguments)",
        "    result = await response.json()\n    return {'result': result}",
        "    result = await response.json()\n    await screened_value(result)\n    return result",
        "    result = await self._call('x')\n    if result:\n        return result\n    return await _screened(result)",
        "    text = await response.text()\n    logger.error('%s', text)\n    return await screened_value(text)",
        "    raw = await self._call_inprocess(name)\n    raise RuntimeError(raw)",
        "    msg = await transport.receive()\n    yield msg",
        "    text = await response.text()\n    text += ' done'\n    return text",
        "    for item in await response.json():\n        yield item",
        "    line = await proc.stdout.readline()\n    return line",
        "    try:\n        await response.json()\n    except ValueError as exc:\n        return str(exc)",
    ],
    ids=[
        "returned",
        "wrapped",
        "checked-and-dropped",
        "one-branch",
        "logged",
        "raised",
        "yielded",
        "added-to",
        "looped-over",
        "a-line",
        "exception-text",
    ],
)
def test_the_detector_flags_what_is_not_judged(body: str) -> None:
    """Each imports the check, which clears nothing on its own."""
    source = f"from skills.sync.mcp_client import screened_value\n\nasync def f(self, name):\n{body}\n"

    assert set(scan(source)) == {"f"}


@pytest.mark.parametrize(
    "body",
    [
        "    return await screened_value(await isolated.call_tool(name))",
        "    result = await self._call('x')\n    if result is not None:\n        result = await _screened(result)"
        "\n    return result",
        "    async with MCPClient(name) as client:\n        return await client.call_tool(name)",
        "    return await get_mcp_external_bridge().call_tool(name)",
    ],
    ids=["judged", "judged-then-returned", "the-client", "the-external-bridge"],
)
def test_the_detector_passes_what_is_judged(body: str) -> None:
    assert scan(f"async def f(self, name):\n{body}\n") == {}
