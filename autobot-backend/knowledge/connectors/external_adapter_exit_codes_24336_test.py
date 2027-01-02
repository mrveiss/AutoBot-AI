# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24336: an external connector whose command ends with an error code did not succeed.

The commands are real processes: a small script stands in for the connector package.
"""

from __future__ import annotations

import asyncio
import textwrap
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from api import _connector_sync_result as sync_result_mod
from autobot_shared.eventually import eventually
from knowledge.connectors import external_adapter as adapter_mod
from knowledge.connectors.external_adapter import ExternalConnectorAdapter
from knowledge.connectors.models import ConnectorConfig, SyncResult
from knowledge.connectors.secret_values import known_value_mask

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


@pytest.mark.parametrize("name", ["apiKey", "x-api-key", "client_secret", "access_tokens", "Authorization", "pwd"])
def test_a_short_value_under_a_secret_name_is_masked(name) -> None:
    assert _PIN[:5] not in known_value_mask({"source_config": {name: _PIN[:5]}})("was %s" % _PIN[:5])


def test_a_stream_is_known_by_its_own_name() -> None:
    adapter = _configured_adapter()

    (source,) = adapter._catalog_to_sources({"streams": [{"name": "hook-%s" % _TOKEN}]})

    assert (source.source_id, source.path) == ("stream:hook-%s" % _TOKEN, "hook-%s" % _TOKEN)
    assert _TOKEN not in source.name
