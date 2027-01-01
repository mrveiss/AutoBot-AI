# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One usage record for each request to an external speech provider (#24516).

The records are in the cost tracker's store (``services/llm_cost_tracker.py``): the same Redis database, under its
key prefix. They have a list of their own, written and read here only: the readers of the tracker's list count by
position and need a price. Daily counters beside it are what the views add up. No total of a language model changes.

A request is counted from :func:`sent`, called where the choice is confirmed right before a body leaves. Once the
metered block has ended, :func:`sent` refuses: a worker thread or task left behind by a stop sends nothing. No price
is known for speech, so a record's cost is None, and a sum says how many requests it does not price. A record holds
no text, audio, file name, address or key, and an error only as its kind.

Recording never delays or fails speech: it runs as a retained background task, at most ``MAX_PENDING`` at once, and
its failure is logged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import aiohttp

from autobot_shared.async_compat import fire_and_forget, pending_background_tasks
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from autobot_shared.time_utils import utc_timestamp
from constants.ttl_constants import TTL_90_DAYS

logger = get_logger(__name__)

RECOGNITION = "recognition"
OUTPUT = "output"
#: What each direction is measured in.
UNITS = {RECOGNITION: "seconds", OUTPUT: "characters"}
#: One hash per day. Outside the ``llm_cost:by_*`` scans of the language-model listings.
DAILY_KEY = "llm_cost:speech"
#: The speech records, newest first; never more than ``MAX_RECORDS``.
RECORDS_KEY = "llm_cost:speech_records"
MAX_RECORDS = 100_000
#: Records being written at once; past this a new one is dropped, as a stalled store must not pile them up.
MAX_PENDING = 100
_TASK = "speech-usage"
#: What a speech row of a usage CSV holds beside the language-model columns.
SPEECH_CSV_FIELDS = ("direction", "characters", "seconds")
#: What a file export writes for a cost nobody knows.
UNKNOWN_COST = "unknown"
_COUNTERS = ("requests", "failed", "amount", "amount_unknown", "cost_unknown", "cost_usd")
#: Failures to connect: no body left AutoBot.
_NOTHING_LEFT = (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError)


@dataclass
class SpeechCall:
    """One call of an external provider, and how many bodies it has sent so far."""

    direction: str
    provider: str
    model: str = ""
    characters: int | None = None
    seconds: float | None = None
    #: The bodies one request takes: more than one where a provider uploads and then asks.
    sends_per_request: int = 1
    sends: int = 0
    #: Set when the metered block ends; nothing may be sent for this call afterwards.
    closed: bool = False
    #: ``sent`` runs in worker threads: a send is counted before the block closes, or refused.
    lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    def requests(self) -> int:
        return math.ceil(self.sends / self.sends_per_request)


class SpeechCallEnded(RuntimeError):
    """A send was tried after its call had ended (stopped or failed); nothing was sent."""


_CALL: ContextVar[SpeechCall | None] = ContextVar("speech_usage_call", default=None)


def sent() -> None:
    """A body is about to leave for the provider of the surrounding :func:`metered` block.

    Raises :class:`SpeechCallEnded` when that block has ended, so that the body does not leave. BLOCKING briefly.
    """
    if (call := _CALL.get()) is not None:
        with call.lock:
            if call.closed:
                raise SpeechCallEnded("the speech request was stopped or had failed; nothing was sent")
            call.sends += 1


def not_sent() -> None:
    """The last body announced by :func:`sent` did not leave: no connection was made."""
    if (call := _CALL.get()) is not None and call.sends:
        call.sends -= 1


def used_model(model: str) -> None:
    """The model the provider of the surrounding block asks for."""
    if (call := _CALL.get()) is not None:
        call.model = model


@contextmanager
def metered(call: SpeechCall) -> Iterator[None]:
    """Record what *call* sends within the block, however the block ends."""
    token = _CALL.set(call)
    failure: BaseException | None = None
    try:
        yield
    except BaseException as exc:
        failure = exc
        raise
    finally:
        _CALL.reset(token)
        with call.lock:
            call.closed = True
        _finish(call, failure)


def _chain(exc: BaseException | None) -> Iterator[BaseException]:
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__


def _error_kind(failure: BaseException | None) -> str | None:
    """The kind of *failure*, never its message: that may quote a text, a path or an address."""
    if failure is None:
        return None
    if isinstance(failure, asyncio.CancelledError):
        return "stopped"
    if any(isinstance(exc, TimeoutError) for exc in _chain(failure)):
        return "timeout"
    return type(failure).__name__


def _finish(call: SpeechCall, failure: BaseException | None) -> None:
    """Schedule the records of one ended call; a request sent again before the last one failed."""
    try:
        if call.sends and any(isinstance(exc, _NOTHING_LEFT) for exc in _chain(failure)):
            call.sends -= 1
        if not call.sends:
            return
        if sum(task.get_name() == _TASK for task in pending_background_tasks()) >= MAX_PENDING:
            log_once(logger, logging.WARNING, "backlog", "Speech usage records are dropped: too many wait for Redis")
            return
        outcomes = ["retried"] * (call.requests - 1) + [_error_kind(failure)]
        fire_and_forget(_store([_record(call, kind) for kind in outcomes]), name=_TASK)
    except Exception as exc:
        logger.error("A %s request to %s is not recorded: %s", call.direction, call.provider, type(exc).__name__)


def _record(call: SpeechCall, error_kind: str | None) -> dict:
    return {
        "timestamp": utc_timestamp(),
        "provider": call.provider,
        "model": call.model,
        "direction": call.direction,
        "characters": call.characters,
        "seconds": call.seconds,
        "cost_usd": None,  # nobody knows the price
        "success": error_kind is None,
        "error_kind": error_kind,
    }


def _increments(record: dict) -> dict[str, float]:
    """What *record* adds to its day's counters."""
    direction = record["direction"]
    amount = record[UNITS[direction]]
    added = {"requests": 1, "failed": 0 if record["success"] else 1}
    added["amount" if amount is not None else "amount_unknown"] = amount if amount is not None else 1
    if record["cost_usd"] is None:
        added["cost_unknown"] = 1
    else:
        added["cost_usd"] = record["cost_usd"]
    key = (direction, record["provider"], record["model"])
    return {json.dumps([*key, name]): value for name, value in added.items()}


async def _store(records: list[dict]) -> None:
    """Write *records* to the speech list and count them under their day."""
    try:
        from services.llm_cost_tracker import get_cost_tracker  # function-local: it loads the pricing stack

        redis = await get_cost_tracker().get_redis()
        async with redis.pipeline() as pipe:
            for record in records:
                day = record["timestamp"][:10]
                await pipe.lpush(RECORDS_KEY, json.dumps(record))
                for name, value in _increments(record).items():
                    await pipe.hincrbyfloat(f"{DAILY_KEY}:{day}", name, value)
                await pipe.expire(f"{DAILY_KEY}:{day}", TTL_90_DAYS)
            await pipe.ltrim(RECORDS_KEY, 0, MAX_RECORDS - 1)
            await pipe.execute()
    except Exception as exc:
        logger.error("Failed to store %d speech usage records: %s", len(records), type(exc).__name__)


def _row(direction: str, provider: str, model: str, counters: dict[str, float]) -> dict:
    return {
        "direction": direction,
        "provider": provider,
        "model": model,
        "unit": UNITS[direction],
        "amount": round(counters["amount"], 2),
        "amount_unknown_requests": int(counters["amount_unknown"]),
        "requests": int(counters["requests"]),
        "failed": int(counters["failed"]),
        "known_cost_usd": round(counters["cost_usd"], 6),
        "unknown_cost_requests": int(counters["cost_unknown"]),
    }


def _summary(days: list[dict]) -> dict:
    """The rows and totals of the day hashes; the known cost stands beside the count nobody priced."""
    sums: dict[tuple, dict[str, float]] = {}
    for day in days:
        for counter, value in day.items():
            direction, provider, model, name = json.loads(counter)
            counters = sums.setdefault((direction, provider, model), dict.fromkeys(_COUNTERS, 0.0))
            counters[name] += float(value)
    rows = [_row(*key, counters) for key, counters in sorted(sums.items())]
    totals = ("requests", "failed", "unknown_cost_requests")
    return {
        "rows": rows,
        **{name: sum(row[name] for row in rows) for name in totals},
        "known_cost_usd": round(sum(row["known_cost_usd"] for row in rows), 6),
    }


async def get_speech_usage(start_date: datetime, end_date: datetime) -> dict | None:
    """Speech usage between the two days, both included; None when the store cannot be read."""
    try:
        from services.llm_cost_tracker import get_cost_tracker

        redis = await get_cost_tracker().get_redis()
        pipe = redis.pipeline()
        day = start_date
        while day.date() <= end_date.date():
            pipe.hgetall(f"{DAILY_KEY}:{day.strftime('%Y-%m-%d')}")
            day += timedelta(days=1)
        stored = await pipe.execute()
        return _summary([{_text(k): _text(v) for k, v in one.items()} for one in stored])
    except Exception as exc:
        logger.error("Failed to read speech usage: %s", type(exc).__name__)
        return None


def _text(value: Any) -> str:
    return value.decode("utf-8") if isinstance(value, bytes) else str(value)


async def speech_csv_rows(limit: int) -> list[dict]:
    """The newest *limit* speech records as rows of a usage CSV: an unknown cost by name, no token counts.

    Raises when the store cannot be read, so that an export never silently lacks them.
    """
    from services.llm_cost_tracker import get_cost_tracker

    redis = await get_cost_tracker().get_redis()
    rows = [json.loads(raw) for raw in await redis.lrange(RECORDS_KEY, 0, limit - 1)]
    for row in rows:
        row.update(input_tokens="", output_tokens="")
        if row["cost_usd"] is None:
            row["cost_usd"] = UNKNOWN_COST
    return rows


def prometheus_lines(usage: dict | None) -> list[str]:
    """Speech gauges; none when the usage cannot be read, so that no zero is reported for it."""
    if usage is None:
        return []
    gauges = (
        ("autobot_speech_requests", "Requests to external speech providers", usage["requests"]),
        ("autobot_speech_unknown_cost_requests", "Speech requests with no known price", usage["unknown_cost_requests"]),
        ("autobot_speech_known_cost_usd", "Known speech cost in USD, priced requests only", usage["known_cost_usd"]),
    )
    lines: list[str] = []
    for name, text, value in gauges:
        lines += ["", f"# HELP {name} {text}", f"# TYPE {name} gauge", f"{name} {value}"]
    return lines
