# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for LLC adapter protocol, LLCProcessAdapter, HttpAdapter, and registry (GH#8226)."""

import signal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from llc.adapters import AdapterRunStatus, get_adapter, register_adapter
from llc.adapters.base import LLCAdapter, _registry
from llc.adapters.http_adapter import HttpAdapter
from llc.adapters.process_adapter import LLCProcessAdapter
from llc.models.enums import LLCRunStatus

from .conftest import scoped_os_kill

_PSUTIL_PROCESS = "llc.adapters.subprocess_support.psutil.Process"

# ---------------------------------------------------------------------------
# Base / protocol
# ---------------------------------------------------------------------------


class TestLLCAdapterProtocol:
    def test_process_adapter_satisfies_protocol(self) -> None:
        assert isinstance(LLCProcessAdapter(), LLCAdapter)

    def test_http_adapter_satisfies_protocol(self) -> None:
        assert isinstance(HttpAdapter(), LLCAdapter)


# ---------------------------------------------------------------------------
# AdapterRunStatus
# ---------------------------------------------------------------------------


class TestAdapterRunStatus:
    def test_defaults(self) -> None:
        s = AdapterRunStatus(status=LLCRunStatus.RUNNING)
        assert s.exit_code is None
        assert s.error is None

    def test_with_exit_code(self) -> None:
        s = AdapterRunStatus(status=LLCRunStatus.COMPLETED, exit_code=0)
        assert s.exit_code == 0

    def test_with_error(self) -> None:
        s = AdapterRunStatus(status=LLCRunStatus.FAILED, error="OOM")
        assert s.error == "OOM"

    def test_all_status_values(self) -> None:
        for val in ("running", "completed", "failed", "timeout", "cancelled"):
            assert LLCRunStatus(val) is not None


# ---------------------------------------------------------------------------
# LLCProcessAdapter
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestProcessAdapter:
    async def test_invoke_disabled_by_default_raises(self) -> None:
        """GH#11059: LLCProcessAdapter is fail-closed — invoke raises unless an operator enables it."""
        adapter = LLCProcessAdapter()
        with patch("asyncio.create_subprocess_exec", new_callable=AsyncMock) as spawn:
            with pytest.raises(PermissionError):
                await adapter.invoke({"command": "echo hello"}, {})
        spawn.assert_not_called()

    async def test_invoke_returns_encoded_run_id(self) -> None:
        """PR#16284 review: run_id packs pid + psutil create_time for later
        PID-reuse-safe identity verification."""
        adapter = LLCProcessAdapter()
        fake_proc = MagicMock()
        fake_proc.pid = 12345

        with (
            patch("llc.adapters.process_adapter._process_adapter_enabled", return_value=True),
            patch("asyncio.create_subprocess_exec", new_callable=AsyncMock, return_value=fake_proc),
            patch(_PSUTIL_PROCESS) as mock_psutil,
        ):
            mock_psutil.return_value._ident = (0, 100.0)
            run_id = await adapter.invoke({"command": "echo hello"}, {"key": "value"})

        assert run_id == "12345:100.0"

    async def test_invoke_uses_exec_with_split_argv_not_shell(self) -> None:
        """GH#11059: command runs via exec on shlex-split argv — no shell metacharacter RCE."""
        adapter = LLCProcessAdapter()
        fake_proc = MagicMock()
        fake_proc.pid = 7

        captured_argv: list = []
        captured_kwargs: dict = {}

        async def mock_exec(*argv, **kwargs):
            captured_argv.extend(argv)
            captured_kwargs.update(kwargs)
            return fake_proc

        with (
            patch("llc.adapters.process_adapter._process_adapter_enabled", return_value=True),
            patch("asyncio.create_subprocess_shell") as shell,
            patch("asyncio.create_subprocess_exec", side_effect=mock_exec),
        ):
            await adapter.invoke({"command": "python run_agent.py --flag"}, {})

        assert captured_argv == ["python", "run_agent.py", "--flag"]
        shell.assert_not_called()
        # GH#13097: the spawn goes through spawn_detached, its own session/group.
        assert captured_kwargs["start_new_session"] is True

    async def test_invoke_passes_context_as_env(self) -> None:
        adapter = LLCProcessAdapter()
        fake_proc = MagicMock()
        fake_proc.pid = 99

        captured_env: dict = {}

        async def mock_exec(*argv, **kwargs):
            captured_env.update(kwargs["env"])
            return fake_proc

        with (
            patch("llc.adapters.process_adapter._process_adapter_enabled", return_value=True),
            patch("asyncio.create_subprocess_exec", side_effect=mock_exec),
        ):
            await adapter.invoke({"command": "x"}, {"task_id": "t1"})

        import json

        ctx = json.loads(captured_env["LLC_INVOKE_CONTEXT"])
        assert ctx["task_id"] == "t1"

    async def test_invoke_minimal_env_excludes_backend_secrets(self, monkeypatch) -> None:
        """GH#11059: the subprocess must NOT inherit backend secrets from os.environ."""
        monkeypatch.setenv("DATABASE_URL", "postgres://secret")
        monkeypatch.setenv("PATH", "/usr/bin")
        adapter = LLCProcessAdapter()
        fake_proc = MagicMock()
        fake_proc.pid = 1

        captured_env: dict = {}

        async def mock_exec(*argv, **kwargs):
            captured_env.update(kwargs["env"])
            return fake_proc

        with (
            patch("llc.adapters.process_adapter._process_adapter_enabled", return_value=True),
            patch("asyncio.create_subprocess_exec", side_effect=mock_exec),
        ):
            await adapter.invoke({"command": "x"}, {})

        assert "DATABASE_URL" not in captured_env  # backend secret NOT leaked
        assert captured_env.get("PATH") == "/usr/bin"  # safe var passes through

    async def test_status_running_when_pid_alive(self) -> None:
        adapter = LLCProcessAdapter()
        with scoped_os_kill(12345):  # signal 0 succeeds → process alive
            result = await adapter.status({}, "12345")
        assert result.status is LLCRunStatus.RUNNING

    async def test_status_completed_when_pid_gone(self) -> None:
        adapter = LLCProcessAdapter()

        def _raise(*_):
            raise ProcessLookupError

        with scoped_os_kill(99999, side_effect=_raise):
            result = await adapter.status({}, "99999")
        assert result.status is LLCRunStatus.COMPLETED

    async def test_status_failed_on_oserror(self) -> None:
        adapter = LLCProcessAdapter()
        with scoped_os_kill(12345, side_effect=OSError("bad")):
            result = await adapter.status({}, "12345")
        assert result.status is LLCRunStatus.FAILED
        assert "bad" in (result.error or "")

    async def test_status_failed_on_invalid_pid(self) -> None:
        adapter = LLCProcessAdapter()
        result = await adapter.status({}, "abc")
        assert result.status is LLCRunStatus.FAILED
        assert result.error is not None

    async def test_cancel_sends_sigterm(self) -> None:
        adapter = LLCProcessAdapter()
        killed = []

        sent_sigterm = [False]

        def smart_kill(pid, sig):
            killed.append((pid, sig))
            if sig == signal.SIGTERM:
                sent_sigterm[0] = True
            elif sig == 0:
                if sent_sigterm[0]:
                    raise ProcessLookupError  # process gone after SIGTERM

        # GH#13097: force the single-PID fallback so this test stays about the
        # SIGTERM/SIGKILL sequence, not process-group resolution (covered separately).
        # PR#16284 review: cancel() only signals a pid whose recorded
        # create_time (packed into run_id) still matches.
        with (
            patch("os.getpgid", side_effect=ProcessLookupError),
            scoped_os_kill(12345, side_effect=smart_kill),
            patch("asyncio.sleep", new_callable=AsyncMock),
            patch(_PSUTIL_PROCESS) as mock_psutil,
        ):
            mock_psutil.return_value._ident = (0, 100.0)
            await adapter.cancel({}, "12345:100.0")

        assert any(s == signal.SIGTERM for _, s in killed)

    async def test_cancel_without_recorded_identity_never_signals(self) -> None:
        """PR#16284 review: a bare-pid run_id (no create_time) means cancel()
        can only probe -- it never signals, and never raises."""
        adapter = LLCProcessAdapter()
        with scoped_os_kill(99999) as mock_kill:
            await adapter.cancel({}, "99999")
        mock_kill.assert_not_called()


# ---------------------------------------------------------------------------
# HttpAdapter
# ---------------------------------------------------------------------------


def _mock_response(status_code: int, json_data: dict) -> MagicMock:
    """Build a mock ``ClientResponse`` usable directly as its own async CM.

    ``HTTPClientManager.tracked_request()`` yields the response under its own
    ``async with``, so the mock returned by a patched ``tracked_request()``
    call must itself support ``__aenter__``/``__aexit__`` (#12979: HttpAdapter
    no longer constructs a raw session, so it routes through the shared
    pool's ``tracked_request()`` instead of ``aiohttp.ClientSession()``).
    """
    resp = MagicMock()
    resp.status = status_code
    resp.raise_for_status = MagicMock()
    resp.json = AsyncMock(return_value=json_data)
    resp.__aenter__ = AsyncMock(return_value=resp)
    resp.__aexit__ = AsyncMock(return_value=False)
    return resp


def _mock_http_client(responses: list) -> MagicMock:
    """Build a mock ``HTTPClientManager`` whose ``tracked_request()`` returns
    each response in sequence (#12979)."""
    client = MagicMock()
    client.tracked_request = MagicMock(side_effect=responses)
    return client


@pytest.mark.asyncio
class TestHttpAdapter:
    async def test_invoke_returns_run_id(self) -> None:
        adapter = HttpAdapter()
        resp = _mock_response(200, {"run_id": "abc-123"})

        with patch("llc.adapters.http_adapter.get_http_client", return_value=_mock_http_client([resp])):
            run_id = await adapter.invoke({"url": "http://agent.local"}, {"task": "t1"})

        assert run_id == "abc-123"

    async def test_invoke_with_payload_template(self) -> None:
        adapter = HttpAdapter()
        resp = _mock_response(200, {"run_id": "x"})

        with patch("llc.adapters.http_adapter.get_http_client", return_value=_mock_http_client([resp])):
            run_id = await adapter.invoke(
                {
                    "url": "http://agent.local",
                    "payload_template": '{{"task_id": "{task_id}"}}',
                },
                {"task_id": "t42"},
            )

        assert run_id == "x"

    async def test_status_maps_running(self) -> None:
        adapter = HttpAdapter()
        resp = _mock_response(200, {"status": "running"})

        with patch("llc.adapters.http_adapter.get_http_client", return_value=_mock_http_client([resp])):
            result = await adapter.status({"url": "http://agent.local"}, "r1")

        assert result.status is LLCRunStatus.RUNNING

    async def test_status_maps_completed(self) -> None:
        adapter = HttpAdapter()
        resp = _mock_response(200, {"status": "completed", "exit_code": 0})

        with patch("llc.adapters.http_adapter.get_http_client", return_value=_mock_http_client([resp])):
            result = await adapter.status({"url": "http://agent.local"}, "r1")

        assert result.status is LLCRunStatus.COMPLETED
        assert result.exit_code == 0

    async def test_status_maps_remote_succeeded_to_completed(self) -> None:
        # Remote may return "succeeded" (old vocab) — maps to COMPLETED.
        adapter = HttpAdapter()
        resp = _mock_response(200, {"status": "succeeded", "exit_code": 0})

        with patch("llc.adapters.http_adapter.get_http_client", return_value=_mock_http_client([resp])):
            result = await adapter.status({"url": "http://agent.local"}, "r1")

        assert result.status is LLCRunStatus.COMPLETED

    async def test_status_404_returns_failed(self) -> None:
        adapter = HttpAdapter()
        resp = _mock_response(404, {})
        resp.raise_for_status = MagicMock()

        with patch("llc.adapters.http_adapter.get_http_client", return_value=_mock_http_client([resp])):
            result = await adapter.status({"url": "http://agent.local"}, "gone")

        assert result.status is LLCRunStatus.FAILED
        assert "not found" in (result.error or "")

    async def test_status_unknown_value_maps_to_failed(self) -> None:
        adapter = HttpAdapter()
        resp = _mock_response(200, {"status": "weird_value"})

        with patch("llc.adapters.http_adapter.get_http_client", return_value=_mock_http_client([resp])):
            result = await adapter.status({"url": "http://agent.local"}, "r2")

        assert result.status is LLCRunStatus.FAILED

    async def test_cancel_posts_to_cancel_endpoint(self) -> None:
        adapter = HttpAdapter()
        resp = _mock_response(200, {})
        client = _mock_http_client([resp])

        with patch("llc.adapters.http_adapter.get_http_client", return_value=client):
            await adapter.cancel({"url": "http://agent.local"}, "r3")

        client.tracked_request.assert_called_once()
        call_args = client.tracked_request.call_args
        assert call_args[0][0] == "POST"
        assert call_args[0][1].endswith("/cancel/r3")


# ---------------------------------------------------------------------------
# Registry (register_adapter / get_adapter)
# ---------------------------------------------------------------------------


class TestAdapterRegistry:
    def test_unknown_type_raises_key_error(self) -> None:
        with pytest.raises(KeyError, match="no_such_adapter"):
            get_adapter("no_such_adapter")

    def test_register_and_retrieve_custom_adapter(self) -> None:
        class FakeAdapter:
            async def invoke(self, agent_config: dict, context: dict) -> str:
                return "fake-run"

            async def status(self, agent_config: dict, run_id: str) -> AdapterRunStatus:
                return AdapterRunStatus(status=LLCRunStatus.COMPLETED)

            async def cancel(self, agent_config: dict, run_id: str) -> None:
                pass

        # patch.dict restores the registry so "fake_test" cannot leak into
        # tests that enumerate registered adapters.
        with patch.dict(_registry):
            register_adapter("fake_test", FakeAdapter())
            retrieved = get_adapter("fake_test")
            assert isinstance(retrieved, FakeAdapter)
