# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Pytest suite for VoiceRealtimeTelemetry.

Issue #7421 — covers:
- Metric counter increments on session start/end
- Cost calculation (each kind of token at its own rate, unknown when one has none; #16326)
- Cap-breach disconnect path (duration and cost)
- Redis persistence shape (keys and field presence)
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.helpers._voice_realtime_fakes import FakeRedis as _FakeRedis
from tests.helpers._voice_realtime_fakes import bare_telemetry as _bare_telemetry
from tests.helpers._voice_realtime_fakes import make_record as _make_record
from tests.helpers._voice_realtime_fakes import priced_realtime_model as _priced

# ── Helpers ──────────────────────────────────────────────────────────────────


def _fake_prom():
    """Return a MagicMock that mimics PrometheusMetricsManager._voice_realtime."""
    m = MagicMock()
    # All label calls return mock objects with .inc() / .observe()
    for attr in (
        "sessions_total",
        "sessions_active",
        "session_seconds_total",
        "session_duration",
        "audio_seconds_total",
        "tokens_total",
        "tool_calls_total",
        "tool_call_duration",
        "estimated_cost_usd",
        "cap_breaches_total",
    ):
        child = MagicMock()
        child.labels.return_value = child
        setattr(m, attr, child)
    return m


# ── Tests ─────────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _known_prices(monkeypatch):
    _priced(monkeypatch)


class TestCostCalculation:
    """Unit tests for estimate_cost over a session record (#16326)."""

    @staticmethod
    def _cost(**usage):
        from services.voice_realtime_cost import estimate_cost

        return estimate_cost(_make_record(**usage))

    def test_audio_tokens_are_priced_at_the_audio_rate_not_as_text(self):
        cost = self._cost(
            input_tokens=1_000_000,
            output_tokens=1_000_000,
            audio_input_tokens=1_000_000,
            audio_output_tokens=1_000_000,
        )
        assert cost == pytest.approx(32.0 + 64.0)

    def test_each_kind_is_priced_at_its_own_rate(self):
        cost = self._cost(
            input_tokens=1_000_000,
            audio_input_tokens=600_000,
            cached_input_tokens=300_000,
            cached_audio_tokens=100_000,
            output_tokens=500_000,
            audio_output_tokens=200_000,
        )
        # text in 200k, cached text 200k, fresh audio in 500k, cached audio 100k, text out 300k, audio out 200k
        assert cost == pytest.approx(0.2 * 4 + 0.2 * 0.4 + 0.5 * 32 + 0.1 * 0.4 + 0.3 * 16 + 0.2 * 64)

    def test_audio_without_an_audio_rate_is_unknown_not_the_text_rate(self, monkeypatch):
        _priced(monkeypatch, audio_input_per_1m=None)
        assert self._cost(input_tokens=10, audio_input_tokens=10) is None
        assert self._cost(input_tokens=10) == pytest.approx(40 / 1_000_000)  # no audio used: still known

    def test_cached_audio_without_its_own_rate_is_priced_at_the_full_audio_rate(self, monkeypatch):
        _priced(monkeypatch, audio_cache_read_per_1m=None)
        cost = self._cost(input_tokens=10, audio_input_tokens=10, cached_input_tokens=10, cached_audio_tokens=10)
        assert cost == pytest.approx(10 * 32 / 1_000_000)

    @pytest.mark.parametrize(
        "usage",
        [{"unsplit_tokens": 5, "input_tokens": 5}, {"audio_out_s": 3.0}, {"input_tokens": 1, "audio_input_tokens": 2}],
        ids=["no-split", "seconds-only", "does-not-add-up"],
    )
    def test_usage_that_cannot_be_split_is_unknown(self, usage):
        assert self._cost(**usage) is None

    def test_a_model_with_no_price_is_unknown_and_a_cold_store_too(self, monkeypatch):
        from llm_shared.pricing.sync_cache import PricingCacheCold

        monkeypatch.setattr("services.voice_realtime_cost.get_cached_price", lambda _model: None)
        assert self._cost(input_tokens=1) is None
        monkeypatch.setattr("services.voice_realtime_cost.get_cached_price", MagicMock(side_effect=PricingCacheCold))
        assert self._cost(input_tokens=1) is None

    def test_zero_cost_for_empty_record(self):
        assert self._cost() == 0.0


class TestRedisShape:
    """Verify persistence key format and round-trip serialisation."""

    @pytest.mark.asyncio
    async def test_save_and_load_round_trip(self):
        stored: dict[str, str] = {}

        async def fake_set(key, value, ex=None):
            stored[key] = value

        async def fake_get(key):
            return stored.get(key)

        fake_redis = AsyncMock()
        fake_redis.set = fake_set
        fake_redis.get = fake_get

        telemetry = _bare_telemetry(fake_redis)
        telemetry._prom._voice_realtime = _fake_prom()

        rec = _make_record(session_id="abc-123", user_id="u1")
        await telemetry._save_record(rec)

        assert "voice_realtime_session:abc-123" in stored
        loaded = await telemetry._load_record("abc-123")
        assert loaded is not None
        assert loaded.session_id == "abc-123"
        assert loaded.user_id == "u1"

    @pytest.mark.asyncio
    async def test_load_returns_none_for_missing_key(self):
        fake_redis = AsyncMock()
        fake_redis.get = AsyncMock(return_value=None)

        telemetry = _bare_telemetry(fake_redis)

        result = await telemetry._load_record("nonexistent")
        assert result is None


class TestMetricIncrements:
    """Verify Prometheus metric increments on session lifecycle calls."""

    def _make_telemetry(self, fake_redis, prom_mock):
        return _bare_telemetry(fake_redis, prom=prom_mock)

    @pytest.mark.asyncio
    async def test_session_start_increments_counter(self):
        stored: dict[str, str] = {}
        fake_redis = AsyncMock()
        fake_redis.set = AsyncMock(side_effect=lambda k, v, ex=None: stored.update({k: v}))
        fake_redis.get = AsyncMock(side_effect=lambda k: stored.get(k))

        prom = MagicMock()
        vr = _fake_prom()
        prom._voice_realtime = vr

        t = self._make_telemetry(fake_redis, prom)
        await t.session_start("s1", user_id="u1")

        vr.sessions_total.labels.assert_called_once_with(model="gpt-realtime-2")
        vr.sessions_total.inc.assert_called_once()
        vr.sessions_active.labels.assert_called_once_with(model="gpt-realtime-2")
        vr.sessions_active.inc.assert_called_once()

    @pytest.mark.asyncio
    async def test_session_end_emits_duration_counter(self):
        from services.voice_realtime_telemetry import DisconnectReason

        record = _make_record(
            session_id="s2",
            started_at=(datetime.now(timezone.utc) - timedelta(seconds=90)).isoformat(),
        )
        stored = {"voice_realtime_session:s2": json.dumps(record.to_dict())}

        fake_redis = _FakeRedis(stored)

        prom = MagicMock()
        vr = _fake_prom()
        prom._voice_realtime = vr

        t = self._make_telemetry(fake_redis, prom)
        result = await t.session_end("s2", reason=DisconnectReason.NORMAL)

        assert result is not None
        assert result.duration_s >= 90.0
        vr.session_seconds_total.labels.assert_called()
        vr.session_seconds_total.inc.assert_called()
        vr.session_duration.labels.assert_called()

    @pytest.mark.asyncio
    async def test_response_done_increments_tokens(self):
        record = _make_record(session_id="s3")
        stored = {"voice_realtime_session:s3": json.dumps(record.to_dict())}

        fake_redis = _FakeRedis(stored)

        prom = MagicMock()
        vr = _fake_prom()
        prom._voice_realtime = vr

        t = self._make_telemetry(fake_redis, prom)
        await t.record_response_done("s3", input_tokens=500, output_tokens=250)

        vr.tokens_total.labels.assert_any_call(type="input")
        vr.tokens_total.inc.assert_any_call(500)

        loaded = await t._load_record("s3")
        assert loaded.input_tokens == 500
        assert loaded.output_tokens == 250

    @pytest.mark.asyncio
    async def test_tool_call_increments_counter(self):
        record = _make_record(session_id="s4")
        stored = {"voice_realtime_session:s4": json.dumps(record.to_dict())}

        fake_redis = _FakeRedis(stored)

        prom = MagicMock()
        vr = _fake_prom()
        prom._voice_realtime = vr

        t = self._make_telemetry(fake_redis, prom)
        await t.record_tool_call("s4", tool="search", latency_s=0.3, outcome="success")

        # tool_calls_total incremented in record_tool_call
        vr.tool_calls_total.labels.assert_called_with(tool="search", outcome="success")


class TestCapBreachDisconnect:
    """Verify CapBreachError is raised on threshold breach."""

    def _make_telemetry_with_record(self, record, max_seconds=1800, max_cost=5.0):
        stored = {f"voice_realtime_session:{record.session_id}": json.dumps(record.to_dict())}
        fake_redis = AsyncMock()
        fake_redis.get = AsyncMock(side_effect=lambda k: stored.get(k))

        return _bare_telemetry(fake_redis, max_seconds=max_seconds, max_cost=max_cost)

    @pytest.mark.asyncio
    async def test_duration_cap_raises(self):
        from services.voice_realtime_telemetry import CapBreachError, DisconnectReason

        record = _make_record(
            session_id="cap1",
            started_at=(datetime.now(timezone.utc) - timedelta(seconds=1810)).isoformat(),
        )
        t = self._make_telemetry_with_record(record, max_seconds=1800)

        with pytest.raises(CapBreachError) as exc_info:
            await t.check_caps("cap1")

        assert exc_info.value.reason == DisconnectReason.DURATION_CAP
        assert "minute limit" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_cost_cap_raises(self):
        from services.voice_realtime_telemetry import CapBreachError, DisconnectReason

        record = _make_record(
            session_id="cap2",
            # 100k audio tokens out at $64/1M = $6.40, over the $5 cap
            output_tokens=100_000,
            audio_output_tokens=100_000,
        )
        t = self._make_telemetry_with_record(record, max_cost=5.0)

        with pytest.raises(CapBreachError) as exc_info:
            await t.check_caps("cap2")

        assert exc_info.value.reason == DisconnectReason.COST_CAP
        assert "cost limit" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_no_breach_within_limits(self):
        pass

        record = _make_record(
            session_id="cap3",
            started_at=(datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat(),
            output_tokens=100,
            audio_output_tokens=100,
        )
        t = self._make_telemetry_with_record(record, max_seconds=1800, max_cost=5.0)

        # Should not raise
        await t.check_caps("cap3")

    @pytest.mark.asyncio
    async def test_a_session_whose_cost_is_unknown_is_ended(self):
        from services.voice_realtime_telemetry import CapBreachError, DisconnectReason

        record = _make_record(session_id="cap4", input_tokens=5, unsplit_tokens=5, estimated_cost_usd=None)
        t = self._make_telemetry_with_record(record)

        with pytest.raises(CapBreachError) as exc_info:
            await t.check_caps("cap4")

        assert exc_info.value.reason == DisconnectReason.COST_UNKNOWN

    @staticmethod
    def _cold_price_list(monkeypatch, **read):
        """The real lookup over a list this process has not read yet; *read* configures the read."""
        from llm_shared.pricing import sync_cache

        monkeypatch.setattr(sync_cache, "_snapshot", None)
        monkeypatch.setattr("services.voice_realtime_cost.get_cached_price", sync_cache.get_cached_price)
        reader = AsyncMock(**read)
        monkeypatch.setattr("llm_shared.pricing.redis_store.PricingRedisStore.get_all_by_model", reader)
        return reader

    @pytest.mark.asyncio
    async def test_a_priced_session_is_not_ended_because_the_list_cannot_be_read(self, monkeypatch):
        from llm_shared.pricing.sources import ModelPricing
        from services.voice_realtime_telemetry import CapBreachError, DisconnectReason, RealtimeSessionRecord

        reader = self._cold_price_list(monkeypatch, side_effect=ConnectionError("down"))
        price = ModelPricing("openai", "gpt-realtime-2", 4.0, 16.0, audio_output_per_1m=64.0).to_dict()
        usage = {"output_tokens": 100_000, "audio_output_tokens": 100_000}  # $6.40 at the admitted price
        record = _make_record(session_id="cap5", price=price, **usage)
        assert RealtimeSessionRecord.from_dict(record.to_dict()).price == price  # another worker reads it
        t = self._make_telemetry_with_record(record)
        t._max_cost_usd = 10.0
        await t.check_caps("cap5")

        t._max_cost_usd = 5.0
        with pytest.raises(CapBreachError) as exc_info:
            await t.check_caps("cap5")
        assert exc_info.value.reason == DisconnectReason.COST_CAP
        reader.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_reply_that_was_not_measured_leaves_the_limit_on_what_was_and_the_total_unknown(self):
        from llm_shared.pricing.sources import ModelPricing
        from services.voice_realtime_telemetry import CapBreachError, DisconnectReason, _end_step

        price = ModelPricing("openai", "gpt-realtime-2", 4.0, 16.0, audio_output_per_1m=64.0).to_dict()
        usage = {"output_tokens": 100_000, "audio_output_tokens": 100_000, "unmeasured_replies": 1}
        record = _make_record(session_id="cap8", price=price, **usage)
        t = self._make_telemetry_with_record(record)
        t._max_cost_usd = 10.0
        await t.check_caps("cap8")
        t._max_cost_usd = 5.0
        with pytest.raises(CapBreachError) as exc_info:
            await t.check_caps("cap8")
        assert exc_info.value.reason == DisconnectReason.COST_CAP

        _end_step(DisconnectReason.NORMAL)(record)

        assert record.estimated_cost_usd is None

    @pytest.mark.asyncio
    async def test_a_session_with_no_price_at_all_ends_as_cost_unknown(self, monkeypatch):
        from services.voice_realtime_telemetry import CapBreachError, DisconnectReason

        self._cold_price_list(monkeypatch, return_value={})
        t = self._make_telemetry_with_record(_make_record(session_id="cap7", output_tokens=5, audio_output_tokens=5))
        with pytest.raises(CapBreachError) as exc_info:
            await t.check_caps("cap7")

        assert exc_info.value.reason == DisconnectReason.COST_UNKNOWN


class TestSessionTTL:
    """Verify _SESSION_TTL is read from env var with correct default."""

    def test_default_ttl_is_90_days(self):
        import services.voice_realtime_telemetry as mod

        assert mod._SESSION_TTL == 90 * 24 * 3600

    def test_env_var_overrides_ttl(self):
        import importlib
        import sys

        custom_days = 7  # 7 days
        custom_ttl = custom_days * 24 * 3600
        with patch.dict(os.environ, {"AUTOBOT_VOICE_REALTIME_SESSION_TTL_DAYS": str(custom_days)}):
            # Must reload ssot_config first, then voice_realtime_telemetry
            if "autobot_shared.ssot_config" in sys.modules:
                importlib.reload(sys.modules["autobot_shared.ssot_config"])
            import services.voice_realtime_telemetry as mod

            importlib.reload(mod)
            assert mod._SESSION_TTL == custom_ttl

        # Restore defaults
        if "autobot_shared.ssot_config" in sys.modules:
            importlib.reload(sys.modules["autobot_shared.ssot_config"])
        import services.voice_realtime_telemetry as mod

        importlib.reload(mod)

    @pytest.mark.asyncio
    async def test_save_record_passes_ttl_to_redis(self):
        from services.voice_realtime_telemetry import _SESSION_TTL

        captured: list[int] = []

        async def fake_set(key, value, ex=None):
            captured.append(ex)

        fake_redis = AsyncMock()
        fake_redis.set = fake_set

        t = _bare_telemetry(fake_redis)

        rec = _make_record(session_id="ttl-test")
        await t._save_record(rec)

        assert captured == [_SESSION_TTL]


class TestConsentChangesMidSession:
    """Active session state survives an opt-out/opt-in flip; consent only governs persistence (#9035)."""

    @staticmethod
    def _consent(monkeypatch, enabled):
        monkeypatch.setattr("services.voice_realtime_telemetry.get_telemetry_settings", lambda: {"enabled": enabled})

    @pytest.mark.asyncio
    async def test_a_session_started_opted_in_is_still_capped_after_an_opt_out(self, monkeypatch):
        from services.voice_realtime_telemetry import CapBreachError

        t = _bare_telemetry(AsyncMock(), max_seconds=1800)
        self._consent(monkeypatch, True)
        record = _make_record(
            session_id="flip1",
            started_at=(datetime.now(timezone.utc) - timedelta(seconds=1810)).isoformat(),
        )
        await t._save_record(record)
        self._consent(monkeypatch, False)
        with pytest.raises(CapBreachError):
            await t.check_caps("flip1")

    @pytest.mark.asyncio
    async def test_a_session_started_opted_out_can_still_end_after_an_opt_in(self, monkeypatch):
        t = _bare_telemetry(_FakeRedis())
        t._prom = MagicMock()
        self._consent(monkeypatch, False)
        await t._save_record(_make_record(session_id="flip2"))
        self._consent(monkeypatch, True)
        ended = await t.session_end("flip2")
        assert ended is not None and ended.ended_at
        assert "flip2" not in t._in_memory_sessions  # persisted to Redis, so memory lets go

    @pytest.mark.asyncio
    async def test_nothing_reaches_redis_while_opted_out(self, monkeypatch):
        redis = AsyncMock()
        t = _bare_telemetry(redis)
        self._consent(monkeypatch, False)
        await t._save_record(_make_record(session_id="off1"))
        redis.set.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_finished_record_is_released_when_redis_is_down(self, monkeypatch):
        t = _bare_telemetry(None)
        t._get_redis = AsyncMock(return_value=None)
        self._consent(monkeypatch, True)
        await t._save_record(_make_record(session_id="r1"))
        assert "r1" in t._in_memory_sessions
        await t._save_record(_make_record(session_id="r1", ended_at=datetime.now(timezone.utc).isoformat()))
        assert "r1" not in t._in_memory_sessions

    @pytest.mark.asyncio
    async def test_a_finished_record_is_released_when_telemetry_is_off(self, monkeypatch):
        t = _bare_telemetry(AsyncMock())
        self._consent(monkeypatch, False)
        await t._save_record(_make_record(session_id="r2"))
        await t._save_record(_make_record(session_id="r2", ended_at=datetime.now(timezone.utc).isoformat()))
        assert "r2" not in t._in_memory_sessions

    @pytest.mark.asyncio
    async def test_an_abandoned_session_older_than_the_max_age_is_evicted(self, monkeypatch):
        from services import voice_realtime_telemetry as module

        t = _bare_telemetry(AsyncMock())
        self._consent(monkeypatch, False)
        threshold = module.abandoned_session_max_age_s(t._max_seconds)
        old = (datetime.now(timezone.utc) - timedelta(seconds=threshold + 60)).isoformat()
        t._in_memory_sessions["gone"] = _make_record(session_id="gone", started_at=old)
        await t._save_record(_make_record(session_id="fresh"))
        assert "gone" not in t._in_memory_sessions
        assert "fresh" in t._in_memory_sessions

    @pytest.mark.asyncio
    async def test_a_session_younger_than_the_cap_is_not_evicted_when_cap_exceeds_the_age(self, monkeypatch):
        from services import voice_realtime_telemetry as module

        cap = module._ABANDONED_SESSION_MAX_AGE_S * 2
        t = _bare_telemetry(AsyncMock(), max_seconds=cap)
        self._consent(monkeypatch, False)
        assert module.abandoned_session_max_age_s(cap) > module._ABANDONED_SESSION_MAX_AGE_S
        started = datetime.now(timezone.utc) - timedelta(seconds=module._ABANDONED_SESSION_MAX_AGE_S + 60)
        t._in_memory_sessions["live"] = _make_record(session_id="live", started_at=started.isoformat())
        await t._save_record(_make_record(session_id="fresh"))
        assert "live" in t._in_memory_sessions
