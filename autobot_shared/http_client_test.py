# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Regression tests for HTTPClientManager.request error-log severity (#9767).

Genuine outbound-call failures must log at ERROR by default; only callers that
opt in (health probes) get the DEBUG downgrade.
"""

import asyncio
import logging
from contextlib import asynccontextmanager, contextmanager
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest

from autobot_shared.http_client import HTTPClientManager


async def _run_request(suppress: bool) -> None:
    client = HTTPClientManager()
    fake_session = AsyncMock()
    fake_session.request = AsyncMock(side_effect=ConnectionError("boom"))
    with (
        patch.object(client, "get_session", AsyncMock(return_value=fake_session)),
        patch.object(client, "_adjust_pool_size", AsyncMock(return_value=None)),
    ):
        with pytest.raises(ConnectionError):
            await client.request("GET", "http://unreachable", suppress_error_log=suppress)


def _failure_records(caplog, level):
    return [r for r in caplog.records if r.levelno == level and "HTTP request failed" in r.getMessage()]


@pytest.mark.asyncio
async def test_request_failure_logs_error_by_default(caplog):
    with caplog.at_level(logging.DEBUG, logger="autobot_shared.http_client_manager"):
        await _run_request(suppress=False)
    assert _failure_records(caplog, logging.ERROR), "default failure must log at ERROR"
    assert not _failure_records(caplog, logging.DEBUG)


@pytest.mark.asyncio
async def test_request_failure_suppressed_logs_debug(caplog):
    with caplog.at_level(logging.DEBUG, logger="autobot_shared.http_client_manager"):
        await _run_request(suppress=True)
    assert _failure_records(caplog, logging.DEBUG), "suppressed failure must log at DEBUG"
    assert not _failure_records(caplog, logging.ERROR)


@asynccontextmanager
async def _own_session():
    """A manager with the real session it makes for itself; the session it had before is put back."""
    client = HTTPClientManager()
    before = client._session, client._connector
    client._session = None
    try:
        with patch.object(client, "_adjust_pool_size", AsyncMock(return_value=None)):
            yield client
    finally:
        if client._session is not None:
            await client._session.close()
        client._session, client._connector = before


@pytest.mark.asyncio
@pytest.mark.parametrize("suppress", [False, True])
@pytest.mark.parametrize("failure", [asyncio.TimeoutError, ConnectionResetError])
async def test_a_failed_request_is_logged_by_its_host_and_never_by_its_address(caplog, suppress, failure):
    """#23989: a path or a query can hold a token, and the error may quote the address. The host is the client's own."""
    address = "https://user:hunter2@unreachable.example:8443/bot-hunter2/send?key=hunter2"  # pragma: allowlist secret
    with patch.object(aiohttp.TCPConnector, "connect", AsyncMock(side_effect=failure(address))):
        with caplog.at_level(logging.DEBUG, logger="autobot_shared.http_client_manager"):
            async with _own_session() as client:
                with pytest.raises((asyncio.TimeoutError, OSError, aiohttp.ClientError)):
                    await client.request("GET", address, suppress_error_log=suppress)
    (record,) = _failure_records(caplog, logging.DEBUG if suppress else logging.ERROR)
    assert record.getMessage().startswith("HTTP request failed: GET unreachable.example:8443: ")
    assert "hunter2" not in caplog.text


@pytest.mark.asyncio
async def test_a_failed_pool_adjustment_logs_its_class_and_not_its_text(caplog):
    client = HTTPClientManager()
    session = AsyncMock(request=AsyncMock(side_effect=ConnectionError("x")))
    with (
        patch.object(client, "get_session", AsyncMock(return_value=session)),
        patch.object(client, "_adjust_pool_size", AsyncMock(side_effect=RuntimeError("hunter2"))),
        pytest.raises(ConnectionError),
    ):
        await client.request("GET", "http://unreachable")
    assert "pool adjustment failed: RuntimeError" in caplog.text and "hunter2" not in caplog.text


# ---------------------------------------------------------------------------
# tracked_session() — raw get_session() users must defer pool recreation
# (#11656)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tracked_session_defers_pool_recreation_while_in_flight():
    """A tracked_session() request in flight must NOT have its session closed
    by a concurrent pool-recreation trigger; recreation must defer instead.
    """
    client = HTTPClientManager()
    fake_session = AsyncMock()
    fake_session.closed = False

    orig_session, orig_pending, orig_pool_size = (
        client._session,
        client._pending_pool_recreation,
        client._current_pool_size,
    )
    client._session = fake_session
    try:
        with (
            patch.object(client, "get_session", AsyncMock(return_value=fake_session)),
            patch.object(client, "_create_session", AsyncMock()) as mock_create,
        ):
            async with client.tracked_session() as session:
                assert session is fake_session
                assert client._active_requests == 1

                # Simulate a resize-driven recreation attempt while the
                # tracked raw-session request is still in flight.
                client._current_pool_size = 150
                await client._handle_pool_recreation()

                # Deferred: session must NOT have been closed/recreated,
                # and recreation must be marked pending instead.
                fake_session.close.assert_not_called()
                assert client._pending_pool_recreation is True
                mock_create.assert_not_called()

            # Once the tracked request completes, decrement_active() must
            # apply the deferred recreation.
            assert client._active_requests == 0
            assert client._pending_pool_recreation is False
            mock_create.assert_called_once()
    finally:
        client._session, client._pending_pool_recreation, client._current_pool_size = (
            orig_session,
            orig_pending,
            orig_pool_size,
        )


@pytest.fixture(autouse=True)
def _private_class_lock():
    """Each test gets its own class-level lock: one contended on this test's loop would break the next test's."""
    saved = HTTPClientManager._lock
    HTTPClientManager._lock = asyncio.Lock()
    try:
        yield
    finally:
        HTTPClientManager._lock = saved


@pytest.mark.asyncio
async def test_close_while_recreation_waits_on_the_lock_leaves_no_open_session():
    """#23031: close() holds the lock; a recreation and a get_session() queued behind it must not
    build a session after it finishes (nothing would ever close it)."""
    client = HTTPClientManager()
    parked, release = asyncio.Event(), asyncio.Event()

    async def _slow_close() -> None:
        fake_session.closed = True  # a session mid-close reports closed, so get_session() must queue on the lock
        parked.set()
        await release.wait()

    fake_session = AsyncMock()
    fake_session.closed = False
    fake_session.close = _slow_close
    saved = (client._session, client._closed, client._active_requests)
    client._session, client._closed, client._active_requests = fake_session, False, 0
    try:
        with patch.object(client, "_create_session", AsyncMock()) as mock_create:
            closer = asyncio.create_task(client.close())
            await parked.wait()  # close() holds the lock
            recreate = asyncio.create_task(client._handle_pool_recreation())
            getter = asyncio.create_task(client.get_session())
            await asyncio.sleep(0)  # both are queued on the lock
            release.set()
            await closer
            await recreate
            with pytest.raises(RuntimeError):
                await getter
            mock_create.assert_not_called()
            assert client._session is None
    finally:
        client._session, client._closed, client._active_requests = saved


@pytest.mark.asyncio
async def test_close_before_deferred_recreation_skips_it():
    """#23031: the deferred recreation in decrement_active() also stops once close() has run."""
    client = HTTPClientManager()
    fake_session = AsyncMock()
    fake_session.closed = False
    saved = (client._session, client._closed, client._active_requests, client._pending_pool_recreation)
    client._session, client._active_requests, client._pending_pool_recreation = fake_session, 1, True
    client._closed = True
    try:
        with patch.object(client, "_create_session", AsyncMock()) as mock_create:
            await client.decrement_active()
            mock_create.assert_not_called()
    finally:
        client._session, client._closed, client._active_requests, client._pending_pool_recreation = saved


@pytest.mark.asyncio
async def test_tracked_session_decrements_on_exception():
    """The active-request counter must be decremented even if the caller
    raises inside the `async with` block (exception-safety, #11656).
    """
    client = HTTPClientManager()
    fake_session = AsyncMock()
    fake_session.closed = False

    with patch.object(client, "get_session", AsyncMock(return_value=fake_session)):
        with pytest.raises(RuntimeError):
            async with client.tracked_session():
                assert client._active_requests == 1
                raise RuntimeError("boom")

        assert client._active_requests == 0


# ---------------------------------------------------------------------------
# _active_requests must return to baseline after every completed request
# (#12981)
# ---------------------------------------------------------------------------


class _FakeResponse:
    """Minimal ClientResponse stand-in supporting `async with` and json()."""

    def __init__(self, payload=None, status_exc=None):
        self._payload = {"ok": True} if payload is None else payload
        self._status_exc = status_exc
        self.released = False

    def raise_for_status(self):
        """Raise the configured status error, mirroring ClientResponse."""
        if self._status_exc is not None:
            raise self._status_exc

    async def json(self):
        """Return the canned JSON payload."""
        return self._payload

    async def __aenter__(self):
        """Enter the response context."""
        return self

    async def __aexit__(self, *_exc):
        """Mark the connection released on context exit."""
        self.released = True
        return False


@contextmanager
def _patched_client(request_result):
    """Yield the singleton client with its session/pool-adjust patched out.

    ``request_result`` is used as the mocked ``session.request`` side_effect
    when it is an exception, otherwise as its return_value.
    """
    client = HTTPClientManager()
    fake_session = AsyncMock()
    fake_session.closed = False
    if isinstance(request_result, BaseException):
        fake_session.request = AsyncMock(side_effect=request_result)
    else:
        fake_session.request = AsyncMock(return_value=request_result)
    with (
        patch.object(client, "get_session", AsyncMock(return_value=fake_session)),
        patch.object(client, "_adjust_pool_size", AsyncMock(return_value=None)),
    ):
        yield client


@pytest.mark.asyncio
async def test_get_json_returns_counter_to_baseline():
    """A successful get_json() must not leak an active-request slot (#12981)."""
    response = _FakeResponse({"value": 1})
    with _patched_client(response) as client:
        baseline = client._active_requests
        assert await client.get_json("http://svc/data") == {"value": 1}
        assert client._active_requests == baseline
        assert response.released is True


@pytest.mark.asyncio
async def test_post_json_returns_counter_to_baseline():
    """A successful post_json() must not leak an active-request slot (#12981)."""
    response = _FakeResponse({"created": True})
    with _patched_client(response) as client:
        baseline = client._active_requests
        assert await client.post_json("http://svc/submit", {"k": "v"}) == {"created": True}
        assert client._active_requests == baseline


@pytest.mark.asyncio
async def test_failing_request_returns_counter_to_baseline():
    """A transport failure must release the slot before propagating (#12981)."""
    with _patched_client(ConnectionError("boom")) as client:
        baseline = client._active_requests
        with pytest.raises(ConnectionError):
            await client.get_json("http://svc/down")
        assert client._active_requests == baseline


@pytest.mark.asyncio
async def test_raise_for_status_failure_returns_counter_to_baseline():
    """A non-2xx response consumed by get_json() must still release the slot."""
    response = _FakeResponse(status_exc=aiohttp.ClientResponseError(None, (), status=500))
    with _patched_client(response) as client:
        baseline = client._active_requests
        with pytest.raises(aiohttp.ClientResponseError):
            await client.get_json("http://svc/error")
        assert client._active_requests == baseline
        assert response.released is True


@pytest.mark.asyncio
async def test_sequential_requests_do_not_accumulate():
    """N sequential requests must leave the counter at baseline, not baseline+N.

    This is the regression the issue reports: the counter grew monotonically,
    permanently skewing pool utilisation and blocking deferred recreation.
    """
    with _patched_client(_FakeResponse()) as client:
        baseline = client._active_requests
        for _ in range(5):
            await client.get_json("http://svc/data")
        for _ in range(5):
            await client.post_json("http://svc/data", {"k": "v"})
        assert client._active_requests == baseline


@pytest.mark.asyncio
async def test_streaming_contract_unchanged_single_decrement():
    """request() still hands the caller an un-decremented slot (#680 contract).

    The raw-response path stays caller-owned: the slot is held until the
    caller calls decrement_active() exactly once, returning it to baseline.
    """
    with _patched_client(_FakeResponse()) as client:
        baseline = client._active_requests
        response = await client.request("GET", "http://svc/stream")
        try:
            # Still held: pool recreation is correctly deferred mid-stream.
            assert client._active_requests == baseline + 1
        finally:
            async with response:
                pass
            await client.decrement_active()
        assert client._active_requests == baseline


@pytest.mark.asyncio
async def test_tracked_request_decrements_on_caller_exception():
    """tracked_request() is exception-safe: the slot is released on raise."""
    with _patched_client(_FakeResponse()) as client:
        baseline = client._active_requests
        with pytest.raises(RuntimeError):
            async with client.tracked_request("GET", "http://svc/data"):
                assert client._active_requests == baseline + 1
                raise RuntimeError("boom")
        assert client._active_requests == baseline


@pytest.mark.asyncio
async def test_a_malformed_header_pair_still_releases_the_active_slot():
    """Header preparation sits inside the cleanup handler: a bad pair must not leak a slot (#21685)."""
    client = HTTPClientManager()
    fake_session = AsyncMock()
    with (
        patch.object(client, "get_session", AsyncMock(return_value=fake_session)),
        patch.object(client, "_adjust_pool_size", AsyncMock(return_value=None)),
        patch("autobot_shared.http_client_manager.get_trace_context", return_value={}),
    ):
        baseline = client._active_requests
        with pytest.raises(Exception):
            await client.request("GET", "http://svc/x", headers=[("X-Test",)], suppress_error_log=True)
        assert client._active_requests == baseline


@pytest.mark.asyncio
async def test_a_request_cancelled_by_a_deadline_leaves_the_active_counter_unchanged():
    """A cancellation is a BaseException: the slot taken for the request must still be released (#23307)."""
    client = HTTPClientManager()
    never = asyncio.Event()  # never set: the request is pending until the deadline cancels it

    async def pending_request(*_args, **_kwargs):
        await never.wait()

    fake_session = AsyncMock()
    fake_session.request = pending_request
    with (
        patch.object(client, "get_session", AsyncMock(return_value=fake_session)),
        patch.object(client, "_adjust_pool_size", AsyncMock(return_value=None)),
    ):
        baseline = client._active_requests
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.01):
                await client.request("GET", "http://svc/x", suppress_error_log=True)
        assert client._active_requests == baseline


@pytest.mark.asyncio
async def test_a_cancelled_request_releases_its_slot_even_while_the_counter_lock_is_held_elsewhere():
    """The cancel path must not await the lock: a second cancellation there would skip the release (#23307)."""
    client = HTTPClientManager()
    never = asyncio.Event()

    async def pending_request(*_args, **_kwargs):
        await client._counter_lock.acquire()  # another holder: any awaiting release would now block
        await never.wait()

    fake_session = AsyncMock()
    fake_session.request = pending_request
    with (
        patch.object(client, "get_session", AsyncMock(return_value=fake_session)),
        patch.object(client, "_adjust_pool_size", AsyncMock(return_value=None)),
    ):
        baseline = client._active_requests
        try:
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(0.01):
                    await client.request("GET", "http://svc/x", suppress_error_log=True)
            assert client._active_requests == baseline
        finally:
            client._counter_lock.release()


def test_trace_headers_keep_repeated_values_and_do_not_mutate_the_caller():
    from autobot_shared.http_client_manager import _with_trace_headers

    caller = [("Accept", "application/json"), ("Accept", "text/plain")]
    with patch("autobot_shared.http_client_manager.get_trace_context", return_value={"traceparent": "00-b-b-01"}):
        merged = _with_trace_headers(caller)
    assert merged.getall("Accept") == ["application/json", "text/plain"]
    assert merged["traceparent"] == "00-b-b-01"
    assert caller == [("Accept", "application/json"), ("Accept", "text/plain")]


def test_a_caller_traceparent_keeps_its_own_tracestate_as_a_unit():
    from autobot_shared.http_client_manager import _with_trace_headers

    active = {"traceparent": "00-bbbb-bb-01", "tracestate": "vendor=b"}
    with patch("autobot_shared.http_client_manager.get_trace_context", return_value=active):
        merged = _with_trace_headers({"traceparent": "00-aaaa-aa-01"})
        with_state = _with_trace_headers({"traceparent": "00-aaaa-aa-01", "tracestate": "vendor=a"})
        injected = _with_trace_headers({})
    assert merged["traceparent"] == "00-aaaa-aa-01" and "tracestate" not in merged  # B's state is not grafted onto A
    assert with_state["tracestate"] == "vendor=a"
    assert injected["traceparent"] == "00-bbbb-bb-01" and injected["tracestate"] == "vendor=b"


# ---------------------------------------------------------------------------
# #13625: opt-in egress guard
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url,allow_private,blocked",
    [
        ("https://10.0.0.5/api", False, True),
        ("https://10.0.0.5/api", True, False),
        ("https://192.168.1.10/api", True, False),
        # Hard blocks stay blocked with the opt-in on — if any of these flip,
        # the opt-in has become an SSRF bypass.
        ("http://127.0.0.1:8080/x", True, True),
        ("http://169.254.169.254/latest/meta-data/", True, True),
        ("https://93.184.216.34/", False, False),
    ],
)
async def test_egress_guard_permits_private_only_with_the_opt_in(url, allow_private, blocked):
    from autobot_shared.http_egress_guard import EgressBlockedError, _assert_egress_allowed

    if blocked:
        with pytest.raises(EgressBlockedError):
            await _assert_egress_allowed(url, allow_private=allow_private)
    else:
        await _assert_egress_allowed(url, allow_private=allow_private)


def test_guard_defaults_to_off_so_existing_callers_are_unaffected():
    """#13625: the guard must be opt-in.

    This client is shared by ~103 call sites, most of them internal
    service-to-service traffic that legitimately targets private addresses.
    A default-on guard would break that traffic the moment it merged.
    """
    import inspect

    from autobot_shared.http_client import HTTPClientManager

    sig = inspect.signature(HTTPClientManager.request)
    assert sig.parameters["guard_egress"].default is None, "guard_egress must default to no guarding"

    src = inspect.getsource(HTTPClientManager.request)
    assert "if guard_egress is not None:" in src, "guard call is not gated — every caller would be guarded"
