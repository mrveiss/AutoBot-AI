# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""End-to-end tests of the admin gate on the core config routes (#16278).

Under test, ``auth_middleware`` is a stub whose ``check_admin_permission``
admits every caller (``testkit/auth_middleware_stub.py``). So these tests
supply the refusals the real gate raises by overriding it: 401 with no user,
403 for a non-admin (``auth_middleware.py:972``).

What they prove is the wiring:

- every config route runs the gate before its handler;
- a refusal stops the handler before it reads or writes config;
- an admitted write records who made it.

The refusal itself, through the real gate with a genuinely anonymous caller,
is ``tests/api/test_settings_anonymous_16278.py``. Whether the deployed
backend refuses an anonymous read is host evidence, not something a test can
show. It is recorded on #16278 after deploy.
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api import settings_config
from api.settings import router
from api.user_management.dependencies import get_db_session
from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER
from autobot_shared.settings_version import STALE_VERSION_CODE, compute_settings_version
from testkit.file_backed_config import FileBackedConfigManager

NEW_CREDENTIAL = "new-credential"  # pragma: allowlist secret

_READ_PATHS = ("/api/settings/", "/api/settings/settings", "/api/settings/backend", "/api/settings/config")
_WRITE_PATHS = ("/api/settings/", "/api/settings/settings", "/api/settings/backend", "/api/settings/config")
_CLEAR_CACHE_PATH = "/api/settings/clear-cache"


async def _fake_session():
    yield MagicMock()


def _refusing(status_code: int):
    """Stand in for ``check_admin_permission``, raising the refusal the real gate raises."""

    def _gate():
        raise HTTPException(status_code=status_code, detail="refused by the test gate")

    return _gate


def _client(gate=None) -> TestClient:
    app = FastAPI()
    app.include_router(router, prefix="/api/settings")
    app.dependency_overrides[get_db_session] = _fake_session
    if gate is not None:
        app.dependency_overrides[settings_config.check_admin_permission] = gate
    return TestClient(app)


@pytest.mark.parametrize("status_code", [401, 403])
class TestARefusedCallerNeverReachesConfig:
    """401 (no user) and 403 (not an admin) both stop a request before the handler runs."""

    def test_reads_are_refused(self, status_code):
        with patch.object(settings_config, "ConfigService") as config:
            client = _client(_refusing(status_code))
            for path in _READ_PATHS:
                assert client.get(path).status_code == status_code, path
        config.get_full_config.assert_not_called()
        config.get_backend_settings.assert_not_called()

    def test_writes_are_refused(self, status_code):
        with (
            patch.object(settings_config, "ConfigService") as config,
            patch.object(settings_config, "ConfigRevisionService") as revisions,
        ):
            client = _client(_refusing(status_code))
            for path in _WRITE_PATHS:
                assert client.post(path, json={"key": "value"}).status_code == status_code, path
            assert client.post(_CLEAR_CACHE_PATH).status_code == status_code
        config.save_full_config.assert_not_called()
        config.update_backend_settings.assert_not_called()
        config.clear_cache.assert_not_called()
        revisions.assert_not_called()


class TestAnAdmittedWriteRecordsItsAuthor:
    """Each revision names who made the write, not the literal ``"admin"`` every write used to record."""

    @staticmethod
    def _recorded_author(*, internal_key: bool) -> str:
        revisions = MagicMock()
        revisions.return_value.create_revision = AsyncMock()
        with (
            patch.object(settings_config, "ConfigService") as config,
            patch.object(settings_config, "ConfigRevisionService", revisions),
        ):
            config.get_full_config.return_value = {}
            config.save_full_config.return_value = {"status": "saved"}
            response = _client().post(
                "/api/settings/", json={"key": "value"}, headers={"X-Internal-API-Key": "k"} if internal_key else {}
            )
        assert response.status_code == 200, response.text
        return revisions.return_value.create_revision.await_args.kwargs["created_by"]

    def test_an_admin_session_is_recorded_by_username(self):
        # The stub session's user is "test-user" (testkit/auth_middleware_stub.py).
        assert self._recorded_author(internal_key=False) == "test-user"

    def test_the_admin_is_recorded_even_when_the_proxy_sends_the_key(self):
        """#16333: the key is not an admin, so a key-bearing write is the session's admin's."""
        assert self._recorded_author(internal_key=True) == "test-user"

    @pytest.mark.parametrize(
        ("claims", "author"),
        [({"user_id": "u-7", "sub": "s-7"}, "u-7"), ({"sub": "s-7"}, "s-7")],
        ids=["user_id", "sub"],
    )
    def test_a_session_without_a_username_is_recorded_by_its_next_claim(self, claims, author):
        """#16468: a stored session is admitted on its role alone, so it may carry no username."""
        with patch.object(settings_config, "get_current_user", AsyncMock(return_value={"role": "admin", **claims})):
            assert self._recorded_author(internal_key=False) == author

    def test_a_session_with_no_identity_claim_writes_nothing(self):
        with (
            patch.object(settings_config, "get_current_user", AsyncMock(return_value={"role": "admin"})),
            patch.object(settings_config, "ConfigService") as config,
            patch.object(settings_config, "ConfigRevisionService") as revisions,
        ):
            assert _client().post("/api/settings/", json={"key": "value"}).status_code == 401
        config.save_full_config.assert_not_called()
        revisions.assert_not_called()


# Built at runtime: it looks like a credential to a reader and to a scanner, and is never stored.
SENTINEL = "-".join(["sk", "live", "sentinel", "18207"])


@pytest.fixture
def live_config(monkeypatch, tmp_path):
    """The real ConfigService over a temp config.yaml whose LLM config holds a planted credential."""
    import services.config_merge as config_merge_module
    import services.config_service as config_service_module
    from services.config_service import ConfigService

    llm = {"cloud": {"provider": "openai", "api_key": SENTINEL}}
    manager = FileBackedConfigManager(tmp_path / "config.yaml", llm_config=llm)
    monkeypatch.setattr(config_service_module, "config_manager", manager)
    monkeypatch.setattr(config_merge_module, "config_manager", manager)  # the merge reads the same temp file
    monkeypatch.setattr(
        settings_config, "ConfigRevisionService", MagicMock(return_value=MagicMock(create_revision=AsyncMock()))
    )
    ConfigService.clear_cache()
    yield manager
    ConfigService.clear_cache()


class TestSettingsReadsRedactTheLlmSubtree18207:
    def test_the_planted_credential_is_absent_from_all_three_reads(self, live_config):
        client = _client()
        for path in ("/api/settings/", "/api/settings/settings", "/api/settings/config"):
            response = client.get(path)
            assert response.status_code == 200, path
            assert SENTINEL not in response.text, path
            assert REDACTED_PLACEHOLDER in response.json()["backend"]["llm"]["cloud"]["api_key"], path

    def test_the_backend_read_is_redacted_too(self, live_config):
        live_config.base_config_file.write_text(
            json.dumps({"backend": {"llm": {"api_key": SENTINEL}}}), encoding="utf-8"
        )
        response = _client().get("/api/settings/backend")
        assert response.status_code == 200
        assert SENTINEL not in response.text

    def test_positive_control_the_same_check_fails_without_the_redactor(self, live_config):
        """The planted value really is in the config the routes read, and the assertion can see it."""
        with patch.object(settings_config, "redact_nested", lambda value: value):
            response = _client().get("/api/settings/config")
        assert SENTINEL in response.text


class TestAPlaceholderRoundTripKeepsTheStoredCredential18207:
    def test_get_then_unchanged_post_leaves_the_api_key_identical(self, live_config):
        live_config.base_config_file.write_text(  # the copy the file already holds
            json.dumps({"backend": {"llm": live_config.llm_config}}), encoding="utf-8"
        )
        client = _client()
        body = client.get("/api/settings/").json()
        assert body["backend"]["llm"]["cloud"]["api_key"] == REDACTED_PLACEHOLDER
        assert client.post("/api/settings/", json=body).status_code == 200
        stored = live_config.to_dict()["backend"]["llm"]["cloud"]["api_key"]
        assert stored == SENTINEL

    def test_a_changed_credential_still_replaces_the_stored_one(self, live_config):
        client = _client()
        body = client.get("/api/settings/").json()
        body["backend"]["llm"]["cloud"]["api_key"] = NEW_CREDENTIAL
        assert client.post("/api/settings/", json=body).status_code == 200
        assert live_config.to_dict()["backend"]["llm"]["cloud"]["api_key"] == NEW_CREDENTIAL


class TestAStaleWriteIs409AndChangesNothing18493:
    def test_a_read_carries_the_version_of_the_real_config(self, live_config):
        from services.config_service import ConfigService

        response = _client().get("/api/settings/")
        assert response.headers["etag"] == f'"{compute_settings_version(ConfigService.get_full_config())}"'

    def test_the_second_of_two_writers_holding_one_version_gets_409(self, live_config):
        client = _client()
        etag = client.get("/api/settings/").headers["etag"]
        first = client.post("/api/settings/", json={"ui": {"theme": "dark"}}, headers={"If-Match": etag})
        assert first.status_code == 200
        after_first = live_config.base_config_file.read_text(encoding="utf-8")

        second = client.post("/api/settings/", json={"ui": {"theme": "blue"}}, headers={"If-Match": etag})

        assert second.status_code == 409
        assert second.json()["detail"]["code"] == STALE_VERSION_CODE
        assert second.headers["etag"] != etag
        assert live_config.base_config_file.read_text(encoding="utf-8") == after_first

    def test_a_write_returns_the_next_version_so_the_same_editor_can_save_again(self, live_config):
        client = _client()
        etag = client.get("/api/settings/").headers["etag"]
        first = client.post("/api/settings/", json={"ui": {"theme": "dark"}}, headers={"If-Match": etag})
        assert first.headers["etag"] != etag
        again = client.post(
            "/api/settings/", json={"ui": {"theme": "blue"}}, headers={"If-Match": first.headers["etag"]}
        )
        assert again.status_code == 200

    def test_every_write_route_refuses_a_stale_version(self, live_config):
        client = _client()
        for path in ("/api/settings/", "/api/settings/settings", "/api/settings/config", "/api/settings/backend"):
            response = client.post(path, json={"ui": {"theme": "dark"}}, headers={"If-Match": '"stale"'})
            assert response.status_code == 409, path
        assert not live_config.base_config_file.exists()

    def test_a_write_without_if_match_is_unconditional(self, live_config):
        assert _client().post("/api/settings/", json={"ui": {"theme": "dark"}}).status_code == 200
