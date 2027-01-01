# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The backend readers of the Ollama address dial ``config.ollama_url`` (#18357)."""

from __future__ import annotations

import asyncio
import importlib
import socket
import sys
from contextlib import nullcontext
from types import ModuleType, SimpleNamespace

import pytest

from agents.overseer import command_explanation_service, overseer_agent
from autobot_shared.ollama_urls import ollama_generate_url
from autobot_shared.ssot_config import config as ssot_config
from chat_workflow import llm_handler
from config.defaults import get_default_config
from config.model_config import ModelConfigMixin
from config.service_config import ServiceConfigMixin
from testkit.ollama_host import choose_ollama_host
from utils.system_validator import SystemValidator

#: By its full name: the conftest package stub answers ``from llm_shared.providers import bootstrap`` with a mock.
bootstrap = importlib.import_module("llm_shared.providers.bootstrap")
_SHIPPED = "http://127.0.0.1:11434"
_GATEWAY = "https://gateway.example.test:443/llm"


@pytest.fixture
def dialed(monkeypatch):
    """Set ``config.ollama_url`` for one test."""

    def _set(url: str) -> str:
        monkeypatch.setattr(ssot_config.llm, "ollama_endpoint", url)
        return url

    return _set


@pytest.fixture(autouse=True)
def _no_chosen_host(monkeypatch):
    """Whatever this runner's environment says, no ``AUTOBOT_OLLAMA_HOST`` was chosen unless a test sets one."""
    choose_ollama_host(monkeypatch, None)


class _Reader(ModelConfigMixin, ServiceConfigMixin):
    """The two config mixins over a ``backend.llm`` tree standing in for the merged configuration."""

    def __init__(self, llm=None, host="127.0.0.1", port=11434):
        self.tree, self.host, self.port = {"backend": {"llm": llm or {}}}, host, port

    def get_nested(self, path, default=None):
        value = self.tree
        for key in path.split("."):
            if not isinstance(value, dict) or key not in value:
                return default
            value = value[key]
        return value

    def get_host(self, service):
        return self.host

    def get_port(self, service):
        return self.port


def _merged_llm(flat):
    """``backend.llm`` as production has it: the real defaults, with *flat* from ``config.yaml`` on top."""
    return {**get_default_config()["backend"]["llm"], "ollama": {"endpoint": flat}}


def _both(llm):
    """What the model router and the settings view each resolve for one merged ``backend.llm``."""
    reader = _Reader(llm)
    return reader.get_ollama_endpoint_for_model("small:model"), reader._resolve_ollama_endpoint(llm)


@pytest.mark.parametrize(
    ("module", "service"),
    [(overseer_agent, "OverseerAgent"), (command_explanation_service, "CommandExplanationService")],
)
def test_the_overseer_fallbacks_dial_the_ssot_url(monkeypatch, dialed, module, service):
    dialed(_GATEWAY)

    def _broken():
        raise RuntimeError("no config manager")

    monkeypatch.setattr(module, "provide_config_manager", _broken)

    assert getattr(module, service)._get_ollama_endpoint(None) == f"{_GATEWAY}/api/generate"


@pytest.mark.parametrize("stored", ["", _SHIPPED, "http://localhost:11434/api/generate", "ftp://node.example.test"])
def test_an_unset_config_yaml_endpoint_falls_back_to_the_ssot_url(dialed, stored):
    dialed(_GATEWAY)

    assert _both(_merged_llm(stored)) == (_GATEWAY, _GATEWAY)


def test_a_config_yaml_endpoint_a_person_set_still_wins(dialed):
    dialed(_GATEWAY)
    typed = "http://typed.example.test:11434"
    llm = _merged_llm(typed)

    assert llm["local"]["providers"]["ollama"]["endpoint"] == f"{_GATEWAY}/api/generate"  # the default is there
    assert _both(llm) == (typed, typed)


def test_a_dumped_default_is_not_typed_but_a_typed_legacy_endpoint_is(dialed):
    dialed(_GATEWAY)
    llm = _merged_llm(_SHIPPED)
    providers = llm["local"]["providers"]["ollama"]

    providers["endpoint"] = "http://old.example.test:11434/api/generate"
    assert _both(llm) == (_GATEWAY, _GATEWAY)

    providers["endpoint"] = "http://legacy.example.test:11434"
    assert _both(llm) == (providers["endpoint"], providers["endpoint"])


def test_a_generated_shape_legacy_endpoint_is_the_last_resort(dialed):
    dialed(_SHIPPED)
    llm = _merged_llm(_SHIPPED)
    llm["local"]["providers"]["ollama"]["endpoint"] = "http://only.example.test:11434/api/generate"

    assert _both(llm) == ("http://only.example.test:11434", "http://only.example.test:11434")
    infra = _Reader(llm, host="infra.example.test")
    assert infra.get_ollama_endpoint_for_model("small:model") == "http://infra.example.test:11434"


def test_the_infrastructure_host_applies_only_when_no_variable_names_an_address(dialed):
    reader = _Reader(host="infra.example.test")
    dialed(_SHIPPED)
    assert reader.resolve_default_ollama_endpoint() == "http://infra.example.test:11434"
    dialed(_GATEWAY)
    assert reader.resolve_default_ollama_endpoint() == _GATEWAY


def test_a_raw_ipv6_infrastructure_host_is_bracketed(dialed):
    dialed(_SHIPPED)

    assert _Reader(host="::1", port=21434).resolve_default_ollama_endpoint() == "http://[::1]:21434"


def test_the_default_structure_and_the_service_url_are_the_ssot_url(dialed):
    dialed(_GATEWAY)
    reader = _Reader()
    reader.get_selected_model = lambda: "small:model"

    assert reader._create_default_llm_structure()["local"]["providers"]["ollama"]["host"] == _GATEWAY
    assert reader.get_ollama_url() == _GATEWAY
    defaults = get_default_config()["backend"]["llm"]
    assert defaults["local"]["providers"]["ollama"]["endpoint"] == f"{_GATEWAY}/api/generate"


def test_the_port_check_opens_the_address_that_is_dialed(monkeypatch, dialed):
    dialed("http://[::1]:21434")
    opened = []

    def _connect(address, timeout=None):
        opened.append(address)
        return nullcontext()

    monkeypatch.setattr(socket, "create_connection", _connect)
    validator = SimpleNamespace(_add_result=lambda *args, **kwargs: None)

    SystemValidator._validate_service_ports(validator, "services")

    assert ("::1", 21434) in opened


_DUMPED = {"local": {"providers": {"ollama": {"endpoint": "http://old.example.test:11434/api/generate"}}}}


def test_a_chosen_loopback_host_beats_the_last_resort_in_both_readers(monkeypatch, dialed):
    dialed("http://127.0.0.1:11434")
    choose_ollama_host(monkeypatch, "127.0.0.1")

    assert _both(_DUMPED) == ("http://127.0.0.1:11434", "http://127.0.0.1:11434")


def test_a_default_shaped_yaml_host_does_not_beat_the_last_resort(dialed):
    dialed("http://127.0.0.1:11434")

    assert _both(_DUMPED) == ("http://old.example.test:11434", "http://old.example.test:11434")


def _gpu_reader(gpu_endpoint):
    return _Reader({"ollama": {"gpu_endpoint": gpu_endpoint, "gpu_models": ["Big:Model"]}})


@pytest.mark.parametrize(
    ("typed", "dialled"),
    [
        ("gpu.example.test:11500", "http://gpu.example.test:11500"),
        ("gpu.example.test", "http://gpu.example.test:11434"),
        ("https://gpu.example.test/llm", "https://gpu.example.test/llm"),
        ("http://user:pw@gpu.example.test:11500", "http://user:pw@gpu.example.test:11500"),  # pragma: allowlist secret
        ("http://127.0.0.1:11434", "http://127.0.0.1:11434"),  # the shipped default is a choice for a route
        ("user:pw@gpu.example.test", "http://user:pw@gpu.example.test:11434"),  # pragma: allowlist secret
    ],
)
def test_a_typed_gpu_endpoint_serves_its_models(monkeypatch, dialed, typed, dialled):
    """#23916: ``host:port`` had no scheme, so chat dropped it and sent the model to the default, silently."""
    dialed(_GATEWAY)
    monkeypatch.setattr(ssot_config.port, "ollama", 11434)
    reader = _gpu_reader(typed)

    assert reader.get_ollama_endpoint_for_model("big:model") == dialled
    assert reader.get_ollama_endpoint_for_model("small:model") == _GATEWAY


@pytest.mark.parametrize(
    "typed", ["", "ftp://gpu.example.test", "gpu.example.test:port", "0.0.0.0:11434", ":11434", "http://0.0.0.0:11434"]
)
def test_an_unusable_gpu_endpoint_leaves_the_model_on_the_default(dialed, typed):
    dialed(_GATEWAY)

    assert _gpu_reader(typed).get_ollama_endpoint_for_model("big:model") == _GATEWAY


@pytest.mark.parametrize(("gpu", "dialled"), [("", _GATEWAY), ("gpu.example.test", "http://gpu.example.test:11434")])
def test_an_empty_entry_in_gpu_models_is_ignored(dialed, gpu, dialled):
    """#23916: the list is read with no ``gpu_endpoint`` too, and an empty item raised for every model."""
    dialed(_GATEWAY)
    reader = _Reader({"ollama": {"gpu_endpoint": gpu, "gpu_models": [None, "", "Big:Model"]}})

    assert reader.get_ollama_endpoint_for_model("big:model") == dialled
    assert reader.get_ollama_endpoint_for_model("small:model") == _GATEWAY


@pytest.mark.parametrize("key", ["flat", "legacy"])
def test_llmservice_dials_what_the_chat_turn_dials(monkeypatch, dialed, key):
    """#23916: ``LLMService``'s provider took the SSOT address only, so ``config.yaml`` did not reach it."""
    dialed(_SHIPPED)
    typed = "http://typed.example.test:11500"
    llm = (
        {"ollama": {"endpoint": typed}} if key == "flat" else {"local": {"providers": {"ollama": {"endpoint": typed}}}}
    )
    reader = _Reader(llm)
    monkeypatch.setattr(bootstrap, "get_config_manager", lambda: reader)
    monkeypatch.setattr(llm_handler, "provide_config_manager", lambda: reader)
    registered = []

    bootstrap._register_local(SimpleNamespace(register=registered.append), [])

    chat = llm_handler.LLMHandlerMixin()._get_ollama_endpoint_for_model("small:model")
    assert ollama_generate_url(registered[0].resolved_base_url()) == chat == f"{typed}/api/generate"


def _stand_in(monkeypatch, name, **attributes):
    module = ModuleType(name)
    module.__dict__.update(attributes)
    monkeypatch.setitem(sys.modules, name, module)


def _adapters_registered_at_startup(monkeypatch, get_manager):
    """What ``_init_llm_adapters`` registers, with everything around the Ollama adapter stood in."""
    lifespan = importlib.import_module("initialization.lifespan")
    registered = []
    registry = SimpleNamespace(register=registered.append, list_adapters=lambda: registered)
    others = dict.fromkeys(("AnthropicAdapter", "GroqAdapter", "OpenAIAdapter"), object)
    _stand_in(monkeypatch, "llm_shared.adapters", OllamaAdapter=lambda adapter_config: adapter_config, **others)
    _stand_in(monkeypatch, "llm_shared.adapters.base", AdapterConfig=SimpleNamespace)
    _stand_in(monkeypatch, "llm_shared.adapters.registry", get_adapter_registry=lambda: registry)
    _stand_in(monkeypatch, "services.provider_key_process_init", hydrate_this_process=lambda: None)
    _stand_in(
        monkeypatch,
        "services.provider_key_vault",
        registration_refusal=lambda _what: nullcontext(),
        resolve_provider_key=lambda _name, _fallback: None,
    )
    monkeypatch.setattr(lifespan, "get_config_manager", get_manager)
    asyncio.run(lifespan._init_llm_adapters())
    return registered


def test_the_registrations_fall_back_to_the_ssot_address_when_config_yaml_is_unreadable(monkeypatch, dialed):
    """#23916: the provider and the adapter registration both go ahead, on the SSOT's address."""
    dialed(_GATEWAY)

    def broken():
        raise OSError("config.yaml unreadable")

    monkeypatch.setattr(bootstrap, "get_config_manager", broken)
    providers = []

    bootstrap._register_local(SimpleNamespace(register=providers.append), [])
    adapters = _adapters_registered_at_startup(monkeypatch, broken)

    assert ollama_generate_url(providers[0].resolved_base_url()) == ollama_generate_url(_GATEWAY)
    assert [adapter.settings for adapter in adapters] == [{"base_url": _GATEWAY}]
