# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Reload the prompt files in every backend worker process (#24380).

Each worker holds its own ``PromptManager`` (``prompts``, ``templates``, ``yaml_sections``) and its own
prompt listing (``api/prompts.py``), so a reload in the worker that got the request changes only that one.
Every worker therefore listens on :data:`RELOAD_CHANNEL`; the worker asked to reload does its own first,
publishes, and waits for one answer from each listener ``PUBLISH`` counted.

A worker whose subscription was down has missed what was published meanwhile, so it reloads when it
is subscribed again.

A reload is all or nothing: if any prompt file does not load, the worker keeps the prompts it had. A YAML
file that is empty or not a mapping is no prompt, here as in the normal load.

Redis pub/sub is not scoped by database or installation: backends that share one Redis server hear each
other's requests.
Every other caller of the prompt manager reads it at call time, so nothing else holds a copy.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.prompt_files import YAML_PROMPT_EXTENSIONS, is_prompt_file
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.ssot_constants import TTL_10_MINUTES

logger = get_logger(__name__)

RELOAD_CHANNEL = "autobot:prompts:reload"
ACK_PREFIX = "autobot:prompts:reload-ack:"
#: This process's identity on the channel; it does not reload twice for its own request.
WORKER_ID: str = uuid.uuid4().hex
#: How long a reload waits for the other workers, and a lost listener waits before it subscribes again.
PROMPT_RELOAD_ACK_TIMEOUT_SECONDS: float = env_float_clamped(
    "AUTOBOT_PROMPT_RELOAD_ACK_TIMEOUT_SECONDS", default=10.0, positive_finite=True
)
#: One reload at a time in this process, or an older read could be applied after a newer one.
_RELOAD_LOCK = threading.Lock()
#: While the listener stays without a subscription, how often it says so again.
OUTAGE_LOG_INTERVAL_SECONDS: int = TTL_10_MINUTES


@dataclass(frozen=True)
class ReloadOutcome:
    """What the route answers: whether every worker reloaded, the HTTP status and the words."""

    ok: bool
    status_code: int
    message: str


_LOAD_FAILED = ReloadOutcome(False, 500, "Prompt reload failed; the previous prompts stay in use. See the log.")
_UNCONFIRMED = ReloadOutcome(
    False,
    503,
    "Prompts were reloaded in the worker process that answered, but not confirmed in the others. "
    "Restart the backend to load them everywhere.",
)


def _holds_no_prompt(path: Path) -> bool:
    """A YAML file that parses to something other than a mapping: the normal load skips it with a warning."""
    if path.suffix not in YAML_PROMPT_EXTENSIONS:
        return False
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:  # not swallowed: the loader reads it next, fails the same way and logs the file by name
        return False
    if isinstance(data, dict):
        return False
    logger.warning("Prompt reload: %s is not a YAML mapping; skipped", path)
    return True


def _read_all(manager: Any) -> tuple[dict, dict, dict] | None:
    """(prompts, templates, yaml_sections) read from *manager*'s directory, or None if any file fails."""
    if not manager.prompts_dir.is_dir():
        logger.error("Prompt reload: directory %s not found", manager.prompts_dir)
        return None
    merged: tuple[dict, dict, dict] = ({}, {}, {})
    for path in manager.prompts_dir.rglob("*"):
        if not path.is_file() or not is_prompt_file(path.name) or _holds_no_prompt(path):
            continue
        one = copy.copy(manager)
        one.prompts, one.templates, one.yaml_sections = {}, {}, {}
        load = one._load_yaml_prompt_file if path.suffix in YAML_PROMPT_EXTENSIONS else one._load_prompt_file
        load(path)
        if not one.templates:  # the loader logs its own error and returns
            logger.error("Prompt reload: %s did not load", path)
            return None
        for target, part in zip(merged, (one.prompts, one.templates, one.yaml_sections)):
            target.update(part)
    return merged if merged[0] else None


def reload_from_disk(manager: Any) -> bool:
    """Replace *manager*'s prompts with what is on disk now, bypassing the Redis copy; False keeps the old set."""
    with _RELOAD_LOCK:  # every caller is a thread: the route, the listener and the catch-up
        loaded = _read_all(manager)
        if loaded is None:
            return False
        manager.prompts, manager.templates, manager.yaml_sections = loaded
        # So a worker that starts later reads this set, not an older cached one.
        manager._save_to_redis_cache(manager._get_cache_key(), {"prompts": manager.prompts})
        manager._update_prompt_change_cache()
    return True


async def reload_this_process() -> bool:
    """Reload this worker's prompts and drop its cached prompt listing."""
    from api.prompts import forget_prompt_listing
    from prompt_manager import get_prompt_manager

    await forget_prompt_listing()
    try:
        return await asyncio.to_thread(lambda: get_prompt_manager().reload())
    except Exception:
        logger.exception("Prompt reload failed in this worker")
        return False


async def _collect_answers(pubsub: Any, expected: int) -> bool:
    """True when *expected* listeners answer in time and each says it reloaded."""
    seen, all_ok = 0, True
    async with asyncio.timeout(PROMPT_RELOAD_ACK_TIMEOUT_SECONDS):
        async for message in pubsub.listen():
            if message.get("type") != "message":
                continue
            all_ok = json.loads(decode_redis_value(message["data"]))["ok"] and all_ok
            seen += 1
            if seen >= expected:
                break
    return all_ok and seen >= expected


async def _ask_every_worker() -> bool:
    """Publish the request; True only when every listening worker confirms."""
    redis = await get_async_redis_client(database="main")
    if redis is None:
        return False
    pubsub, request_id = redis.pubsub(), uuid.uuid4().hex
    try:
        await pubsub.subscribe(ACK_PREFIX + request_id)  # before publishing, or a fast answer is missed
        request = json.dumps({"origin": WORKER_ID, "request_id": request_id})
        listening = await redis.publish(RELOAD_CHANNEL, request)
        # Nobody listening means not even this worker is, so the others cannot be known.
        return bool(listening) and await _collect_answers(pubsub, listening)
    finally:
        await pubsub.aclose()


async def reload_in_all_workers() -> ReloadOutcome:
    """Reload here, then in every other worker, and say truthfully what happened."""
    if not await reload_this_process():
        return _LOAD_FAILED
    try:
        confirmed = await _ask_every_worker()
    except Exception:  # includes the answer timeout
        logger.exception("Prompt reload could not be confirmed in the other workers")
        confirmed = False
    return ReloadOutcome(True, 200, "Prompts reloaded successfully") if confirmed else _UNCONFIRMED


async def _answer(redis: Any, data: Any) -> None:
    """Reload for one request, unless it is our own, and publish the result."""
    request = json.loads(decode_redis_value(data))
    ok = True if request["origin"] == WORKER_ID else await reload_this_process()
    await redis.publish(ACK_PREFIX + request["request_id"], json.dumps({"ok": ok}))


class _Outage:
    """What the listener has logged about the current loss of its subscription."""

    def __init__(self) -> None:
        self.logged_at: float | None = None

    def failed(self, what: str, *, trace: bool = False) -> None:
        """The first failure in full; after that one short line per :data:`OUTAGE_LOG_INTERVAL_SECONDS`."""
        now = time.monotonic()
        if self.logged_at is None:
            logger.warning("%s; retrying", what, exc_info=trace)
        elif now - self.logged_at >= OUTAGE_LOG_INTERVAL_SECONDS:
            logger.warning("%s; still retrying", what)
        else:
            return
        self.logged_at = now

    def over(self) -> bool:
        """True, and one line, when this subscription follows a failure."""
        if self.logged_at is None:
            return False
        logger.warning("Prompt reload listener subscribed again; reloading for what it may have missed")
        self.logged_at = None
        return True


class _CatchUp:
    """Reload after a lost subscription, beside the listener: one at a time, and once more if asked meanwhile."""

    def __init__(self) -> None:
        self.task: asyncio.Task | None = None
        self.wanted = False

    def request(self) -> None:
        self.wanted = True
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._run(), name="prompt-reload-catch-up")

    async def _run(self) -> None:
        while self.wanted:
            self.wanted = False
            try:
                await reload_this_process()
            except Exception:
                logger.exception("Prompt reload after a lost subscription failed")

    def cancel(self) -> None:
        if self.task is not None:
            self.task.cancel()


async def _listen(redis: Any, outage: _Outage, catch_up: _CatchUp) -> None:
    """Answer reload requests until the subscription ends; one bad request does not end it."""
    pubsub = redis.pubsub()
    try:
        await pubsub.subscribe(RELOAD_CHANNEL)
        if outage.over():
            catch_up.request()
        confirmed = False
        async for message in pubsub.listen():
            # redis-py reconnects and subscribes again by itself; only a second confirmation shows it.
            if message.get("type") == "subscribe":
                if confirmed:
                    logger.warning("Prompt reload subscription was renewed; reloading for what it may have missed")
                    catch_up.request()
                confirmed = True
            if message.get("type") != "message":
                continue
            try:
                await _answer(redis, message["data"])
            except Exception:
                logger.warning("A prompt reload request could not be answered", exc_info=True)
    finally:
        await pubsub.aclose()


async def serve_reload_requests() -> None:
    """The per-worker listener; it subscribes again after any failure."""
    outage, catch_up = _Outage(), _CatchUp()
    try:
        while True:
            try:
                redis = await get_async_redis_client(database="main")
                if redis is None:
                    outage.failed("Prompt reload listener has no Redis connection")
                else:
                    await _listen(redis, outage, catch_up)
                    outage.failed("Prompt reload subscription ended")
            except Exception:
                outage.failed("Prompt reload listener failed", trace=True)
            await asyncio.sleep(PROMPT_RELOAD_ACK_TIMEOUT_SECONDS)
    finally:
        catch_up.cancel()


def start_prompt_reload_listener(app: Any) -> None:
    """Start this worker's listener and keep the task on ``app.state``."""
    app.state.prompt_reload_task = asyncio.create_task(serve_reload_requests(), name="prompt-reload-listener")


async def stop_prompt_reload_listener(app: Any) -> None:
    """Cancel the listener before the Redis pools close."""
    task = getattr(app.state, "prompt_reload_task", None)
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
