# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Ollama origins chat posts to pass ``EGRESS_POLICY``; an unrelated private origin still does not (#23502)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from autobot_shared import egress_allowlist as al
from autobot_shared.http_egress_guard import EgressBlockedError, assert_egress_policy
from autobot_shared.ssot_config import config
from chat_workflow import ollama_egress_origins as mod
from testkit.ollama_host import choose_ollama_host

pytestmark = pytest.mark.asyncio

GPU = "http://10.0.0.5:11434"
CONFIGURED = "http://10.0.0.6:11434"
UNRELATED = "http://10.0.0.9:11434"


@pytest.fixture(autouse=True)
def _providers(monkeypatch):
    al.reset_internal_origin_state()
    monkeypatch.setattr(mod, "_discovered_origin", None)
    al.register_internal_origin_source(mod._ollama_origins)
    for name in ("AUTOBOT_OLLAMA_HOST", "AUTOBOT_OLLAMA_PORT", "AUTOBOT_VM_OLLAMA", "AUTOBOT_PORT_OLLAMA"):
        monkeypatch.delenv(name, raising=False)
    # a default installation, whatever this runner's environment says
    monkeypatch.setattr(config.llm, "ollama_endpoint", "http://127.0.0.1:11434")
    monkeypatch.setattr(config.vm, "ollama", "127.0.0.1")
    monkeypatch.setattr(config.port, "ollama", 11434)
    choose_ollama_host(monkeypatch, None)
    monkeypatch.setattr(mod.ConfigRegistry, "peek", classmethod(lambda cls, key, default=None: default))
    yield
    al.reset_internal_origin_state()


def _config_manager(monkeypatch, **ollama_cfg):
    def _refreshing_read(path, default=None):
        raise AssertionError("the egress path must not use the refreshing get_nested (#23502)")

    manager = SimpleNamespace(
        get_nested=_refreshing_read,
        get_nested_loaded=lambda path, default=None: ollama_cfg if path == "backend.llm.ollama" else default,
    )
    monkeypatch.setattr(mod, "provide_config_manager", lambda: manager)


async def test_the_ssot_gpu_endpoint_is_a_static_internal_origin(monkeypatch):
    _config_manager(monkeypatch)
    with patch.object(config.llm, "ollama_gpu_endpoint", GPU):
        assert "http://10.0.0.5:11434" in al.static_internal_origins()
        await assert_egress_policy(GPU + "/api/generate")


async def test_a_config_gpu_endpoint_with_a_gpu_model_is_admitted(monkeypatch):
    _config_manager(monkeypatch, endpoint=CONFIGURED, gpu_endpoint=GPU, gpu_models=["qwen3.5:9b"])
    await assert_egress_policy(GPU + "/api/generate")


async def test_a_gpu_endpoint_without_a_scheme_is_admitted_as_it_is_dialled(monkeypatch):
    """#23916: ``host:port`` is now dialled, so its ``http`` origin has to be trusted too."""
    _config_manager(monkeypatch, endpoint=CONFIGURED, gpu_endpoint="10.0.0.5:11434", gpu_models=["qwen3.5:9b"])
    await assert_egress_policy(GPU + "/api/generate")


async def test_the_config_manager_endpoint_is_admitted(monkeypatch):
    _config_manager(monkeypatch, endpoint=CONFIGURED + "/api/generate")
    await assert_egress_policy(CONFIGURED + "/api/generate")


async def test_a_discovered_host_is_admitted_whichever_source_answered(monkeypatch):
    _config_manager(monkeypatch)
    monkeypatch.setattr("services.slm_client.discover_service", AsyncMock(return_value="http://10.0.0.7:11434"))
    await mod.discover_ollama_url()
    await assert_egress_policy("http://10.0.0.7:11434/api/generate")


_LEGACY = "backend.llm.local.providers.ollama.endpoint"
_HOST, _PORT = "infrastructure.hosts.ollama", "infrastructure.ports.ollama"
_WITH_CREDENTIALS = "http://10.0.0.6:11434@evil.example.test:80/"


def _loaded(monkeypatch, settings: dict) -> None:
    """A manager whose loaded config holds *settings*, given by dotted path and read at any level."""
    tree: dict = {}
    for path, value in settings.items():
        node = tree
        for key in path.split(".")[:-1]:
            node = node.setdefault(key, {})
        node[path.rsplit(".", 1)[-1]] = value

    def _get(path, default=None):
        node = tree
        for key in path.split("."):
            if not isinstance(node, dict) or key not in node:
                return default
            node = node[key]
        return node

    monkeypatch.setattr(mod, "provide_config_manager", lambda: SimpleNamespace(get_nested_loaded=_get))


async def _refused(url: str) -> None:
    with pytest.raises(EgressBlockedError):
        await assert_egress_policy(url + "/api/generate")


@pytest.mark.parametrize(
    "loaded,dialled",
    [
        ({_LEGACY: CONFIGURED}, CONFIGURED),
        ({_LEGACY: CONFIGURED + "/api/generate"}, CONFIGURED),
        ({_HOST: "10.0.0.6", _PORT: 11500}, "http://10.0.0.6:11500"),
        ({"backend.llm.ollama.endpoint": "10.0.0.6:11500"}, "http://10.0.0.6:11500"),
    ],
    ids=["legacy", "legacy-generate", "infrastructure-host", "no-scheme"],
)
async def test_an_address_the_config_manager_can_choose_is_admitted(monkeypatch, loaded, dialled):
    """#18357: chat dials these since the config manager resolves them, so the policy must know them."""
    _loaded(monkeypatch, loaded)

    await assert_egress_policy(dialled + "/api/generate")
    await _refused(UNRELATED)


@pytest.mark.parametrize(
    "winner",
    [{"backend.llm.ollama.endpoint": CONFIGURED}, {_LEGACY: CONFIGURED}, {}],
    ids=["typed", "typed-legacy", "ssot-url"],
)
async def test_an_address_the_resolution_passes_over_is_not_trusted(monkeypatch, winner):
    if not winner:
        monkeypatch.setattr(config.llm, "ollama_endpoint", CONFIGURED)
    _loaded(monkeypatch, {**winner, _HOST: "10.0.0.8", _PORT: 11500})

    await assert_egress_policy(CONFIGURED + "/api/generate")
    await _refused("http://10.0.0.8:11500")
    await _refused("http://10.0.0.8:11434")


async def test_only_the_dialled_port_of_the_yaml_host_is_trusted(monkeypatch):
    _loaded(monkeypatch, {_HOST: "10.0.0.8", _PORT: 11500, _LEGACY: UNRELATED + "/api/generate"})

    await assert_egress_policy("http://10.0.0.8:11500/api/generate")
    await _refused("http://10.0.0.8:11434")
    await _refused(UNRELATED)  # the dumped legacy value is a last resort, and was not reached


async def test_a_non_default_port_without_a_yaml_host_is_trusted_as_dialled(monkeypatch):
    _loaded(monkeypatch, {_PORT: 11500})

    await assert_egress_policy("http://127.0.0.1:11500/api/generate")


async def test_an_explicit_loopback_variable_beats_the_last_resort(monkeypatch):
    """Chat dials the chosen node, so the stored legacy address is neither dialled nor trusted."""
    choose_ollama_host(monkeypatch, "127.0.0.1")  # as from the environment or .env
    _loaded(monkeypatch, {_LEGACY: CONFIGURED + "/api/generate"})

    assert mod._resolved_url(mod.provide_config_manager()) == "http://127.0.0.1:11434"
    await _refused(CONFIGURED)


async def test_an_explicit_loopback_variable_is_trusted_at_the_port_chat_dials(monkeypatch):
    monkeypatch.setenv("AUTOBOT_OLLAMA_HOST", "127.0.0.1")
    choose_ollama_host(monkeypatch, "127.0.0.1")
    _loaded(monkeypatch, {_HOST: "10.0.0.8", _PORT: 11500})

    await assert_egress_policy("http://127.0.0.1:11500/api/generate")
    await _refused("http://10.0.0.8:11500")


def _registry_holds(monkeypatch, host: str) -> None:
    """The registry's memory holds *host*; asking it in the way that can read Redis fails the test."""
    held = {"vm.ollama": host}
    monkeypatch.setattr(mod.ConfigRegistry, "peek", classmethod(lambda cls, key, default=None: held.get(key, default)))
    monkeypatch.setattr(mod.ConfigRegistry, "get", classmethod(lambda cls, *_: pytest.fail("may read Redis")))


async def test_a_host_only_the_config_registry_holds_is_trusted(monkeypatch):
    _registry_holds(monkeypatch, "10.0.0.7")
    _loaded(monkeypatch, {})

    # not assert_egress_policy: the static origins ask the registry for other hosts
    assert "http://10.0.0.7:11434" in mod._config_origins()


@pytest.mark.parametrize("settings", [{}, {_HOST: _WITH_CREDENTIALS}], ids=["registry", "yaml"])
async def test_a_host_with_credentials_is_not_trusted_and_asks_no_redis(monkeypatch, settings):
    _registry_holds(monkeypatch, _WITH_CREDENTIALS)
    _loaded(monkeypatch, settings)

    assert not [origin for origin in mod._config_origins() if "evil" in origin or "10.0.0.6" in origin]


async def test_a_blank_registry_host_leaves_the_last_resort_trusted(monkeypatch):
    """Chat gets the same blank host and goes on to the legacy address, whatever the port is."""
    for name in ("peek", "get"):
        monkeypatch.setattr(
            mod.ConfigRegistry, name, classmethod(lambda cls, key, default=None: "" if key == "vm.ollama" else default)
        )
    _loaded(monkeypatch, {_PORT: 11500, _LEGACY: CONFIGURED + "/api/generate"})

    assert CONFIGURED in mod._config_origins()


async def test_a_failing_resolution_keeps_the_other_routes(monkeypatch):
    _loaded(monkeypatch, {"backend.llm.ollama.endpoint": CONFIGURED})
    monkeypatch.setattr(mod, "_resolved_url", lambda _manager: int("not-a-port"))

    await assert_egress_policy(CONFIGURED + "/api/generate")


@pytest.mark.parametrize("key", [_LEGACY, _HOST])
async def test_credentials_in_a_config_address_add_no_trusted_origin(monkeypatch, key):
    _loaded(monkeypatch, {key: _WITH_CREDENTIALS})

    assert not [origin for origin in mod._config_origins() if "evil" in origin or "10.0.0.6" in origin]


async def test_an_unrelated_private_origin_is_still_refused(monkeypatch):
    _config_manager(monkeypatch, endpoint=CONFIGURED, gpu_endpoint=GPU)
    with pytest.raises(EgressBlockedError):
        await assert_egress_policy(UNRELATED + "/api/generate")


async def test_a_badly_shaped_config_url_is_not_trusted(monkeypatch):
    _config_manager(monkeypatch, endpoint="http://10.0.0.6:11434@evil.example:80/")
    assert "http://10.0.0.6:11434" not in mod._ollama_origins()
    assert "http://evil.example:80" not in mod._ollama_origins()


async def test_a_changed_config_endpoint_is_seen_by_the_very_next_check(monkeypatch):
    _config_manager(monkeypatch, endpoint=CONFIGURED)
    await assert_egress_policy(CONFIGURED + "/api/generate")
    _config_manager(monkeypatch, endpoint=UNRELATED)
    await assert_egress_policy(UNRELATED + "/api/generate")
    with pytest.raises(EgressBlockedError):
        await assert_egress_policy(CONFIGURED + "/api/generate")


async def test_a_raising_config_manager_keeps_the_discovered_origin(monkeypatch, caplog):
    def broken():
        raise RuntimeError("config down")

    monkeypatch.setattr(mod, "provide_config_manager", broken)
    monkeypatch.setattr("services.slm_client.discover_service", AsyncMock(return_value="http://10.0.0.7:11434"))
    await mod.discover_ollama_url()
    with caplog.at_level("WARNING"):
        assert mod._ollama_origins() == ["http://10.0.0.7:11434"]
    assert "config unreadable" in caplog.text


async def test_a_wildcard_bind_endpoint_adds_no_origin(monkeypatch):
    """#23916: a bind-all value is no address to dial, for the GPU route as for the default one."""
    _config_manager(monkeypatch, endpoint="http://0.0.0.0:11434", gpu_endpoint="http://0.0.0.0:11435")
    await assert_egress_policy("http://127.0.0.1:11434/api/generate")  # the shipped default
    with pytest.raises(EgressBlockedError):
        await assert_egress_policy("http://127.0.0.1:11435/api/generate")


async def test_a_wildcard_bind_discovered_url_is_returned_as_the_loopback_it_is_admitted_as(monkeypatch):
    _config_manager(monkeypatch)
    monkeypatch.setattr("services.slm_client.discover_service", AsyncMock(return_value="http://0.0.0.0:11436"))
    url = await mod.discover_ollama_url()
    assert url == "http://127.0.0.1:11436"
    await assert_egress_policy(url + "/api/generate")


async def test_a_gpu_endpoint_with_credentials_and_no_port_adds_no_origin(monkeypatch):
    """#23916: rebuilt without its credentials, the value read as a clean address and was trusted."""
    _config_manager(monkeypatch, gpu_endpoint="user:pw@10.0.0.5")  # pragma: allowlist secret
    assert "http://10.0.0.5:11434" not in mod._ollama_origins()
