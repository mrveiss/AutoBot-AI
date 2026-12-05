# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#22744 -- the self-sync delivers the SLM locale generator's inputs, read from the one declaration file.

The generator's inputs live outside ``_SLM_COMPONENTS``, so ``services/slm_locale_inputs.py`` copies them with its
own rsync. These tests pin that argv (each source anchored with ``/./``, ``--relative``/``--mkpath``/``--delete``,
the install root as destination, no ssh for a local source) and that every failure path returns False.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import services.slm_locale_inputs as slm_locale_inputs  # noqa: E402
from autobot_shared.fleet_constants import FLEET_INSTALL_ROOT  # noqa: E402
from services.slm_locale_inputs import (  # noqa: E402
    _rsync_inputs_cmd,
    read_slm_locale_inputs,
    sync_slm_locale_inputs,
)

_INPUTS = ("scripts/gen.py", "autobot-frontend/src/i18n/locales/")
_REPO = "/src/repo"
_DECLARATION = Path(__file__).resolve().parents[3] / "autobot-slm-frontend" / "scripts" / "locale-inputs.txt"


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _proc(returncode: int = 0, output: bytes = b"") -> MagicMock:
    proc = MagicMock()
    proc.returncode = returncode
    proc.communicate = AsyncMock(return_value=(output, b""))
    return proc


def test_every_source_is_anchored_with_dot_slash_and_flags_are_pinned() -> None:
    cmd = _rsync_inputs_cmd(_REPO, "u", "10.0.0.1", "/k/key", _INPUTS)

    assert cmd[0] == "rsync"
    assert {"--relative", "--mkpath", "--delete"} <= set(cmd)
    sources = cmd[cmd.index("--") + 1 : -1]
    assert len(sources) == len(_INPUTS)
    assert all(f"{_REPO}/./{rel}" in src for src, rel in zip(sources, _INPUTS))


def test_destination_is_the_install_root() -> None:
    cmd = _rsync_inputs_cmd(_REPO, "u", "h", None, _INPUTS)

    assert cmd[-1] == f"{FLEET_INSTALL_ROOT}/"


def test_remote_variant_runs_over_ssh_with_sudo_rsync() -> None:
    cmd = _rsync_inputs_cmd(_REPO, "u", "h", "/k/key", _INPUTS)

    assert cmd[cmd.index("-e") + 1].startswith("ssh -i /k/key")
    assert "--rsync-path=sudo rsync" in cmd


def test_local_variant_has_no_ssh_and_plain_sources() -> None:
    cmd = _rsync_inputs_cmd(_REPO, "u", "h", None, _INPUTS)

    assert "-e" not in cmd and "--rsync-path=sudo rsync" not in cmd
    assert cmd[cmd.index("--") + 1 : -1] == [f"{_REPO}/./{rel}" for rel in _INPUTS]


def test_inputs_are_read_from_the_declaration_file(tmp_path) -> None:
    target = tmp_path / "autobot-slm-frontend" / "scripts"
    target.mkdir(parents=True)
    (target / "locale-inputs.txt").write_text("# comment\n\na/b.py\nc/d/\n", encoding="utf-8")

    assert read_slm_locale_inputs(str(tmp_path)) == ("a/b.py", "c/d/")


def test_the_shipped_declaration_names_the_generator_and_the_translation_source() -> None:
    lines = [ln for ln in _DECLARATION.read_text(encoding="utf-8").splitlines() if ln and not ln.startswith("#")]

    assert lines == ["scripts/lift_locale_translations.py", "autobot-frontend/src/i18n/locales/"]


def _sync(proc_or_exc) -> bool:
    kwargs = {"side_effect": proc_or_exc} if isinstance(proc_or_exc, BaseException) else {"return_value": proc_or_exc}
    with patch.object(slm_locale_inputs, "read_slm_locale_inputs", return_value=_INPUTS):
        with patch("asyncio.create_subprocess_exec", AsyncMock(**kwargs)):
            return _run(sync_slm_locale_inputs(_REPO, "u", "h", None))


def test_sync_succeeds_when_rsync_exits_zero() -> None:
    assert _sync(_proc(0)) is True


def test_sync_fails_on_nonzero_exit() -> None:
    assert _sync(_proc(23, b"rsync: failed")) is False


def test_sync_fails_when_rsync_cannot_start() -> None:
    assert _sync(OSError("no rsync")) is False


def test_sync_fails_on_timeout() -> None:
    with patch.object(slm_locale_inputs, "read_slm_locale_inputs", return_value=_INPUTS):
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=_proc(0))):
            with patch("asyncio.wait_for", AsyncMock(side_effect=asyncio.TimeoutError)):
                assert _run(sync_slm_locale_inputs(_REPO, "u", "h", None)) is False


def test_sync_fails_when_the_declaration_is_unreadable() -> None:
    with patch.object(slm_locale_inputs, "read_slm_locale_inputs", side_effect=FileNotFoundError("gone")):
        assert _run(sync_slm_locale_inputs(_REPO, "u", "h", None)) is False
