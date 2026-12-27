# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No browser is launched or attached without the egress guard (#16562)."""

import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from autobot_shared.browser.egress_launch import (
    BROWSER_GUARD_ARGS,
    PROXY_BYPASS,
    guarded_launch_options,
    is_guarded_browser,
)
from autobot_shared.browser.egress_proxy import GUARD_HEADER

_ROOT = Path(__file__).resolve().parents[2]
#: Product trees. Developer debug scripts and test harnesses elsewhere open only our own UI.
_PRODUCT = ("autobot-backend", "autobot_shared", "autobot-browser-worker", "autobot-slm-backend", "autobot-npu-worker")
_SKIP = {"node_modules", "venv", ".venv", "tests", "testkit", "__pycache__", "dist"}
_LAUNCH = re.compile(r"\b(?:chromium|firefox|webkit)\s*\.\s*(?:launch\w*)\(")
_ATTACH = re.compile(r"\b(?:chromium|firefox|webkit)\s*\.\s*(?:connect\w*)\(")
#: Every file that starts or attaches a browser, with the call that guards each one.
_GUARDED = {
    "autobot-backend/agents/web_researcher.py": ("guarded_launch_options(", "is_guarded_browser("),
    "autobot-backend/research_browser_manager.py": ("guarded_launch_options(", "is_guarded_browser("),
    "autobot-browser-worker/playwright-server.js": ("egressGuard.launchOptions(", None),
}


def _is_product(path: Path) -> bool:
    name = path.name
    parts = set(path.relative_to(_ROOT).parts[:-1])
    return not (parts & _SKIP or name.startswith("test_") or name.endswith(("_test.py", ".test.js", "_e2e_test.py")))


def _browser_files() -> dict[str, str]:
    found = {}
    for tree in _PRODUCT:
        for pattern in ("*.py", "*.js"):
            for path in (_ROOT / tree).rglob(pattern):
                if not _is_product(path):
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
                if _LAUNCH.search(text) or _ATTACH.search(text):
                    found[path.relative_to(_ROOT).as_posix()] = text
    return found


def test_every_browser_launch_in_product_code_is_guarded():
    files = _browser_files()

    assert sorted(files) == sorted(_GUARDED), "a new browser launch must go through the egress guard and be listed here"
    for name, text in files.items():
        launch_guard, attach_guard = _GUARDED[name]
        assert text.count(launch_guard) == len(_LAUNCH.findall(text)), f"{name}: an unguarded launch"
        attaches = len(_ATTACH.findall(text))
        assert attaches == 0 or (attach_guard and text.count(attach_guard) == attaches), f"{name}: unguarded attach"


def test_the_worker_passes_the_same_flags_as_python():
    source = (_ROOT / "autobot-browser-worker" / "egress-guard.js").read_text(encoding="utf-8")
    block = source.split("const BROWSER_GUARD_ARGS = [", 1)[1].split("];", 1)[0]

    assert tuple(re.findall(r"'([^']*)'", block)) == BROWSER_GUARD_ARGS
    assert f"const PROXY_BYPASS = '{PROXY_BYPASS}';" in source
    assert f"const GUARD_HEADER = '{GUARD_HEADER}';" in source


@pytest.mark.asyncio
async def test_launch_options_keep_the_callers_flags_and_remove_the_loopback_bypass():
    options = await guarded_launch_options(["--no-sandbox"])

    assert options["args"] == ["--no-sandbox", *BROWSER_GUARD_ARGS]
    assert options["proxy"]["server"].startswith("http://127.0.0.1:")
    assert options["proxy"]["bypass"] == PROXY_BYPASS


def _attached_browser(response):
    page = MagicMock(goto=AsyncMock(**response))
    context = MagicMock(new_page=AsyncMock(return_value=page), close=AsyncMock())
    return MagicMock(new_context=AsyncMock(return_value=context))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "guarded"),
    [
        ({"return_value": MagicMock(headers={GUARD_HEADER: "refused"})}, True),
        ({"return_value": MagicMock(headers={})}, False),
        ({"side_effect": RuntimeError("net::ERR_NAME_NOT_RESOLVED")}, False),
    ],
)
async def test_an_attached_browser_is_used_only_if_it_answers_as_guarded(response, guarded):
    assert await is_guarded_browser(_attached_browser(response)) is guarded
