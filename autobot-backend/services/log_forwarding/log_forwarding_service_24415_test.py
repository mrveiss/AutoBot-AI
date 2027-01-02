# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Levels, retries, outages, egress and what an answer shows (#24415)."""

from __future__ import annotations

import asyncio
import contextlib

import pytest

from autobot_shared.eventually import eventually
from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER
from services.log_forwarding import http_destinations, service, settings
from services.log_forwarding.base import LogDestination
from services.log_forwarding.changes import merged_destination, new_destination
from services.log_forwarding.destination_config import DestinationConfig, DestinationType, masked_destination_url
from services.log_forwarding.entry import ForwardedEntry
from services.log_forwarding.factory import create_destination
from services.log_forwarding.service import LogForwarder


class _NoSources:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None


class _Recorder(LogDestination):
    """Fails its first ``fail`` sends, then records."""

    fail = 0

    def __init__(self, config: DestinationConfig):
        super().__init__(config)
        self.attempts, self.got = 0, []

    async def _deliver(self, entries) -> None:
        self.attempts += 1
        if self.attempts <= self.fail:
            raise ConnectionRefusedError()
        self.got.extend(e.message for e in entries)

    async def _probe(self) -> None:
        return None


def _config(name: str = "rec", **changes) -> DestinationConfig:
    base = {"name": name, "type": DestinationType.SYSLOG, "url": "collector.example", "batch_timeout": 0.1}
    return DestinationConfig(**{**base, "retry_delay": 0.1, **changes})


async def _started(tmp_path, monkeypatch, config: DestinationConfig, fail: int = 0) -> LogForwarder:
    monkeypatch.setattr(_Recorder, "fail", fail)
    monkeypatch.setattr(service, "create_destination", _Recorder)
    forwarder = LogForwarder(config_path=str(tmp_path / "log_forwarding.json"), sources=_NoSources())
    await forwarder.save_destination(config.name, lambda _existing: config)
    assert await forwarder.request_start()
    return forwarder


async def test_lines_below_the_minimum_level_are_not_sent_and_a_failed_send_is_retried(tmp_path, monkeypatch) -> None:
    forwarder = await _started(tmp_path, monkeypatch, _config(min_level="Warning"), fail=2)
    destination = forwarder.destinations["rec"]

    forwarder.queue_log("chatter", level="info")
    forwarder.queue_log("broken", level="ERROR")
    await eventually(lambda: "broken" in destination.got)
    await forwarder.close()

    assert "chatter" not in destination.got
    assert destination.attempts == 3 and destination.stats["failed_count"] == 0


async def test_a_destination_that_is_down_holds_a_bounded_number_of_lines(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "QUEUE_SIZE", 5)
    forwarder = await _started(tmp_path, monkeypatch, _config(retry_count=0), fail=1000)
    destination = forwarder.destinations["rec"]

    for number in range(100):
        forwarder.queue_log(f"line {number}")

    assert forwarder.queue_size <= 5
    await forwarder.close()
    assert destination.stats["failed_count"] >= 95


async def test_a_destination_added_while_running_gets_lines(tmp_path, monkeypatch) -> None:
    forwarder = await _started(tmp_path, monkeypatch, _config())
    await forwarder.save_destination("more", lambda _existing: _config("more"))

    forwarder.queue_log("after")

    await eventually(lambda: "after" in forwarder.destinations["more"].got)
    await forwarder.close()


@pytest.mark.parametrize("url", ["http://127.0.0.1:9", "http://169.254.169.254", "http://192.0.2.10"])
async def test_an_http_destination_is_held_to_the_egress_policy(monkeypatch, url: str) -> None:
    monkeypatch.setattr(http_destinations, "instance_host_egress", lambda: False)
    destination = create_destination(DestinationConfig(name="w", type=DestinationType.WEBHOOK, url=url))

    sent = await destination.send([ForwardedEntry.build("line", "Information", "test", None)])

    assert not sent
    assert "egress policy" in destination.stats["last_error"]


async def test_health_is_unknown_until_a_test_and_a_webhook_test_really_sends(monkeypatch) -> None:
    sent = []

    async def _status(self, method, url, **kwargs) -> int:
        sent.append((method, kwargs.get("json")))
        return 503

    monkeypatch.setattr(http_destinations.WebhookDestination, "_status", _status)
    destination = create_destination(DestinationConfig(name="w", type=DestinationType.WEBHOOK, url="http://a.example"))

    assert not destination.is_healthy and destination.stats["last_error"] is None
    assert not await destination.health_check()
    assert sent[0][0] == "POST" and destination.stats["last_error"] == "HTTP 503"


@pytest.mark.parametrize("url", ["udp://169.254.169.254:514", "[fe80::1]:514", "tcp://100.100.100.200:514"])
async def test_syslog_refuses_link_local_and_metadata_addresses(url: str) -> None:
    destination = create_destination(DestinationConfig(name="s", type=DestinationType.SYSLOG, url=url))

    assert not await destination.send([ForwardedEntry.build("line", "info", "test", None)])
    assert "not allowed" in destination.stats["last_error"]


async def test_a_long_datagram_is_cut_and_a_newline_makes_no_second_record() -> None:
    received: list = []

    class _Receiver(asyncio.DatagramProtocol):
        def datagram_received(self, data, addr) -> None:
            received.append(data)

    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(_Receiver, local_addr=("127.0.0.1", 0))
    url = f"127.0.0.1:{transport.get_extra_info('sockname')[1]}"
    destination = create_destination(DestinationConfig(name="s", type=DestinationType.SYSLOG, url=url))
    try:
        entry = ForwardedEntry.build("first\n<1>forged " + "a " * 40000, "info", "test", None)
        assert await destination.send([entry])
        await eventually(lambda: received)
    finally:
        transport.close()

    assert len(received[0]) == 65507 and b"\n" not in received[0]


@pytest.mark.parametrize(
    ("url", "hidden"),
    [
        ("https://TOKEN123@logs.example/x", "TOKEN123"),
        ("https://logs.example/x?sig=abc123&key=def456#ghi789", "abc123 def456 ghi789"),
        ("https://user:pa/ss789@logs.example", "ss789"),
        ("user:pw123456@collector.example:514", "pw123456 user"),
        ("user:12/3@collector.example", "12/3 user"),
    ],
)
async def test_an_address_is_shown_without_any_part_that_can_be_a_token(url: str, hidden: str) -> None:
    assert not any(part in masked_destination_url(url) for part in hidden.split())


async def test_a_mask_sent_back_keeps_the_stored_value_and_an_edited_one_is_refused() -> None:
    secret = "x" * 12
    stored = DestinationConfig(
        name="s", type=DestinationType.SEQ, url=f"https://u:{secret}@a.example", password=secret, api_key=secret
    )
    shown = stored.to_dict_sanitized()

    kept = merged_destination(stored, {k: shown[k] for k in ("url", "password", "api_key")})

    assert (kept.url, kept.password, kept.api_key) == (stored.url, secret, secret)
    with pytest.raises(ValueError):
        merged_destination(stored, {"url": shown["url"].replace("a.example", "b.example")})
    with pytest.raises(ValueError):
        new_destination({"name": "n", "type": "seq", "password": REDACTED_PLACEHOLDER})


def _bulk_answering(monkeypatch, answer) -> list:
    """An Elasticsearch destination whose server answers 200 with ``answer``; returns what was posted."""
    posted: list = []

    class _Response:
        status = 200

        async def json(self, **_options):
            if isinstance(answer, Exception):
                raise answer
            return answer

    @contextlib.asynccontextmanager
    async def _request(self, method, url, **kwargs):
        posted.append(kwargs["data"])
        yield _Response()

    monkeypatch.setattr(http_destinations.ElasticsearchDestination, "_request", _request)
    return posted


@pytest.mark.parametrize(
    ("answer", "may_resend", "sent", "failed"),
    [
        ({"errors": False, "items": []}, False, 2, 0),
        ({"errors": True, "items": [{"index": {"status": 201}}, {"index": {"status": 400}}]}, False, 1, 1),
        ({"errors": True, "items": [{"index": {"status": 429}}, {"index": {"status": 429}}]}, True, 0, 0),
        (ValueError("not JSON"), False, 0, 2),
    ],
    ids=["all-taken", "one-refused", "all-refused", "unreadable"],
)
async def test_a_bulk_answer_counts_what_was_refused(monkeypatch, answer, may_resend, sent, failed) -> None:
    _bulk_answering(monkeypatch, answer)
    config = DestinationConfig(name="e", type=DestinationType.ELASTICSEARCH, url="http://search.example")
    destination = create_destination(config)

    done = await destination.send([ForwardedEntry.build(f"line {n}", "info", "test", None) for n in range(2)])

    assert done is not may_resend
    assert (destination.stats["sent_count"], destination.stats["failed_count"]) == (sent, failed)
