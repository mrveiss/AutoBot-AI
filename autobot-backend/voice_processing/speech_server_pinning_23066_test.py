# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23066, #23314: a request to a speech server connects to the addresses that were checked.

The name is looked up once. A different second answer gets nothing, and the ``Host`` header and TLS keep the name.
"""

import asyncio
import ipaddress
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from autobot_shared import egress_allowlist, url_safety
from autobot_shared.http_client import get_http_client, reset_http_client_for_new_loop
from autobot_shared.http_egress_guard import EgressBlockedError
from voice_processing import speech_output_server, speech_server
from voice_processing.synthesis import openai_compatible, selection

_NAME = "speech.example"


def _answers(monkeypatch, *answers) -> AsyncMock:
    """The resolver gives each of *answers* in turn: a changed DNS answer."""
    lookup = AsyncMock(side_effect=[[ipaddress.ip_address(ip) for ip in answer] for answer in answers])
    monkeypatch.setattr(url_safety, "_resolve_addresses", lookup)
    return lookup


@pytest.mark.asyncio
async def test_the_connection_goes_to_the_address_that_was_checked(tmp_path, monkeypatch):
    seen = []

    async def handle(request):
        seen.append(request.headers["Host"])
        return web.Response(body=b"audio")

    egress_allowlist.register_internal_origin_source(speech_server._trusted_origins)  # another test may reset
    monkeypatch.setattr(speech_output_server, "_path", lambda: tmp_path / "speech_output_server.json")
    monkeypatch.setattr(selection, "_output_choice_path", lambda: tmp_path / "speech_output.json")
    selection.set_speech_output_choice("openai_compatible")
    reset_http_client_for_new_loop()
    app = web.Application()
    app.router.add_post("/v1/audio/speech", handle)
    async with TestServer(app, host="127.0.0.1") as listening:
        server = speech_output_server.clean_output_server(
            f"http://{_NAME}:{listening.port}", "model-a", ["ada"], "ada", ["en"]
        )
        speech_output_server.save_output_server(server)
        lookup = _answers(monkeypatch, ["127.0.0.1"], ["203.0.113.9"])

        audio = await openai_compatible._post(server, {"input": "words"}, None)

    await get_http_client().close()
    reset_http_client_for_new_loop()
    assert (audio, seen, lookup.await_count) == (b"audio", [f"{_NAME}:{listening.port}"], 1)


@pytest.mark.asyncio
async def test_https_keeps_the_name_for_the_header_and_the_certificate(monkeypatch):
    _answers(monkeypatch, ["8.8.8.8"])
    checked = await speech_server.checked_server(f"https://{_NAME}/api")
    attempt = AsyncMock()

    await speech_server.at_checked_addresses(checked, "/v1/audio/speech", {"Authorization": "a"}, attempt)

    url, arguments = attempt.await_args.args
    assert url == "https://8.8.8.8/api/v1/audio/speech"
    assert arguments == {"headers": {"Authorization": "a", "Host": _NAME}, "server_hostname": _NAME}


@pytest.mark.parametrize(
    "refused",
    [aiohttp.ClientConnectorError(MagicMock(), OSError(111, "refused")), aiohttp.ConnectionTimeoutError()],
    ids=["refused", "connect-timeout"],
)
@pytest.mark.asyncio
async def test_the_next_checked_address_is_tried_when_none_connected(monkeypatch, refused):
    _answers(monkeypatch, ["::1", "127.0.0.1"])
    checked = await speech_server.checked_server(f"http://{_NAME}:9")
    attempt = AsyncMock(side_effect=[refused, "answered"])

    assert await speech_server.at_checked_addresses(checked, "", {}, attempt) == "answered"
    assert [call.args[0] for call in attempt.await_args_list] == ["http://[::1]:9", "http://127.0.0.1:9"]


@pytest.mark.parametrize("answer", [[], ["8.8.8.8", "10.0.0.1"]], ids=["unresolved", "public-and-private"])
@pytest.mark.asyncio
async def test_an_https_name_without_public_addresses_alone_is_refused(monkeypatch, answer):
    _answers(monkeypatch, answer)

    with pytest.raises(EgressBlockedError):
        await speech_server.checked_server(f"https://{_NAME}")


@pytest.mark.parametrize("late", [asyncio.TimeoutError(), aiohttp.SocketTimeoutError()], ids=["total", "read"])
@pytest.mark.asyncio
async def test_no_other_address_is_asked_after_a_timeout_that_may_follow_the_body(monkeypatch, late):
    _answers(monkeypatch, ["::1", "127.0.0.1"])
    checked = await speech_server.checked_server(f"http://{_NAME}:9")
    attempt = AsyncMock(side_effect=late)

    with pytest.raises(asyncio.TimeoutError):
        await speech_server.at_checked_addresses(checked, "", {}, attempt)

    assert attempt.await_count == 1


@pytest.mark.parametrize("name", ["speech.internal", "speech.lan", "speech.local", "speech.corp", "speech.home"])
@pytest.mark.asyncio
async def test_a_private_kind_of_name_with_a_public_address_is_refused(monkeypatch, name):
    _answers(monkeypatch, ["8.8.8.8"])

    with pytest.raises(EgressBlockedError):
        await speech_server.checked_server(f"https://{name}")


@pytest.mark.asyncio
async def test_a_private_server_under_such_a_name_is_still_allowed(monkeypatch):
    _answers(monkeypatch, ["10.0.0.1"])

    checked = await speech_server.checked_server("http://speech.local:9")

    assert (checked.addresses, checked.private) == (("10.0.0.1",), True)
