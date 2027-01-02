# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``GET /api/system/prompt_reload`` reloads what the program uses, and says when it did not (#24380)."""

import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from jinja2 import Environment, FileSystemLoader

import api.prompts as prompts_api
import prompt_manager as prompt_module
import prompt_reload
from api.system import reload_prompts
from autobot_shared.eventually import eventually
from autobot_shared.redis_subscription import subscription_messages
from initialization import lifespan
from tests.helpers._fake_pubsub_redis import FakePubSub, FakeRedis


@pytest.fixture
def prompts(tmp_path, monkeypatch):
    """A real PromptManager over a temporary directory, with its Redis copy left out."""
    (tmp_path / "greeting.md").write_text("old text", encoding="utf-8")
    manager = prompt_module.PromptManager.__new__(prompt_module.PromptManager)
    manager.prompts_dir = tmp_path
    manager.prompts, manager.templates, manager.yaml_sections = {}, {}, {}
    manager.jinja_env = Environment(loader=FileSystemLoader(str(tmp_path)), autoescape=True)
    manager._save_to_redis_cache = lambda *_args: None
    manager._update_prompt_change_cache = lambda: None
    manager._load_prompt_file(tmp_path / "greeting.md")
    monkeypatch.setattr(prompt_module, "get_prompt_manager", lambda: manager)
    return manager


@pytest.fixture
def redis(monkeypatch):
    shared = FakeRedis()
    monkeypatch.setattr(prompt_reload, "get_async_redis_client", AsyncMock(return_value=shared))
    return shared


@pytest.fixture
async def listener(redis):
    task = asyncio.create_task(prompt_reload.serve_reload_requests())
    await eventually(lambda: redis.listeners(prompt_reload.RELOAD_CHANNEL) == 1, watch=task)
    yield task
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _edit(manager, text, name="greeting.md"):
    (manager.prompts_dir / name).write_text(text, encoding="utf-8")


@pytest.mark.asyncio
async def test_a_changed_prompt_file_is_served_after_the_call(prompts, listener):
    _edit(prompts, "new text")
    assert prompts.get("greeting") == "old text"

    answer = await reload_prompts(admin_check=True)

    assert answer["status"] == "success"
    assert prompts.get("greeting") == "new text"


@pytest.mark.asyncio
async def test_a_file_that_does_not_load_is_answered_as_a_failure_and_changes_nothing(prompts, listener):
    _edit(prompts, "new text")
    _edit(prompts, "{% if %}", name="broken.md")

    answer = await reload_prompts(admin_check=True)

    body = json.loads(answer.body)
    assert answer.status_code == 500 and body["status"] == "error"
    assert "TemplateSyntaxError" not in body["message"] and "Expected an expression" not in body["message"]
    assert prompts.get("greeting") == "old text"


@pytest.mark.asyncio
async def test_without_a_listener_the_other_workers_are_not_claimed(prompts, redis):
    answer = await reload_prompts(admin_check=True)

    assert answer.status_code == 503 and json.loads(answer.body)["status"] == "error"


@pytest.mark.asyncio
async def test_a_silent_worker_fails_the_call_and_the_log_counts_it(prompts, listener, redis, monkeypatch, caplog):
    monkeypatch.setattr(prompt_reload, "PROMPT_RELOAD_ACK_TIMEOUT_SECONDS", 0.05)
    await redis.pubsub().subscribe(prompt_reload.RELOAD_CHANNEL)  # listening, but never answers

    answer = await reload_prompts(admin_check=True)

    assert answer.status_code == 503
    assert "1 of 2 workers acked in time" in caplog.text
    assert not [record for record in caplog.records if record.exc_info], "a late worker is no error with a traceback"


@pytest.mark.asyncio
async def test_a_failure_while_closing_keeps_a_confirmed_reload(prompts, listener, redis, monkeypatch):
    class _FailsToClose(FakePubSub):
        async def aclose(self):
            await super().aclose()
            raise ConnectionError("close failed")

    monkeypatch.setattr(redis, "pubsub", lambda: _FailsToClose(redis))

    answer = await reload_prompts(admin_check=True)

    assert answer["status"] == "success"


@pytest.mark.asyncio
async def test_without_redis_the_other_workers_are_not_claimed(prompts, monkeypatch):
    monkeypatch.setattr(prompt_reload, "get_async_redis_client", AsyncMock(return_value=None))

    answer = await reload_prompts(admin_check=True)

    assert answer.status_code == 503


@pytest.mark.asyncio
@pytest.mark.parametrize("ok", [False, "false"], ids=["failed", "not-a-yes"])
async def test_a_second_worker_that_fails_to_reload_fails_the_call(prompts, listener, redis, ok):
    other = redis.pubsub()
    await other.subscribe(prompt_reload.RELOAD_CHANNEL)

    async def _refuse():
        async for message in subscription_messages(other):
            if message["type"] != "message":
                continue
            request_id = json.loads(message["data"])["request_id"]
            await redis.publish(prompt_reload.ACK_PREFIX + request_id, json.dumps({"ok": ok}))

    refusing = asyncio.create_task(_refuse())
    try:
        answer = await reload_prompts(admin_check=True)
    finally:
        refusing.cancel()

    assert answer.status_code == 503


@pytest.mark.asyncio
async def test_a_worker_reloads_when_another_one_asks(prompts, listener, redis):
    _edit(prompts, "new text")

    await redis.publish(prompt_reload.RELOAD_CHANNEL, json.dumps({"origin": "worker-b", "request_id": "r1"}))

    await eventually(lambda: prompts.get("greeting") == "new text", watch=listener)


@pytest.mark.asyncio
async def test_a_bad_request_does_not_end_the_subscription(prompts, listener, redis):
    _edit(prompts, "new text")

    await redis.publish(prompt_reload.RELOAD_CHANNEL, "not json")
    await redis.publish(prompt_reload.RELOAD_CHANNEL, json.dumps({"origin": "worker-b", "request_id": "r2"}))

    await eventually(lambda: prompts.get("greeting") == "new text", watch=listener)
    assert redis.listeners(prompt_reload.RELOAD_CHANNEL) == 1


@pytest.mark.asyncio
async def test_a_subscription_that_follows_a_failure_reloads_what_was_missed(prompts, redis, monkeypatch):
    _edit(prompts, "new text")
    monkeypatch.setattr(prompt_reload, "PROMPT_RELOAD_ACK_TIMEOUT_SECONDS", 0.01)
    connect = AsyncMock(side_effect=[ConnectionError("down"), redis])
    monkeypatch.setattr(prompt_reload, "get_async_redis_client", connect)

    task = asyncio.create_task(prompt_reload.serve_reload_requests())
    try:
        await eventually(lambda: prompts.get("greeting") == "new text", watch=task)
        assert redis.listeners(prompt_reload.RELOAD_CHANNEL) == 1
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.fixture
def reloads(monkeypatch):
    """``reload_this_process`` replaced: each call is counted and waits until ``release`` is set."""
    calls = SimpleNamespace(count=0, release=asyncio.Event())

    async def _reload():
        calls.count += 1
        await calls.release.wait()
        return True

    monkeypatch.setattr(prompt_reload, "reload_this_process", _reload)
    return calls


def _confirm(redis):
    """A further confirmation, as redis-py yields after it connected again; the first comes with ``subscribe``."""
    redis.subscribers[prompt_reload.RELOAD_CHANNEL][0].put_nowait({"type": "subscribe"})


@pytest.mark.asyncio
async def test_the_first_subscription_does_not_reload(reloads, listener, redis):
    await redis.publish(
        prompt_reload.RELOAD_CHANNEL, json.dumps({"origin": prompt_reload.WORKER_ID, "request_id": "r"})
    )
    await eventually(lambda: redis.subscribers[prompt_reload.RELOAD_CHANNEL][0].empty(), watch=listener)

    assert reloads.count == 0


@pytest.mark.asyncio
async def test_a_flapping_subscription_reloads_one_at_a_time_and_keeps_listening(reloads, listener, redis):
    queue = redis.subscribers[prompt_reload.RELOAD_CHANNEL][0]
    _confirm(redis)
    await eventually(lambda: reloads.count == 1, watch=listener)
    for _ in range(3):
        _confirm(redis)
    await eventually(queue.empty, watch=listener)  # the listener goes on while the reload waits
    assert reloads.count == 1

    reloads.release.set()

    await eventually(lambda: reloads.count == 2, watch=listener)


@pytest.mark.asyncio
async def test_stopping_the_listener_leaves_no_task_and_no_subscription(redis):
    app = SimpleNamespace(state=SimpleNamespace())
    prompt_reload.start_prompt_reload_listener(app)
    await eventually(lambda: redis.listeners(prompt_reload.RELOAD_CHANNEL) == 1)

    await prompt_reload.stop_prompt_reload_listener(app)

    assert app.state.prompt_reload_task.cancelled()
    assert redis.listeners(prompt_reload.RELOAD_CHANNEL) == 0


@pytest.mark.asyncio
async def test_a_reload_drops_the_cached_prompt_listing(prompts, listener, monkeypatch):
    monkeypatch.setattr(prompts_api, "_prompts_cache", {"prompts": ["stale"], "defaults": {}})

    await reload_prompts(admin_check=True)

    assert prompts_api._prompts_cache is None


@pytest.fixture
def empty_yaml(prompts):
    (prompts.prompts_dir / "empty.yml").write_text("", encoding="utf-8")


@pytest.mark.asyncio
async def test_an_empty_yaml_file_does_not_refuse_the_reload(prompts, empty_yaml, listener):
    _edit(prompts, "new text")

    answer = await reload_prompts(admin_check=True)

    assert answer["status"] == "success" and prompts.get("greeting") == "new text"


@pytest.fixture
def broken_yaml(prompts):
    (prompts.prompts_dir / "broken.yml").write_text("role: [unclosed", encoding="utf-8")


@pytest.mark.asyncio
async def test_a_broken_yaml_file_refuses_the_reload_and_is_named_in_the_log(prompts, broken_yaml, listener, caplog):
    answer = await reload_prompts(admin_check=True)

    assert answer.status_code == 500
    assert "broken.yml" in caplog.text


@pytest.mark.asyncio
async def test_the_listener_is_started_in_phase_1(monkeypatch):
    started = []
    monkeypatch.setattr(lifespan, "instrument_redis", lambda: None)
    monkeypatch.setattr(lifespan, "instrument_aiohttp", lambda: None)
    monkeypatch.setattr(lifespan, "start_prompt_reload_listener", started.append)
    for name in (
        "_check_env_drift",
        "_init_config",
        "_init_secrets_store",
        "_init_security_layer",
        "_init_database",
        "_hydrate_llm_provider_keys",
        "_init_chat_history_manager",
        "_init_conversation_file_manager",
        "_init_chat_workflow_manager",
        "_init_cache_coordinator",
        "_init_skills",
        "_init_builtin_extensions",
        "_init_transcriber_db",
        "register_speech_providers",
        "update_app_state_multi",
    ):
        monkeypatch.setattr(lifespan, name, AsyncMock())
    app = SimpleNamespace(state=SimpleNamespace())

    await lifespan.initialize_critical_services(app)

    assert started == [app]


class _CountedLock:
    """The reload lock, which also counts who has asked for it."""

    def __init__(self):
        self._lock, self.asked = threading.Lock(), 0

    def __enter__(self):
        self.asked += 1
        self._lock.acquire()

    def __exit__(self, *_exc):
        self._lock.release()


@pytest.mark.asyncio
async def test_a_second_reload_reads_only_after_the_first_has_been_applied(prompts, monkeypatch):
    lock = _CountedLock()
    monkeypatch.setattr(prompt_reload, "_RELOAD_LOCK", lock)
    read, inside, go_on, reads = prompt_reload._read_all, threading.Event(), threading.Event(), []

    def _held_first(manager):
        reads.append(1)
        found = read(manager)
        if len(reads) == 1:
            inside.set()
            go_on.wait(5)
        return found

    monkeypatch.setattr(prompt_reload, "_read_all", _held_first)
    first = asyncio.create_task(asyncio.to_thread(prompt_reload.reload_from_disk, prompts))
    assert await asyncio.to_thread(inside.wait, 5)
    _edit(prompts, "new text")
    second = asyncio.create_task(asyncio.to_thread(prompt_reload.reload_from_disk, prompts))
    await eventually(lambda: lock.asked == 2)
    assert len(reads) == 1
    go_on.set()

    assert await asyncio.gather(first, second) == [True, True]
    assert prompts.get("greeting") == "new text"
