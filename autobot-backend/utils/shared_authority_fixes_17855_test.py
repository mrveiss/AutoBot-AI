# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One pin per row of #17855: the shared authority keeps the fix the local copy lacked."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import fakeredis.aioredis
import pytest
from starlette.requests import Request

from autobot_shared import git_probe, network_utils, rate_limiter
from autobot_shared.config_file_loading import load_config_file
from autobot_shared.env_utils import env_flag
from autobot_shared.proxy_utils import get_client_ip
from autobot_shared.retry_mechanism import RetryMechanism, RetryPolicy
from autobot_shared.token_count import estimate_fast
from autobot_shared.url_safety import is_public_url
from utils.secrets_store_migration import ensure_and_read_shared_key


def test_row1_an_untrusted_peer_cannot_choose_its_address():
    scope = {"type": "http", "headers": [(b"x-forwarded-for", b"198.51.100.1")], "client": ("203.0.113.9", 5)}
    assert get_client_ip(Request(scope), trusted_proxies=[]) == "203.0.113.9"


def test_row2_blank_keeps_the_default_and_off_is_false(monkeypatch):
    monkeypatch.setenv("FLAG_17855", "")
    assert env_flag("FLAG_17855", False) is False
    monkeypatch.setenv("FLAG_17855", "off")
    assert env_flag("FLAG_17855", True) is False


@pytest.mark.parametrize("host", ["100.64.0.1", "224.0.0.1", "[::ffff:127.0.0.1]", "box.internal"])
def test_row3_the_full_blocked_set(host: str):
    assert is_public_url(f"http://{host}/") is False


def test_row4_git_ignores_config_injected_through_the_environment(tmp_path: Path, monkeypatch):
    git_probe.run_git(["init", "-q"], cwd=tmp_path, check=True)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.sshCommand")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "injected")
    assert "injected" not in git_probe.run_git(["config", "--get", "core.sshCommand"], cwd=tmp_path).stdout


def test_row5_racing_first_readers_get_one_persisted_key(tmp_path: Path):
    with ThreadPoolExecutor(max_workers=8) as pool:
        keys = set(pool.map(lambda _: ensure_and_read_shared_key(tmp_path), range(16)))
    assert keys == {(tmp_path / "secrets.key").read_bytes()}
    assert not (tmp_path / "secrets.key.tmp").exists()


def test_row6_an_interface_address_is_local(monkeypatch):
    monkeypatch.setattr(network_utils, "_interfaces", lambda: [("eth0", "192.0.2.7")])
    monkeypatch.setattr(network_utils, "_ip_cache", None)
    assert network_utils.is_local_ip("192.0.2.7") is True


def test_row7_cjk_text_is_more_than_one_token():
    assert estimate_fast("漢字" * 16) > 1


def test_row8_a_missing_config_is_reported_and_never_written(tmp_path: Path):
    path = tmp_path / "missing.yaml"
    loaded = load_config_file(path, lambda: {"a": 1}, "test")
    assert loaded.values == {"a": 1} and not loaded.loaded_from_file
    assert not path.exists()


@pytest.mark.asyncio
async def test_row9_two_workers_share_one_limit(monkeypatch):
    redis = fakeredis.aioredis.FakeRedis()

    async def client(database: str = "main"):
        return redis

    monkeypatch.setattr(rate_limiter, "get_async_redis_client", client)
    first, second = (rate_limiter.RateLimiter("row9", requests_per_minute=1, requests_per_hour=9) for _ in range(2))
    await first.record("k")
    assert await second.is_allowed("k") is False


@pytest.mark.asyncio
async def test_row10_a_bad_input_error_is_not_retried():
    calls = []

    async def fails():
        calls.append(1)
        raise ValueError("bad input")

    with pytest.raises(ValueError):
        await RetryMechanism(RetryPolicy(max_attempts=3, base_delay=0.0, jitter=False)).execute_async(fails)
    assert len(calls) == 1
