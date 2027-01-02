# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The TTS worker admin settings: GET, PUT and Apply, and the vars every ``tts-worker`` run carries (#23316).

``api/tts_worker_config.py`` is loaded by path (the ``api`` package pulls in every router), with the real
``services/role_settings.py`` and ORM; only the permission gate, the session and the executor are stand-ins.
"""

from __future__ import annotations

import importlib.util
import re
import sys
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest
import yaml

pytest.importorskip("fastapi")

from _service_stubs import real_orm_import  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from services.database import get_db  # noqa: E402
from testkit.fake_async_session import FakeAsyncSession  # noqa: E402

_REAL_ORM = real_orm_import()
# The harness stubs sqlalchemy and models.database as MagicMocks: the shared upsert is built against the real ORM,
# so the row the route adds is a real ``Setting``.
(role_settings,) = _REAL_ORM.import_modules_with_real_orm(("services.role_settings",))
_BACKEND = _REAL_ORM.SLM_ROOT
_PATH = "/settings/admin/tts-worker"


def _db(row=None) -> FakeAsyncSession:
    """The shared fake session; every query is for the watermark key.

    It answers with ``row`` (a stored setting) when given, else with the last row the route added,
    so a second PUT finds the first one's row, as a real session would after the commit.
    """
    session = FakeAsyncSession(default_result=lambda _statement: [row] if row is not None else session.added[-1:])
    return session


@pytest.fixture()
def tts(monkeypatch):
    async def _allow() -> dict:
        return {"sub": "admin", "role": "admin"}

    auth = types.ModuleType("services.auth")
    auth.require_permission = lambda _permission: _allow  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "services.auth", auth)
    monkeypatch.setitem(sys.modules, "services.role_settings", role_settings)
    monkeypatch.setattr(role_settings, "_PROVIDERS", {})
    spec = importlib.util.spec_from_file_location("_tts_worker_config_23316", _BACKEND / "api/tts_worker_config.py")
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    monkeypatch.setitem(sys.modules, spec.name, module)
    with _REAL_ORM.real_modules_swapped():  # the route's own ``Setting`` and ``select`` are the real ones too
        spec.loader.exec_module(module)  # type: ignore[union-attr]  # registers its provider in the emptied registry
    return module


def _client(module, db: FakeAsyncSession) -> TestClient:
    app = FastAPI()
    app.include_router(module.router)

    async def _db():
        yield db

    app.dependency_overrides[get_db] = _db
    return TestClient(app)


def test_an_unsaved_switch_reads_as_off(tts):
    response = _client(tts, _db()).get(_PATH)
    assert response.status_code == 200 and response.json()["config"] == {"watermark_enabled": False}


def test_put_stores_true_or_false_under_the_one_key_and_commits(tts):
    db = _db()
    client = _client(tts, db)

    on = client.put(_PATH, json={"watermark_enabled": True})
    assert on.status_code == 200 and on.json()["config"] == {"watermark_enabled": True}
    (row,) = db.added
    assert (row.key, row.value) == ("tts_watermark_enabled", "true") and db.commits == 1

    off = client.put(_PATH, json={"watermark_enabled": False})
    assert off.json()["config"] == {"watermark_enabled": False} and row.value == "false"
    assert db.added == [row], "the second PUT updates the stored row, never adds another"
    assert client.get(_PATH).json()["config"] == {"watermark_enabled": False}


def test_apply_pushes_the_stored_value_with_the_tts_playbook(tts, monkeypatch):
    executor = SimpleNamespace(execute_playbook=AsyncMock(return_value={"success": True, "output": "o"}))
    monkeypatch.setattr("services.playbook_executor.get_playbook_executor", lambda: executor)
    resolve = AsyncMock(return_value=(["n1"], 1))
    monkeypatch.setattr(role_settings, "_resolve_limit", resolve)
    db = _db(SimpleNamespace(key="tts_watermark_enabled", value="true"))

    response = _client(tts, db).post(f"{_PATH}/apply", json={"node_ids": ["n1"]})

    assert response.status_code == 200, response.text
    resolve.assert_awaited_once_with(db, ["n1"], tts.TTS_ROLE_TOKENS)  # counted by the playbook's role gate
    assert response.json() == {"success": True, "message": "Apply complete", "node_count": 1, "output": "o"}
    executor.execute_playbook.assert_awaited_once_with(
        playbook_name="playbooks/update-tts-worker-config.yml",
        limit=["n1"],
        tags=["tts-worker"],
        extra_vars={"tts_watermark_enabled": "true"},
    )


def test_a_failed_apply_answers_with_the_reason_and_keeps_the_stored_switch(tts, monkeypatch):
    output = (
        "TASK [tts-worker : Fail where the worker is not running] ***\n"
        'fatal: [n1]: FAILED! => {"msg": "not running: Missing mandatory value: nbits token=abc123secret"}\n'
    )
    executor = SimpleNamespace(execute_playbook=AsyncMock(return_value={"success": False, "output": output}))
    monkeypatch.setattr("services.playbook_executor.get_playbook_executor", lambda: executor)
    monkeypatch.setattr(role_settings, "_resolve_limit", AsyncMock(return_value=(["n1"], 1)))
    row = SimpleNamespace(key="tts_watermark_enabled", value="true")

    body = _client(tts, _db(row)).post(f"{_PATH}/apply", json={}).json()

    assert body["success"] is False
    assert "Missing mandatory value: nbits" in body["message"] and "n1" in body["message"]
    assert "abc123secret" not in body["message"]
    assert "abc123secret" not in body["output"]
    assert body["output"].startswith("TASK [tts-worker : Fail"), "masked, not cut: the page reads it"
    assert row.value == "true", "no automatic switch-back: what was saved stays saved"


@pytest.mark.asyncio
async def test_the_provider_declares_its_var_and_emits_the_stored_switch_only_when_saved(tts):
    registered = role_settings._PROVIDERS["tts-worker"]
    assert registered.var_names == ("tts_watermark_enabled",)

    saved = _db(SimpleNamespace(key="tts_watermark_enabled", value="true"))
    assert await registered.provider(saved) == {"tts_watermark_enabled": "true"}
    assert await registered.provider(_db()) == {}, "unsaved: the role default (off) applies"
    assert len(saved.statements) == 1, "one query per read"


def test_the_role_tokens_are_the_ones_the_playbook_gate_accepts(tts):
    """``node_count`` counts by ``TTS_ROLE_TOKENS``; the playbook runs by ``role_tts_worker_active``: one set."""
    group_vars = (_BACKEND / "ansible/inventory/group_vars/all.yml").read_text(encoding="utf-8")
    gate = group_vars.split("role_tts_worker_active:", 1)[1].split("\n\n", 1)[0]
    assert set(re.findall(r"'([^']+)' in \(node_roles", gate)) == tts.TTS_ROLE_TOKENS


# --- the playbook and the role's check, read as text: what an Apply needs before it may say "complete" ---------

_ROLE = _BACKEND / "ansible/roles/tts-worker"


def _tasks(path) -> dict:
    """The tasks of a task file, or of a playbook's one play, by name, in their order."""
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {task["name"]: task for task in (loaded[0]["tasks"] if "tasks" in loaded[0] else loaded)}


def _playbook() -> dict:
    return _tasks(_BACKEND / "ansible/playbooks/update-tts-worker-config.yml")


def test_apply_restarts_the_worker_even_when_no_file_changed():
    tasks = _playbook()
    asked = tasks["TTS Config | Ask for a restart whether or not a file changed"]

    assert asked["changed_when"] is True and asked["notify"] == "restart tts-worker"
    names = list(tasks)
    assert names.index(asked["name"]) < names.index("TTS Config | Restart the worker now")


def test_apply_fails_where_the_settings_file_was_left_as_it_was():
    tasks = _playbook()
    refused = tasks["TTS Config | Fail where the settings file was left as it was"]

    assert refused["ansible.builtin.assert"]["that"] == "redis_address_readable | default(true) | bool"
    names = list(tasks)
    assert names.index("TTS Config | Restart the worker now") < names.index(refused["name"])
    assert names.index(refused["name"]) < names.index("TTS Config | Report completion")


def _says_running(health: dict, needs_model: bool) -> str:
    jinja2 = pytest.importorskip("jinja2")
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)  # nosec B701  # a boolean, not a page
    env.filters["bool"] = lambda value: str(value).lower() in ("true", "1", "yes")
    env.tests["succeeded"] = lambda result: not result.get("failed")
    env.tests["match"] = lambda value, pattern: re.match(pattern, value) is not None
    task = _tasks(_ROLE / "tasks/verify_running.yml")["TTS Worker | Say whether the worker is running (#23316)"]
    unit = {"stdout_lines": ["ActiveState=active", "NRestarts=0"]}
    expression = task["ansible.builtin.set_fact"]["_tts_worker_running"]
    return env.from_string(expression).render(
        _tts_health=health, _tts_unit_before=unit, _tts_unit_after=unit, tts_health_needs_model=needs_model
    )


@pytest.mark.parametrize(
    ("loaded", "needs_model", "running"),
    [(True, True, "True"), (False, True, "False"), (False, False, "True")],
)
def test_an_answer_without_a_speech_model_is_not_a_running_worker(loaded, needs_model, running):
    assert _says_running({"json": {"model_loaded": loaded}}, needs_model) == running


def test_only_a_pre_download_that_could_not_fetch_lets_provisioning_pass_without_a_model():
    check = _tasks(_ROLE / "tasks/main.yml")["TTS Worker | Check that the worker is running (#23316)"]

    assert check["vars"]["tts_health_needs_model"] == "{{ (_tts_predownload | default({})).rc | default(0) != 2 }}"


def test_the_longest_wait_for_the_health_route_fits_the_apply_request():
    defaults = yaml.safe_load((_ROLE / "defaults/main.yml").read_text(encoding="utf-8"))
    tasks = _tasks(_ROLE / "tasks/verify_running.yml")
    wait = tasks["TTS Worker | Wait for the health route to answer (#23316)"]
    retries, delay = (
        int(re.search(r"default\((\d+), true\)", defaults[key]).group(1))
        for key in ("tts_health_retries", "tts_health_delay")
    )

    assert "_tts_health_deadline" in wait["until"], "bounded by time: a try with no answer takes its whole timeout"
    # The page and its proxy give the request 300 s; a minute is left for the rest of the Apply.
    assert retries * delay + delay + wait["ansible.builtin.uri"]["timeout"] <= 240


@pytest.mark.parametrize(
    ("bound_to", "asked"),
    [
        ("0.0.0.0", "slm_loopback_ipv4"),  # nosec B104  # a value to read, nothing is bound
        ("::", "slm_loopback_ipv6"),
        ("2001:db8::7", None),
        ("speech.example", None),
    ],
)
def test_the_health_route_is_asked_where_the_worker_listens(bound_to, asked):
    jinja2 = pytest.importorskip("jinja2")
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)  # nosec B701  # an address, not a page
    inventory = yaml.safe_load((_BACKEND / "ansible/inventory/group_vars/all.yml").read_text(encoding="utf-8"))
    values = {"tts_host": bound_to, "tts_port": 1, **{k: v for k, v in inventory.items() if "loopback" in k}}
    defaults = yaml.safe_load((_ROLE / "defaults/main.yml").read_text(encoding="utf-8"))
    host = env.from_string(defaults["tts_health_host"]).render(**values)
    wait = _tasks(_ROLE / "tasks/verify_running.yml")["TTS Worker | Wait for the health route to answer (#23316)"]

    url = urlsplit(env.from_string(wait["ansible.builtin.uri"]["url"]).render(tts_health_host=host, **values))

    assert url.hostname == (inventory[asked] if asked else bound_to)
    assert (url.port, url.path) == (1, "/health")


def test_the_read_of_the_error_log_is_not_printed():
    tasks = _tasks(_ROLE / "tasks/verify_running.yml")

    assert tasks["TTS Worker | Read the end of the worker's error log (#23316)"]["no_log"] is True
