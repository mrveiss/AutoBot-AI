# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the LLM tracing observers actually send, and where they may send it (#19933)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from unittest.mock import MagicMock, patch

import pytest

from autobot_shared.fake_credentials import openai_api_key

KEY = openai_api_key(body="Zq7" * 14)
PRIVATE_TEXT = "quarterly payroll for ACME"


@dataclass
class Req:
    request_id: str = "r1"
    model_name: str = "m"
    messages: list = field(default_factory=lambda: [{"role": "user", "content": f"{PRIVATE_TEXT} api_key={KEY}"}])
    metadata: dict = field(default_factory=dict)
    llm_type: str = "general"


@dataclass
class Resp:
    request_id: str = "r1"
    content: str = f"{PRIVATE_TEXT} token {KEY}"
    usage: dict = field(default_factory=dict)
    finish_reason: str = "stop"
    provider: str = "p"
    error: str | None = None
    tool_calls: list = field(default_factory=list)


@pytest.fixture(autouse=True)
def _vaulted_langsmith_key(monkeypatch):
    """The observer resolves its key from the vault (#23412): hold a fake one for the tests that build it."""
    import services.provider_key_vault as vault_mod

    monkeypatch.setattr(vault_mod, "_vault_state", vault_mod.VAULT_REACHABLE, raising=False)
    monkeypatch.setitem(vault_mod._hydrated_keys, "LANGSMITH_API_KEY", "fake-vault-value")


def _sent(mock) -> str:
    return repr(mock.mock_calls)


def _langsmith():
    from llm_shared.observability.langsmith_observer import LangSmithObserver
    from llm_shared.observability.tracing_config import LangSmithTracingConfig

    client = MagicMock()
    with patch.dict("sys.modules", {"langsmith": MagicMock(Client=MagicMock(return_value=client))}):
        obs = LangSmithObserver(LangSmithTracingConfig(api_url="http://x"))
    return obs, client


def _langfuse():
    from llm_shared.observability.langfuse_observer import LangFuseObserver
    from llm_shared.observability.tracing_config import LangFuseTracingConfig

    client = MagicMock()
    with patch.dict("sys.modules", {"langfuse": MagicMock(Langfuse=MagicMock(return_value=client))}):
        obs = LangFuseObserver(LangFuseTracingConfig(host="http://x", public_key="p", secret_key="s"))
    return obs, client


def _drive(obs) -> None:
    asyncio.run(obs.on_request(Req(), {}))
    asyncio.run(obs.on_response(Resp(), 1.0, 0.0))


@pytest.mark.parametrize("factory", [_langsmith, _langfuse])
def test_default_sends_no_prompt_or_response_text(factory, monkeypatch):
    monkeypatch.delenv("AUTOBOT_LLM_TRACING_INCLUDE_CONTENT", raising=False)
    obs, client = factory()
    _drive(obs)
    sent = _sent(client) + _sent(client.generation.return_value) if factory is _langfuse else _sent(client)
    assert PRIVATE_TEXT not in sent and KEY not in sent
    assert "content omitted" in sent


@pytest.mark.parametrize("factory", [_langsmith, _langfuse])
def test_opt_in_sends_text_with_credentials_redacted(factory, monkeypatch):
    monkeypatch.setenv("AUTOBOT_LLM_TRACING_INCLUDE_CONTENT", "true")
    obs, client = factory()
    _drive(obs)
    sent = _sent(client) + _sent(client.generation.return_value) if factory is _langfuse else _sent(client)
    assert PRIVATE_TEXT in sent
    assert KEY not in sent


@pytest.mark.parametrize("factory", [_langsmith, _langfuse])
def test_error_text_is_not_sent_by_default(factory, monkeypatch):
    monkeypatch.delenv("AUTOBOT_LLM_TRACING_INCLUDE_CONTENT", raising=False)
    obs, client = factory()
    asyncio.run(obs.on_request(Req(), {}))
    asyncio.run(obs.on_error(RuntimeError(f"echoed {PRIVATE_TEXT}"), Req()))
    sent = _sent(client) + _sent(client.generation.return_value)
    assert PRIVATE_TEXT not in sent


LISTED = "http://lf.example:3000"


@pytest.fixture()
def listed(monkeypatch):
    monkeypatch.setenv("AUTOBOT_LLM_TRACING_ALLOWED_ORIGINS", LISTED + ", https://[::1]:3000, http://[fe80::1]:3000")
    monkeypatch.delenv("AUTOBOT_LLM_TRACING_ALLOW_EXTERNAL", raising=False)


def _allowed(url: str) -> bool:
    from llm_shared.observability.tracing_policy import destination_allowed

    return destination_allowed("langfuse", url)


class TestDestination:
    def test_external_refused_by_default(self, monkeypatch):
        monkeypatch.delenv("AUTOBOT_LLM_TRACING_ALLOW_EXTERNAL", raising=False)
        monkeypatch.delenv("AUTOBOT_LLM_TRACING_ALLOWED_ORIGINS", raising=False)
        assert _allowed("https://api.smith.langchain.com") is False

    def test_public_allowed_with_opt_in(self, monkeypatch):
        from llm_shared.observability import tracing_policy

        monkeypatch.setenv("AUTOBOT_LLM_TRACING_ALLOW_EXTERNAL", "true")
        with patch.object(tracing_policy, "is_public_url", return_value=True):
            assert _allowed("https://t.example.com") is True

    def test_non_public_refused_even_with_opt_in(self, monkeypatch):
        from llm_shared.observability import tracing_policy

        monkeypatch.setenv("AUTOBOT_LLM_TRACING_ALLOW_EXTERNAL", "true")
        with patch.object(tracing_policy, "is_public_url", return_value=False):
            assert _allowed("http://private.example:3000") is False

    def test_listed_private_origin_allowed_without_opt_in(self, listed):
        assert _allowed(LISTED + "/api") is True

    def test_ssot_service_origin_is_not_trusted(self, listed, monkeypatch):
        from autobot_shared import egress_allowlist

        monkeypatch.setattr(
            egress_allowlist, "static_internal_origins", lambda: frozenset({"http://llm.example:11434"})
        )
        assert _allowed("http://llm.example:11434") is False

    @pytest.mark.parametrize(
        "url",
        [
            "http://evil.example\\@lf.example:3000",  # backslash: clients send to evil.example
            "http://user:x@lf.example:3000",  # userinfo
            "http://lf.example.:3000",  # trailing dot is a different origin
            "http://lf.example:03000",  # zero-padded port
            "http://lf.example:3001",  # other port
            "https://lf.example:3000",  # other scheme
            "http://[fe80::1]:3000",  # listed but link-local: never allowed
            "http://169.254.169.254:80",  # metadata
        ],
    )
    def test_non_matching_shapes_are_refused(self, listed, url):
        assert _allowed(url) is False

    @pytest.mark.parametrize("url", ["HTTP://LF.Example:3000/x", "https://[::1]:3000/"])
    def test_case_and_ipv6_match_exactly(self, listed, url):
        assert _allowed(url) is True

    def test_log_never_carries_a_key(self, monkeypatch, caplog):
        monkeypatch.delenv("AUTOBOT_LLM_TRACING_ALLOW_EXTERNAL", raising=False)
        _allowed("https://user:" + "pw" + "-hidden@api.example.com/x?api_key=zzz")
        assert "pw-hidden" not in caplog.text and "zzz" not in caplog.text


class TestOutboundPolicy:
    def test_blocked_pii_sends_the_marker_and_does_not_raise(self, monkeypatch):
        from a2a.pii_pipeline import PIIBlocked, PIIType
        from llm_shared.observability import tracing_policy

        monkeypatch.setenv("AUTOBOT_LLM_TRACING_INCLUDE_CONTENT", "true")
        err = PIIBlocked([next(iter(PIIType))])
        with patch.object(tracing_policy, "scrub_outbound", side_effect=err):
            assert tracing_policy.trace_text("anything") == tracing_policy.CONTENT_OMITTED
            assert tracing_policy.trace_messages([{"content": "x"}]) == tracing_policy.CONTENT_OMITTED

    def test_content_goes_through_the_outbound_pipeline(self, monkeypatch):
        from llm_shared.observability import tracing_policy

        monkeypatch.setenv("AUTOBOT_LLM_TRACING_INCLUDE_CONTENT", "true")
        with patch.object(tracing_policy, "scrub_outbound") as scrub:
            scrub.return_value.text = "SCRUBBED"
            assert tracing_policy.trace_messages([{"role": "user", "content": "hi"}])[0]["content"] == "SCRUBBED"
            assert tracing_policy.trace_text("hi") == "SCRUBBED"

    @pytest.mark.parametrize("value", ["agent-7", "run_01:a.b"])
    def test_id_tokens_pass(self, value):
        from llm_shared.observability.tracing_policy import trace_ident

        assert trace_ident(value) == value

    @pytest.mark.parametrize("value", ["call me at home", "x" * 200, "a\nb", 7, None])
    def test_free_text_ids_are_dropped(self, value):
        from llm_shared.observability.tracing_policy import trace_ident

        assert trace_ident(value) is None

    @pytest.mark.parametrize("factory", [_langsmith, _langfuse])
    def test_free_text_run_id_is_not_sent(self, factory):
        obs, client = factory()
        req = Req(metadata={"agent_id": "free text pii", "run_id": "more free text"})
        asyncio.run(obs.on_request(req, {}))
        assert "free text" not in _sent(client) + _sent(client.generation.return_value)


class TestOtelErrorText:
    def test_error_text_is_withheld_from_span_status_and_event(self, monkeypatch):
        from llm_shared.observability import otel_observer

        monkeypatch.delenv("AUTOBOT_LLM_TRACING_INCLUDE_CONTENT", raising=False)
        span = MagicMock()
        tracer = MagicMock()
        tracer.start_as_current_span.return_value.__enter__.return_value = span
        with patch.object(otel_observer, "_tracer", tracer):
            asyncio.run(otel_observer.OTELObserver().on_error(RuntimeError(f"echoed {PRIVATE_TEXT}"), Req()))
        assert PRIVATE_TEXT not in repr(span.mock_calls)
        span.record_exception.assert_not_called()


class TestGuardedSendTime:
    """#20144: the egress policy applies at send time, redirect hops included (no network)."""

    ALLOWED = "http://lf.example:3000"
    ELSEWHERE = "http://elsewhere.example/steal"

    @staticmethod
    def _session(redirects: dict[str, str]):
        import io

        import requests

        from llm_shared.observability.guarded_session import GuardedTracingSession

        seen: list[str] = []

        class Adapter(requests.adapters.BaseAdapter):
            def send(self, request, **kwargs):
                seen.append(request.url)
                resp = requests.Response()
                resp.url, resp.request, resp._content = request.url, request, b""
                resp.raw = io.BytesIO(b"")
                target = redirects.get(request.url)
                resp.status_code = 302 if target else 200
                if target:
                    resp.headers["Location"] = target
                return resp

            def close(self):
                pass

        session = GuardedTracingSession()
        session.mount("http://", Adapter())
        return session, seen

    @pytest.fixture(autouse=True)
    def _policy(self, monkeypatch):
        from autobot_shared import egress_allowlist as al

        # Own the global origin state: no providers registered means the cache counts as warm, whatever ran before.
        al.reset_internal_origin_state()
        monkeypatch.setenv("AUTOBOT_LLM_TRACING_ALLOWED_ORIGINS", self.ALLOWED)
        monkeypatch.delenv("AUTOBOT_LLM_TRACING_ALLOW_EXTERNAL", raising=False)
        yield
        al.reset_internal_origin_state()

    def test_a_listed_host_still_receives_traces(self):
        session, seen = self._session({})
        assert session.post(f"{self.ALLOWED}/api/runs", data=b"{}").status_code == 200
        assert seen == [f"{self.ALLOWED}/api/runs"]

    def test_a_redirect_from_a_listed_host_to_an_unlisted_host_is_blocked(self):
        from llm_shared.observability.guarded_session import TracingEgressBlocked

        first = f"{self.ALLOWED}/api/runs"
        session, seen = self._session({first: self.ELSEWHERE})
        with pytest.raises(TracingEgressBlocked):
            session.post(first, data=b"{}")
        assert seen == [first]  # the second hop never reached the transport

    def test_a_redirect_to_another_listed_origin_is_followed(self, monkeypatch):
        other = "http://lf2.example:3000"
        monkeypatch.setenv("AUTOBOT_LLM_TRACING_ALLOWED_ORIGINS", f"{self.ALLOWED},{other}")
        first = f"{self.ALLOWED}/a"
        session, seen = self._session({first: f"{other}/b"})
        assert session.get(first).status_code == 200
        assert seen == [first, f"{other}/b"]

    def test_the_destination_is_resolved_again_on_every_send(self, monkeypatch):
        from llm_shared.observability.guarded_session import TracingEgressBlocked

        monkeypatch.setenv("AUTOBOT_LLM_TRACING_ALLOW_EXTERNAL", "true")
        session, seen = self._session({})
        url = "http://public.example/api"
        with patch("llm_shared.observability.tracing_policy.is_public_url", side_effect=[True, False]):
            assert session.get(url).status_code == 200
            with pytest.raises(TracingEgressBlocked):
                session.get(url)  # same name, now resolves to a non-public address
        assert seen == [url]

    def test_an_unlisted_registered_provider_origin_is_refused_even_when_public(self, monkeypatch):
        from llm_shared.observability.guarded_session import TracingEgressBlocked

        monkeypatch.setenv("AUTOBOT_LLM_TRACING_ALLOW_EXTERNAL", "true")
        session, seen = self._session({})
        with (
            patch("llm_shared.observability.tracing_policy.is_public_url", return_value=True),
            patch(
                "llm_shared.observability.tracing_policy.internal_origins_snapshot_if_complete",
                return_value=frozenset({"http://slm.example:8095"}),
            ),
        ):
            with pytest.raises(TracingEgressBlocked):
                session.get("http://slm.example:8095/x")
        assert seen == []

    def test_a_cold_origin_cache_does_not_admit_an_unlisted_public_origin(self, monkeypatch):
        from unittest.mock import AsyncMock

        from autobot_shared import egress_allowlist as al
        from llm_shared.observability.guarded_session import TracingEgressBlocked

        monkeypatch.setenv("AUTOBOT_LLM_TRACING_ALLOW_EXTERNAL", "true")
        al.reset_internal_origin_state()
        al.register_internal_origin_provider(AsyncMock(return_value=["http://slm.example:8095"]))
        session, seen = self._session({})
        try:
            with patch("llm_shared.observability.tracing_policy.is_public_url", return_value=True):
                with pytest.raises(TracingEgressBlocked):
                    session.get("http://slm.example:8095/x")
        finally:
            al.reset_internal_origin_state()
        assert seen == []

    def test_a_provider_lost_in_the_last_refresh_does_not_admit_an_unlisted_public_origin(self, monkeypatch):
        import asyncio
        from unittest.mock import AsyncMock

        from autobot_shared import egress_allowlist as al
        from llm_shared.observability.guarded_session import TracingEgressBlocked

        monkeypatch.setenv("AUTOBOT_LLM_TRACING_ALLOW_EXTERNAL", "true")
        al.register_internal_origin_provider(AsyncMock(side_effect=RuntimeError("down")))
        asyncio.run(al.internal_origins())  # cache is now set, but partial
        session, seen = self._session({})
        with patch("llm_shared.observability.tracing_policy.is_public_url", return_value=True):
            with pytest.raises(TracingEgressBlocked):
                session.get("http://slm.example:8095/x")
        assert seen == []

    def test_the_langsmith_client_is_given_the_guarded_session(self):
        from llm_shared.observability.guarded_session import GuardedTracingSession
        from llm_shared.observability.langsmith_observer import LangSmithObserver
        from llm_shared.observability.tracing_config import LangSmithTracingConfig

        client_cls = MagicMock()
        with patch.dict("sys.modules", {"langsmith": MagicMock(Client=client_cls)}):
            LangSmithObserver(LangSmithTracingConfig(api_url="http://x"))
        assert isinstance(client_cls.call_args.kwargs["session"], GuardedTracingSession)
