# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Quota, rate-limit-default and key-resolution behaviour of the threat-intel clients (#22614).

Covers: non-zero provider rate-limit defaults, a zero limit refused instead of waited on,
VirusTotal daily and monthly quota exhaustion (no outbound call, surfaced on the status
result), and a vault key applying without a restart.
"""

import asyncio
import calendar
import time
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import secrets as secrets_module
from api import secrets_system_vault
from autobot_shared.network_constants import NetworkConstants
from autobot_shared.ssot_config import MiscConfig
from security import threat_intel_quota as quota
from security.threat_intelligence import ThreatIntelligenceService, URLVoidClient, VirusTotalClient
from services import provider_key_vault

_REDIS = "security.threat_intel_quota.get_async_redis_client"
_LIMITS = {quota.VIRUSTOTAL: {"day": 2, "month": 3}}


class FakeCounterRedis:
    """Minimal counter store: incr / decr / expire / get."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    async def incr(self, key):
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def decr(self, key):
        self.counts[key] -= 1
        return self.counts[key]

    async def expire(self, key, seconds):
        return True

    async def get(self, key):
        return self.counts.get(key)


@pytest.fixture
def redis():
    fake = FakeCounterRedis()
    with patch(_REDIS, new=AsyncMock(return_value=fake)), patch.dict(quota._QUOTAS, _LIMITS, clear=True):
        yield fake


class TestRateLimitDefaults:
    def test_free_tier_defaults_are_non_zero(self):
        assert MiscConfig.model_fields["virustotal_rate_limit"].default == 4
        assert MiscConfig.model_fields["urlvoid_rate_limit"].default == 10

    def test_quota_defaults_are_the_public_api_limits(self):
        """The declared defaults, read from the env registry: independent of any value set in this process's env."""
        from autobot_shared.env_registry import REGISTRY

        assert REGISTRY["AUTOBOT_VIRUSTOTAL_DAILY_QUOTA"].default == 500
        assert REGISTRY["AUTOBOT_VIRUSTOTAL_MONTHLY_QUOTA"].default == 15500

    @pytest.mark.asyncio
    @pytest.mark.parametrize("client_cls", [VirusTotalClient, URLVoidClient])
    async def test_zero_limit_is_an_error_result_not_a_wait(self, client_cls):
        client = client_cls(api_key="k", rate_limit=0)
        client._http_client = MagicMock()
        result = (
            await client.check_url("https://x.test")
            if client_cls is VirusTotalClient
            else (await client.check_domain("https://x.test"))
        )
        assert result["success"] is False
        assert result["limit_reason"] == "rate_limit_misconfigured"
        client._http_client.tracked_request.assert_not_called()


class TestSlotAcquisitionOrder:
    @pytest.mark.asyncio
    async def test_a_non_positive_minute_limit_spends_no_quota(self, redis):
        limiter = MagicMock(acquire_window=AsyncMock(return_value=True))
        for _ in range(3):
            blocked = await quota.acquire_provider_slot(limiter, "k", quota.VIRUSTOTAL, 0)
            assert blocked["limit_reason"] == "rate_limit_misconfigured"
        assert redis.counts == {}
        limiter.acquire_window.assert_not_called()

    @staticmethod
    def _limiter_that_advances(clock: list, to: float) -> MagicMock:
        """A limiter whose wait moves the (patched) UTC clock to *to*, so the real counter keys roll over."""

        async def wait(*_a, **_k) -> bool:
            clock[0] = to
            return True

        return MagicMock(acquire_window=AsyncMock(side_effect=wait))

    @staticmethod
    def _at(clock: list):
        real = time.gmtime
        return patch.object(quota.time, "gmtime", side_effect=lambda *_a: real(clock[0]))

    @pytest.mark.asyncio
    async def test_a_midnight_crossing_spends_a_daily_unit_and_no_second_monthly_unit(self, redis):
        clock = [calendar.timegm((2026, 12, 10, 23, 59, 50))]
        limiter = self._limiter_that_advances(clock, calendar.timegm((2026, 12, 11, 0, 0, 10)))
        with self._at(clock):
            assert await quota.acquire_provider_slot(limiter, "k", quota.VIRUSTOTAL, 4) is None
        assert {k: v for k, v in redis.counts.items() if ":day:" in k} == {
            "threat_intel:quota:virustotal:day:20261210": 1,
            "threat_intel:quota:virustotal:day:20261211": 1,
        }
        assert redis.counts["threat_intel:quota:virustotal:month:202612"] == 1  # one monthly unit, not two

    @pytest.mark.asyncio
    async def test_a_month_crossing_spends_one_unit_in_each_month(self, redis):
        clock = [calendar.timegm((2026, 12, 31, 23, 59, 50))]
        limiter = self._limiter_that_advances(clock, calendar.timegm((2027, 1, 1, 0, 0, 10)))
        with self._at(clock):
            assert await quota.acquire_provider_slot(limiter, "k", quota.VIRUSTOTAL, 4) is None
        assert redis.counts["threat_intel:quota:virustotal:month:202612"] == 1
        assert redis.counts["threat_intel:quota:virustotal:month:202701"] == 1

    @pytest.mark.asyncio
    async def test_a_crossing_into_an_exhausted_period_blocks_the_call(self, redis):
        clock = [calendar.timegm((2026, 12, 10, 23, 59, 50))]
        limiter = self._limiter_that_advances(clock, calendar.timegm((2026, 12, 11, 0, 0, 10)))
        redis.counts["threat_intel:quota:virustotal:day:20261211"] = 2  # the new day is already used up
        with self._at(clock):
            blocked = await quota.acquire_provider_slot(limiter, "k", quota.VIRUSTOTAL, 4)
        assert blocked["limit_reason"] == "quota_exhausted"

    @pytest.mark.asyncio
    async def test_a_refused_crossing_refunds_the_first_reservation_in_every_period(self, redis):
        clock = [calendar.timegm((2026, 12, 10, 23, 59, 50))]
        limiter = self._limiter_that_advances(clock, calendar.timegm((2026, 12, 11, 0, 0, 10)))
        redis.counts["threat_intel:quota:virustotal:day:20261211"] = 2  # the new day is already used up
        with self._at(clock):
            blocked = await quota.acquire_provider_slot(limiter, "k", quota.VIRUSTOTAL, 4)
        assert blocked["limit_reason"] == "quota_exhausted"
        assert redis.counts["threat_intel:quota:virustotal:month:202612"] == 0  # the monthly unit is returned
        assert redis.counts["threat_intel:quota:virustotal:day:20261210"] == 0
        assert redis.counts["threat_intel:quota:virustotal:day:20261211"] == 2  # only the other client's units

    @pytest.mark.asyncio
    async def test_a_granted_crossing_keeps_its_first_reservation(self, redis):
        clock = [calendar.timegm((2026, 12, 10, 23, 59, 50))]
        limiter = self._limiter_that_advances(clock, calendar.timegm((2026, 12, 11, 0, 0, 10)))
        with self._at(clock):
            assert await quota.acquire_provider_slot(limiter, "k", quota.VIRUSTOTAL, 4) is None
        assert redis.counts["threat_intel:quota:virustotal:day:20261210"] == 1
        assert redis.counts["threat_intel:quota:virustotal:month:202612"] == 1

    @pytest.mark.asyncio
    async def test_no_crossing_spends_exactly_one_unit(self, redis):
        limiter = MagicMock(acquire_window=AsyncMock(return_value=True))
        assert await quota.acquire_provider_slot(limiter, "k", quota.VIRUSTOTAL, 4) is None
        assert redis.counts[quota._counter_key(quota.VIRUSTOTAL, "day")] == 1


class TestQuotaExhaustion:
    @pytest.mark.asyncio
    async def test_daily_quota_exhausted_refunds_and_reports(self, redis):
        assert await quota.consume_quota(quota.VIRUSTOTAL) is None
        assert await quota.consume_quota(quota.VIRUSTOTAL) is None
        assert await quota.consume_quota(quota.VIRUSTOTAL) == "day"
        assert redis.counts[quota._counter_key(quota.VIRUSTOTAL, "day")] == 2

    @pytest.mark.asyncio
    async def test_monthly_quota_exhausted(self, redis):
        redis.counts[quota._counter_key(quota.VIRUSTOTAL, "month")] = 3
        assert await quota.consume_quota(quota.VIRUSTOTAL) == "month"
        assert redis.counts[quota._counter_key(quota.VIRUSTOTAL, "day")] == 0

    @pytest.mark.asyncio
    async def test_exhausted_quota_makes_no_outbound_call(self, redis):
        redis.counts[quota._counter_key(quota.VIRUSTOTAL, "day")] = 2
        client = VirusTotalClient(api_key="k", rate_limit=4)
        client._rate_limiter.acquire_window = AsyncMock(return_value=True)
        client._http_client = MagicMock()
        result = await client.check_url("https://x.test")
        assert result["success"] is False
        assert result["limit_reason"] == "quota_exhausted"
        assert "daily quota exhausted" in result["error"]
        client._http_client.tracked_request.assert_not_called()

    @pytest.mark.asyncio
    async def test_status_surfaces_exhaustion_and_limits(self, redis):
        redis.counts[quota._counter_key(quota.VIRUSTOTAL, "day")] = 2
        service = ThreatIntelligenceService(virustotal_api_key="k", urlvoid_api_key="")
        for c in service.clients.values():
            c._rate_limiter.get_remaining_in_window = AsyncMock(return_value=1)
        status = await service.get_service_status()
        assert status["virustotal"]["quota"]["exhausted"] is True
        assert status["virustotal"]["quota"]["day"] == {"limit": 2, "used": 2, "exhausted": True}
        assert status["virustotal"]["requests_per_minute"] == service.clients["virustotal"]._rate_limit
        assert status["urlvoid"]["quota"] is None

    @pytest.mark.asyncio
    async def test_unreadable_counter_is_reported_not_zero(self):
        with patch(_REDIS, new=AsyncMock(return_value=None)), patch.dict(quota._QUOTAS, _LIMITS, clear=True):
            status = await quota.quota_status(quota.VIRUSTOTAL)
        assert status["day"]["used"] is None
        assert status["exhausted"] is False


class TestKeyResolvesWithoutRestart:
    def test_key_saved_after_construction_is_used(self):
        with patch("security.threat_intel_quota.resolve_provider_key", return_value=""):
            client = VirusTotalClient()
            assert client.is_configured is False
        with patch("security.threat_intel_quota.resolve_provider_key", return_value="vault-key"):
            assert client.is_configured is True
            assert client._api_key == "vault-key"  # pragma: allowlist secret

    def test_explicit_key_wins(self):
        with patch("security.threat_intel_quota.resolve_provider_key", return_value="vault-key"):
            assert URLVoidClient(api_key="given")._api_key == "given"  # pragma: allowlist secret


_ADMIN = uuid.uuid4()
_PROVIDER_KEYS = [("VIRUSTOTAL_API_KEY", VirusTotalClient), ("URLVOID_API_KEY", URLVoidClient)]


class _NamedVault:
    """In-memory SYSTEM vault keyed by id; records names and values separately so tests assert by name."""

    def __init__(self) -> None:
        self.rows: dict[uuid.UUID, dict] = {}

    def _row(self, sid):
        r = self.rows[sid]
        return SimpleNamespace(id=sid, name=r["name"], type="api_key", owner_vault="system", version=r["version"])

    async def create(self, session, *, user_id, permissions, owner_vault, name, secret_type, plaintext):
        sid = uuid.uuid4()
        self.rows[sid] = {"name": name, "value": plaintext, "version": 1}
        return SimpleNamespace(already_existed=False, **vars(self._row(sid)))

    async def rotate(self, session, *, user_id, permissions, secret_id, new_plaintext):
        self.rows[secret_id].update(value=new_plaintext, version=self.rows[secret_id]["version"] + 1)
        return self._row(secret_id)


@pytest.fixture
def secrets_api(monkeypatch):
    """The real /api/secrets router over an in-memory vault; the audit emitter is a recorder."""
    vault = _NamedVault()

    async def _one_session():
        yield MagicMock(commit=AsyncMock(), execute=AsyncMock(), rollback=AsyncMock())

    audit = AsyncMock()
    monkeypatch.setattr(secrets_module, "audit_secret_op", audit)
    monkeypatch.setattr(secrets_module, "audit_record", MagicMock())
    monkeypatch.setattr(secrets_module, "check_rate_limit", AsyncMock())
    legacy = MagicMock(update_secret=MagicMock(return_value=None))
    monkeypatch.setattr(secrets_module, "get_secrets_manager", lambda: legacy)
    user = {"user_id": str(_ADMIN)}
    monkeypatch.setattr(
        secrets_module, "get_auth_middleware", lambda: SimpleNamespace(get_user_from_request=lambda _r: user)
    )
    monkeypatch.setattr(secrets_system_vault, "_coordinator_or_none", lambda: vault)
    monkeypatch.setattr(secrets_system_vault, "_principal", AsyncMock(return_value=(_ADMIN, set())))
    monkeypatch.setattr(secrets_system_vault, "_is_system_secret", AsyncMock(side_effect=lambda s, i: i in vault.rows))
    monkeypatch.setattr("llc.deps.get_session", _one_session)
    monkeypatch.setattr("api.envelope_secrets.get_coordinator", lambda: vault)
    app = FastAPI()
    app.include_router(secrets_module.router, prefix="/api/secrets")
    app.dependency_overrides[secrets_module.check_admin_permission] = lambda: True
    with (
        patch.object(quota, "_ssot", SimpleNamespace(virustotal_api_key="", urlvoid_api_key="")),  # no SSOT fallback
        patch.dict(provider_key_vault._hydrated_keys, {}, clear=True),
        patch.object(provider_key_vault, "_vault_state", provider_key_vault.VAULT_REACHABLE),
    ):
        yield TestClient(app, raise_server_exceptions=False), vault, audit


class TestRotationReachesTheClients:
    """Store through the /secrets route, rotate, and the clients read the rotated value (#22614)."""

    @pytest.mark.parametrize("name, client_cls", _PROVIDER_KEYS)
    def test_stored_then_rotated_key_is_what_the_client_resolves(self, secrets_api, name, client_cls):
        api, vault, _audit = secrets_api
        client = client_cls()
        assert client.is_configured is False

        created = api.post(
            "/api/secrets/",
            json={"name": name, "type": "api_key", "scope": "general", "value": "first-v", "visibility": "system"},
        )
        assert created.status_code == 201
        assert [r["name"] for r in vault.rows.values()] == [name]  # landed in the vault, asserted by name
        assert client._api_key == "first-v"  # pragma: allowlist secret

        rotated = api.put(f"/api/secrets/{created.json()['secret']['id']}", json={"value": "second-v"})
        assert rotated.status_code == 200
        assert client._api_key == "second-v"  # pragma: allowlist secret

    def test_audit_events_name_the_key_and_never_carry_the_value(self, secrets_api):
        api, _vault, audit = secrets_api
        created = api.post(
            "/api/secrets/",
            json={
                "name": "VIRUSTOTAL_API_KEY",
                "type": "api_key",
                "scope": "general",
                "value": "first-v",
                "visibility": "system",
            },
        )
        api.put(f"/api/secrets/{created.json()['secret']['id']}", json={"value": "second-v"})

        calls = audit.await_args_list
        ops = [(c.args[0], c.kwargs.get("name"), c.kwargs.get("phase")) for c in calls]
        assert ("CREATE", "VIRUSTOTAL_API_KEY", None) in ops
        assert ("UPDATE", "VIRUSTOTAL_API_KEY", "completed") in ops
        assert not any(
            v in repr(c) for c in calls for v in ("first-v", "second-v")
        )  # neither value appears in any audit call


class TestUnavailableVaultAndKeyRedaction:
    """#22614 review: an unreadable vault is "not configured", a quota miss burns no minute slot, no key in logs."""

    @pytest.mark.parametrize("client_cls", [VirusTotalClient, URLVoidClient])
    @pytest.mark.asyncio
    async def test_unavailable_vault_reads_as_not_configured(self, client_cls, caplog):
        unavailable = provider_key_vault.VaultKeyUnavailableError("VIRUSTOTAL_API_KEY")
        with patch("security.threat_intel_quota.resolve_provider_key", side_effect=unavailable):
            client = client_cls()
            assert client.is_configured is False
            result = await (client.check_url if client_cls is VirusTotalClient else client.check_domain)(
                "https://x.test"
            )
        assert result["success"] is False
        assert "key unavailable from the vault" in caplog.text

    @pytest.mark.asyncio
    async def test_exhausted_quota_does_not_take_a_minute_slot(self, redis):
        redis.counts[quota._counter_key(quota.VIRUSTOTAL, "day")] = 2
        limiter = MagicMock(acquire_window=AsyncMock(return_value=True))
        blocked = await quota.acquire_provider_slot(limiter, "k", quota.VIRUSTOTAL, 4)
        assert blocked["limit_reason"] == "quota_exhausted"
        limiter.acquire_window.assert_not_called()

    @pytest.mark.asyncio
    async def test_urlvoid_failure_never_logs_the_key(self, redis, caplog):
        secret = "UV-KEY-SHOULD-NOT-LEAK"  # pragma: allowlist secret
        client = URLVoidClient(api_key=secret)
        client._rate_limiter.acquire_window = AsyncMock(return_value=True)
        client._http_client = MagicMock()
        client._http_client.tracked_request = MagicMock(
            side_effect=RuntimeError(f"cannot reach {NetworkConstants.APIVOID_DOMAIN_REPUTATION_URL}/{secret}/host/x/")
        )
        result = await client.check_domain("https://x.test")
        assert result["success"] is False
        assert secret not in caplog.text and secret not in repr(result)
        assert "RuntimeError" in caplog.text


class TestReservationLedger:
    """#22614: the caller's ledger holds exactly what was reserved, and a unit is returned at most once."""

    @pytest.mark.asyncio
    async def test_a_cancelled_wait_returns_the_reserved_units(self, redis):
        limiter = MagicMock(acquire_window=AsyncMock(side_effect=asyncio.CancelledError))
        held: dict = {}
        with pytest.raises(asyncio.CancelledError):
            await quota.acquire_provider_slot(limiter, "k", quota.VIRUSTOTAL, 4, held)
        assert all(count == 0 for count in redis.counts.values()) and held == {}

    @pytest.mark.asyncio
    async def test_a_granted_slot_reports_the_keys_it_incremented(self, redis):
        limiter = MagicMock(acquire_window=AsyncMock(return_value=True))
        held: dict = {}
        assert await quota.acquire_provider_slot(limiter, "k", quota.VIRUSTOTAL, 4, held) is None
        assert set(held.values()) == set(redis.counts)

    @pytest.mark.asyncio
    async def test_a_fail_open_acquisition_holds_nothing_so_a_refund_cannot_go_negative(self):
        limiter = MagicMock(acquire_window=AsyncMock(return_value=True))
        held: dict = {}
        with patch(_REDIS, new=AsyncMock(return_value=None)), patch.dict(quota._QUOTAS, _LIMITS, clear=True):
            assert await quota.acquire_provider_slot(limiter, "k", quota.VIRUSTOTAL, 4, held) is None
        assert held == {}

    @pytest.mark.asyncio
    async def test_a_refunded_reservation_is_not_refunded_twice(self, redis):
        limiter = MagicMock(acquire_window=AsyncMock(return_value=True))
        held: dict = {}
        await quota.acquire_provider_slot(limiter, "k", quota.VIRUSTOTAL, 4, held)
        await quota.refund_unbilled(held)
        await quota.refund_unbilled(held)  # a later cleanup refunding the same ledger
        assert held == {} and all(count == 0 for count in redis.counts.values())


class TestRolloverCancel:
    @pytest.mark.asyncio
    async def test_a_cancel_during_the_rollover_consume_returns_the_fresh_units(self, redis):
        spent = {
            "day": "threat_intel:quota:virustotal:day:20261210",
            "month": "threat_intel:quota:virustotal:month:202612",
        }

        async def _cancelled(provider, only=None, spent_keys=None):
            key = "threat_intel:quota:virustotal:day:20261211"
            redis.counts[key] = 1  # incremented, then cancelled before the result came back
            spent_keys["day"] = key
            raise asyncio.CancelledError

        redis.counts[spent["day"]] = 1
        with patch.object(quota, "consume_quota", _cancelled), pytest.raises(asyncio.CancelledError):
            await quota._reserve_rolled_over(quota.VIRUSTOTAL, spent)
        assert redis.counts["threat_intel:quota:virustotal:day:20261211"] == 0
