# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Unit tests for ExternalConnectorAdapter (Issue #8150).

Subprocess calls are mocked, except in the exit code tests (#24336): those run a small script that stands in for the
connector package.
"""

import asyncio
import json
import textwrap
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api import _connector_sync_result as sync_result_mod
from autobot_shared.eventually import eventually
from knowledge.connectors import external_adapter as adapter_mod
from knowledge.connectors.external_adapter import ExternalConnectorAdapter
from knowledge.connectors.models import ConnectorConfig, SyncResult
from knowledge.connectors.secret_values import known_value_mask


def _adapter_config(extra_config: dict | None = None) -> ConnectorConfig:
    base = {
        "entrypoint": "/opt/connectors/github/main.py",
        "source_config": {"token": "ghp_test"},
        "selected_streams": ["issues"],
        "field_map": {
            "issues": {
                "title": "title",
                "body": "body",
                "metadata": ["url", "created_at"],
            }
        },
    }
    if extra_config:
        base.update(extra_config)
    return ConnectorConfig(
        connector_id="ext-test-001",
        connector_type="external_adapter",
        name="Test External Adapter",
        config=base,
    )


def _make_process_mock(stdout_lines: list[str], stderr_lines: list[str] | None = None):
    """Build an AsyncMock that looks like asyncio.Process with streaming stdout."""
    proc = MagicMock()
    proc.wait = AsyncMock(return_value=0)
    proc.kill = MagicMock()

    async def _async_iter_stdout():
        for line in stdout_lines:
            yield (line + "\n").encode("utf-8")

    async def _async_iter_stderr():
        for line in stderr_lines or []:
            yield (line + "\n").encode("utf-8")

    stdout_mock = MagicMock()
    stdout_mock.__aiter__ = lambda self: _async_iter_stdout()
    stderr_mock = MagicMock()
    stderr_mock.__aiter__ = lambda self: _async_iter_stderr()

    proc.stdout = stdout_mock
    proc.stderr = stderr_mock
    return proc


@pytest.fixture
def adapter():
    return ExternalConnectorAdapter(_adapter_config())


# ------------------------------------------------------------------
# test_connection
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_connection_returns_true_on_succeeded(adapter):
    check_msg = json.dumps(
        {
            "type": "CONNECTION_STATUS",
            "connectionStatus": {"status": "SUCCEEDED"},
        }
    )
    proc = MagicMock()
    proc.returncode = 0
    proc.communicate = AsyncMock(
        return_value=(
            (check_msg + "\n").encode("utf-8"),
            b"",
        )
    )
    proc.kill = MagicMock()
    with patch("asyncio.create_subprocess_exec", return_value=proc):
        result = await adapter.test_connection()
    assert result is True


@pytest.mark.asyncio
async def test_connection_returns_false_on_failed(adapter):
    check_msg = json.dumps(
        {
            "type": "CONNECTION_STATUS",
            "connectionStatus": {"status": "FAILED", "message": "Invalid token"},
        }
    )
    proc = MagicMock()
    proc.returncode = 0
    proc.communicate = AsyncMock(
        return_value=(
            (check_msg + "\n").encode("utf-8"),
            b"",
        )
    )
    proc.kill = MagicMock()
    with patch("asyncio.create_subprocess_exec", return_value=proc):
        result = await adapter.test_connection()
    assert result is False


@pytest.mark.asyncio
async def test_connection_returns_false_on_exception(adapter):
    with patch("asyncio.create_subprocess_exec", side_effect=OSError("not found")):
        result = await adapter.test_connection()
    assert result is False


@pytest.mark.asyncio
async def test_connection_logs_stderr_as_warning(adapter):
    check_msg = json.dumps(
        {
            "type": "CONNECTION_STATUS",
            "connectionStatus": {"status": "SUCCEEDED"},
        }
    )
    proc = MagicMock()
    proc.returncode = 0
    proc.communicate = AsyncMock(
        return_value=(
            (check_msg + "\n").encode("utf-8"),
            b"warning: something\n",
        )
    )
    proc.kill = MagicMock()
    with patch("asyncio.create_subprocess_exec", return_value=proc):
        with patch.object(adapter.logger, "warning") as mock_warn:
            await adapter.test_connection()
    mock_warn.assert_called()


# ------------------------------------------------------------------
# sync -- RECORD messages
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sync_record_messages_ingested(adapter):
    record_msg = json.dumps(
        {
            "type": "RECORD",
            "stream": "issues",
            "record": {"data": {"title": "Bug report", "body": "Details here", "url": "https://example.com"}},
        }
    )
    proc = _make_process_mock([record_msg])
    with patch("asyncio.create_subprocess_exec", return_value=proc):
        with patch.object(adapter, "_ingest_content", new=AsyncMock()) as mock_ingest:
            with patch.object(adapter, "_load_state", new=AsyncMock(return_value=None)):
                result = await adapter.sync(incremental=False)
    assert result.added == 1
    assert not result.errors
    mock_ingest.assert_called_once()


@pytest.mark.asyncio
async def test_sync_state_messages_persisted(adapter):
    state_msg = json.dumps(
        {
            "type": "STATE",
            "state": {"data": {"cursor": "2026-01-01T00:00:00Z"}},
        }
    )
    proc = _make_process_mock([state_msg])
    with patch("asyncio.create_subprocess_exec", return_value=proc):
        with patch.object(adapter, "_save_state", new=AsyncMock()) as mock_save:
            with patch.object(adapter, "_load_state", new=AsyncMock(return_value=None)):
                result = await adapter.sync(incremental=False)
    mock_save.assert_called_once_with({"cursor": "2026-01-01T00:00:00Z"})


@pytest.mark.asyncio
async def test_the_cursor_does_not_pass_a_record_that_was_not_stored(adapter):
    """#24189: the next run starts from the cursor, so it would never read that record again."""

    def _state(cursor: str) -> str:
        return json.dumps({"type": "STATE", "state": {"data": {"cursor": cursor}}})

    record = json.dumps({"type": "RECORD", "stream": "issues", "record": {"data": {"title": "t", "body": "b"}}})
    proc = _make_process_mock([_state("1"), record, _state("2")])
    with (
        patch("asyncio.create_subprocess_exec", return_value=proc),
        patch.object(adapter, "_ingest_content", new=AsyncMock(side_effect=RuntimeError("store down"))),
        patch.object(adapter, "_save_state", new=AsyncMock()) as mock_save,
    ):
        result = await adapter.sync(incremental=False)
    assert result.status == "partial"
    mock_save.assert_called_once_with({"cursor": "1"})


@pytest.mark.asyncio
async def test_a_status_trace_is_no_error_and_the_cursor_is_saved(adapter):
    """#24189: a source that reports its progress would otherwise start from the old cursor in every run."""
    status = json.dumps({"type": "TRACE", "trace": {"type": "STREAM_STATUS", "stream_status": {"status": "COMPLETE"}}})
    state = json.dumps({"type": "STATE", "state": {"data": {"cursor": "1"}}})
    proc = _make_process_mock([status, state])
    with (
        patch("asyncio.create_subprocess_exec", return_value=proc),
        patch.object(adapter, "_save_state", new=AsyncMock()) as mock_save,
    ):
        result = await adapter.sync(incremental=False)
    assert result.status == "success" and result.errors == []
    mock_save.assert_called_once_with({"cursor": "1"})


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_code, status", [(0, "success"), (1, "failed"), (-9, "failed")])
async def test_a_process_that_stopped_before_its_end_is_no_success(adapter, exit_code, status):
    """#24245: its stream ends the same way as one that was read to the end; only the exit code tells."""
    proc = _make_process_mock([])
    proc.wait.return_value = exit_code
    with patch("asyncio.create_subprocess_exec", return_value=proc):
        assert (await adapter.sync(incremental=False)).status == status


@pytest.mark.asyncio
async def test_sync_trace_messages_recorded_as_errors(adapter):
    trace_msg = json.dumps(
        {
            "type": "TRACE",
            "trace": {"error": {"message": "Connection refused"}},
        }
    )
    proc = _make_process_mock([trace_msg])
    with patch("asyncio.create_subprocess_exec", return_value=proc):
        with patch.object(adapter, "_load_state", new=AsyncMock(return_value=None)):
            result = await adapter.sync(incremental=False)
    assert any("Connection refused" in e for e in result.errors)


@pytest.mark.asyncio
async def test_sync_incremental_passes_state_arg(adapter):
    saved_state = {"cursor": "abc123"}
    proc = _make_process_mock([])
    captured_cmd = []

    async def capture(*args, **kwargs):
        captured_cmd.extend(args)
        return proc

    with patch("asyncio.create_subprocess_exec", side_effect=capture):
        with patch.object(adapter, "_load_state", new=AsyncMock(return_value=saved_state)):
            await adapter.sync(incremental=True)

    assert "--state" in captured_cmd


# ------------------------------------------------------------------
# field_map conversion
# ------------------------------------------------------------------


def test_convert_record_maps_title_and_body(adapter):
    data = {"title": "My Issue", "body": "Description", "url": "https://github.com/issue/1"}
    content = adapter._convert_record("issues", data)
    assert content is not None
    assert "My Issue" in content.content
    assert "Description" in content.content
    assert content.metadata.get("url") == "https://github.com/issue/1"


def test_convert_record_unmapped_fields_appended_as_json(adapter):
    data = {"title": "My Issue", "body": "Body", "extra_field": "surprise_value"}
    content = adapter._convert_record("issues", data)
    assert content is not None
    assert "surprise_value" in content.content


def test_convert_record_returns_none_for_empty_data(adapter):
    content = adapter._convert_record("issues", {})
    assert content is None


# ------------------------------------------------------------------
# discover_sources
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_discover_sources_filters_by_selected_streams(adapter):
    catalog_msg = json.dumps(
        {
            "type": "CATALOG",
            "catalog": {
                "streams": [
                    {"stream": {"name": "issues", "json_schema": {}}},
                    {"stream": {"name": "pull_requests", "json_schema": {}}},
                ]
            },
        }
    )
    proc = MagicMock()
    proc.returncode = 0
    proc.communicate = AsyncMock(
        return_value=(
            (catalog_msg + "\n").encode("utf-8"),
            b"",
        )
    )
    proc.kill = MagicMock()
    with patch("asyncio.create_subprocess_exec", return_value=proc):
        sources = await adapter.discover_sources()
    # Only "issues" is in selected_streams
    assert len(sources) == 1
    assert sources[0].name == "issues"


# ------------------------------------------------------------------
# fetch_content
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fetch_content_raises_not_implemented(adapter):
    with pytest.raises(NotImplementedError):
        await adapter.fetch_content("any-source-id")


# ------------------------------------------------------------------
# detect_changes
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_detect_changes_returns_empty_list(adapter):
    changes = await adapter.detect_changes()
    assert changes == []


# An external connector whose command ends with an error code did not succeed (#24336).

_SECRET = "x" * 24

_RECORD = '{"type": "RECORD", "stream": "issues", "record": {"data": {"title": "t", "body": "b"}}}'
_STATUS = '{"type": "CONNECTION_STATUS", "connectionStatus": {"status": "SUCCEEDED"}}'
_CATALOG = '{"type": "CATALOG", "catalog": {"streams": [{"name": "issues"}]}}'


def _adapter(tmp_path, lines: list, exit_code: int = 0, stderr: str = "") -> ExternalConnectorAdapter:
    script = tmp_path / "main.py"
    script.write_text(
        textwrap.dedent(f"""
            import sys
            for line in {lines!r}:
                print(line, flush=True)
            sys.stderr.write({stderr!r})
            sys.exit({exit_code})
            """),
        encoding="utf-8",
    )
    adapter = ExternalConnectorAdapter(
        ConnectorConfig(
            connector_id="x1", connector_type="external_adapter", name="x", config={"entrypoint": str(script)}
        )
    )
    adapter._ingest_content = AsyncMock()
    return adapter


def _adapter_whose_command_hangs(tmp_path) -> ExternalConnectorAdapter:
    adapter = _adapter(tmp_path, [])
    (tmp_path / "main.py").write_text("import time\ntime.sleep(600)\n", encoding="utf-8")
    return adapter


@pytest.mark.parametrize(
    "records, exit_code, status",
    [([_RECORD], 3, "partial"), ([], 3, "failed"), ([_RECORD], 0, "success"), ([], 0, "success")],
    ids=["stored-then-crashed", "crashed-with-nothing", "clean", "clean-with-nothing"],
)
async def test_an_error_code_decides_the_status_and_is_named(tmp_path, records, exit_code, status) -> None:
    result = await _adapter(tmp_path, records, exit_code).sync(incremental=False)

    assert result.status == status
    assert [error for error in result.errors if "exit code 3" in error] == result.errors
    assert bool(result.errors) == bool(exit_code)


@pytest.mark.parametrize("exit_code, moves", [(3, False), (0, True)], ids=["crashed", "contrast-clean"])
async def test_the_last_sync_time_stays_after_a_crashed_run(tmp_path, monkeypatch, exit_code, moves) -> None:
    written = MagicMock(return_value=None)
    monkeypatch.setattr(sync_result_mod, "get_redis_client", MagicMock())
    monkeypatch.setattr(sync_result_mod, "_write_last_sync", written)
    adapter = _adapter(tmp_path, [_RECORD], exit_code)

    await sync_result_mod.record_last_sync(adapter, "connector:x1", await adapter.sync(incremental=False))

    assert written.called is moves


@pytest.mark.parametrize("exit_code, ok", [(3, False), (0, True)], ids=["crashed", "contrast-clean"])
async def test_the_check_and_the_listing_fail_on_an_error_code(tmp_path, exit_code, ok) -> None:
    """The process wrote a good answer first: only its exit code says that it failed."""
    assert await _adapter(tmp_path, [_STATUS], exit_code).test_connection() is ok
    assert bool(await _adapter(tmp_path, [_CATALOG], exit_code).discover_sources()) is ok


async def test_what_the_command_says_about_an_error_is_masked(tmp_path, caplog) -> None:
    said = "login failed: password=%s" % _SECRET
    trace = '{"type": "TRACE", "trace": {"error": {"message": "%s"}}}' % said
    adapter = _adapter(tmp_path, [trace], 3, stderr=said + "\n")

    result = await adapter.sync(incremental=False)

    assert any("login failed" in error for error in result.errors)
    assert _SECRET not in " ".join(result.errors) + caplog.text


@pytest.mark.parametrize("command", ["check", "discover"])
async def test_a_command_stopped_for_taking_too_long_is_a_timeout_not_a_crash(tmp_path, monkeypatch, command) -> None:
    adapter = _adapter_whose_command_hangs(tmp_path)
    monkeypatch.setattr(adapter_mod, "_CHECK_TIMEOUT", 0.2)
    monkeypatch.setattr(adapter_mod, "_DISCOVER_TIMEOUT", 0.2)
    adapter.logger = MagicMock()

    outcome = await (adapter.test_connection() if command == "check" else adapter.discover_sources())

    assert not outcome
    adapter.logger.warning.assert_called_once()
    assert "timed out" in adapter.logger.warning.call_args.args[0]
    adapter.logger.error.assert_not_called()


async def test_a_cancelled_run_stops_the_process(tmp_path, monkeypatch) -> None:
    adapter = _adapter_whose_command_hangs(tmp_path)
    started: list = []
    spawn = asyncio.create_subprocess_exec

    async def _spawn(*args, **kwargs):
        started.append(await spawn(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(adapter_mod.asyncio, "create_subprocess_exec", _spawn)
    run = asyncio.create_task(adapter.sync(incremental=False))
    await eventually(lambda: bool(started))
    run.cancel()

    with pytest.raises(asyncio.CancelledError):
        await run
    assert started[0].returncode is not None


# ===== #24336: what a connector's settings hold is masked literally, also where no pattern knows it for a secret =====


_PIN = "Zr4k" * 2
_TOKEN = "Qm7-" * 4
_ADDRESS = "https:" + "//%s@host.example.invalid/hook" % _TOKEN


def _configured_adapter() -> ExternalConnectorAdapter:
    config = {"entrypoint": "main.py", "source_config": {"pwd": _PIN, "address": _ADDRESS, "mode": "incremental"}}
    return ExternalConnectorAdapter(
        ConnectorConfig(connector_id="c1", connector_type="external_adapter", name="n", config=config)
    )


@pytest.mark.parametrize("secret", [_PIN, _TOKEN, _ADDRESS], ids=["password", "token-of-the-address", "address"])
def test_a_stored_value_does_not_reach_the_result_of_a_run(secret) -> None:
    result = SyncResult(connector_id="c1", started_at=datetime(2026, 1, 1), completed_at=None, status="failed")

    _configured_adapter()._handle_trace({"trace": {"error": {"message": "refused for %s, sorry" % secret}}}, result)

    assert len(result.errors) == 1 and secret not in result.errors[0]
    assert "sorry" in result.errors[0]


def test_words_numbers_and_short_values_stay_readable() -> None:
    mask = known_value_mask({"source_config": {"mode": "incremental", "since": "2026-01-01", "pwd": "ab1"}})

    assert mask("incremental run since 2026-01-01, ab1") == "incremental run since 2026-01-01, ab1"


def test_settings_that_name_no_secret_stay_readable() -> None:
    plain = {
        "keywords": "alpha-release",
        "author": "jane-doe-9",
        "project_key": "PROJ-2026",
        "seed_urls": ["docs"],
        "max_tokens": 4096,
        "since": "2026-01-01T10:30:00Z",
        "credentials": {"type": "service_account", "token_uri": "token-endpoint-1"},
    }
    text = "alpha-release jane-doe-9 PROJ-2026 docs 4096 2026-01-01T10:30:00Z service_account token-endpoint-1"

    assert known_value_mask({"source_config": plain})(text) == text


@pytest.mark.parametrize(
    "name",
    ["apiKey", "apikeys", "x-api-key", "client_secret", "access_tokens", "Authorization", "x-auth", "bearer", "pwd"]
    + ["jwt", "cookie", "session_cookies", "privatekey"],
)
def test_a_short_value_under_a_secret_name_is_masked(name) -> None:
    assert _PIN[:5] not in known_value_mask({"source_config": {name: _PIN[:5]}})("was %s" % _PIN[:5])


def test_a_text_under_a_count_name_is_masked() -> None:
    assert _PIN not in known_value_mask({"max_tokens": _PIN})("was %s" % _PIN)


def test_a_stream_is_known_by_its_own_name() -> None:
    adapter = _configured_adapter()

    (source,) = adapter._catalog_to_sources({"streams": [{"name": "hook-%s" % _TOKEN}]})

    assert (source.source_id, source.path) == ("stream:hook-%s" % _TOKEN, "hook-%s" % _TOKEN)
    assert _TOKEN not in source.name
