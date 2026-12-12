# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The drift resolve's frontend rebuild publishes through the staged path (#15889).

``_build_npm_frontend_for_component`` ran ``npm run <script> --prefix <dir>`` with no outDir, which writes
vite's default ``dist/`` -- a directory nothing serves -- and exited 0. It now builds into ``dist-<id>/`` and
flips ``current`` (``publish_frontend_build``). Moved here from ``test_code_sync_deploy_bugs.py``, a
grandfathered file that may not grow, with the publish assertions it needed.
"""

from __future__ import annotations

import asyncio
import hashlib
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _code_sync_import import import_code_sync  # noqa: E402

# Standalone runs: install the real schema stand-ins before api.code_sync registers its routes.
import_code_sync()

from api.code_sync import _NPM_LOCK_HASH_MARKER, _build_npm_frontend_for_component  # noqa: E402


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _skip_install_tree(tmp_path: Path) -> None:
    """A frontend whose lockfile is unchanged, so npm ci is skipped and only the build runs."""
    content = b'{"lockfileVersion":3}'
    (tmp_path / "package-lock.json").write_bytes(content)
    (tmp_path / "node_modules").mkdir()
    marker = tmp_path / "node_modules" / _NPM_LOCK_HASH_MARKER
    marker.write_text(hashlib.sha256(content).hexdigest(), encoding="utf-8")


def _exec_writing(tmp_path: Path, build_rc: int, seen: list):
    async def _fake_exec(*cmd, **kw):
        if "run" in cmd:
            seen.append(cmd)
            out_dir = tmp_path / cmd[cmd.index("--outDir") + 1]
            out_dir.mkdir()
            (out_dir / "index.html").write_text("BUILT", encoding="utf-8")  # noqa: async_blocking_io
        proc = MagicMock()
        proc.returncode = build_rc if "run" in cmd else 0
        proc.communicate = AsyncMock(return_value=(b"", b""))
        return proc

    return _fake_exec


def test_build_skips_install_and_publishes_the_build(tmp_path) -> None:
    """Lockfile unchanged: npm ci is skipped, the build still runs into its own directory and is published."""
    _skip_install_tree(tmp_path)
    steps: list[str] = []
    seen: list = []

    with (
        patch("api.code_sync._COMPONENT_FRONTEND_DIRS", {"autobot-slm-frontend": str(tmp_path)}),
        patch("asyncio.create_subprocess_exec", side_effect=_exec_writing(tmp_path, 0, seen)),
    ):
        result = _run(_build_npm_frontend_for_component("autobot-slm-frontend", steps))

    assert result is True
    assert seen and seen[0][:4] == ("npm", "run", "build:slm", "--"), "the SLM frontend builds with build:slm"
    assert "--prefix" not in seen[0], "the build runs in the frontend directory, into its own outDir"
    assert (tmp_path / "current" / "index.html").read_text(encoding="utf-8") == "BUILT", "the build must be published"
    assert not (tmp_path / "dist").exists(), "nothing may write the unserved default dist/"
    assert any("skipped" in s for s in steps) and any("succeeded" in s for s in steps)


def test_a_failed_build_is_reported_and_publishes_nothing(tmp_path) -> None:
    _skip_install_tree(tmp_path)
    steps: list[str] = []

    with (
        patch("api.code_sync._COMPONENT_FRONTEND_DIRS", {"autobot-frontend": str(tmp_path)}),
        patch("asyncio.create_subprocess_exec", side_effect=_exec_writing(tmp_path, 1, [])),
    ):
        result = _run(_build_npm_frontend_for_component("autobot-frontend", steps))

    assert result is False
    assert not (tmp_path / "current").exists(), "a failed build must not be published"
    assert any("failed" in s for s in steps)
