# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The backend readers of the Ollama address dial ``config.ollama_url`` (#18357)."""

from __future__ import annotations

import socket
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from agents.overseer import command_explanation_service, overseer_agent
from autobot_shared.ssot_config import config as ssot_config
from config.defaults import get_default_config
from config.model_config import ModelConfigMixin
from config.service_config import ServiceConfigMixin
from utils.system_validator import SystemValidator

_SHIPPED = "http://127.0.0.1:11434"
_GATEWAY = "https://gateway.example.test:443/llm"


@pytest.fixture
def dialed(monkeypatch):
    """Set ``config.ollama_url`` for one test."""

    def _set(url: str) -> str:
        monkeypatch.setattr(ssot_config.llm, "ollama_endpoint", url)
        return url

    return _set


class _Reader(ModelConfigMixin, ServiceConfigMixin):
    """The two config mixins over a flat mapping standing in for ``config.yaml``."""

    def __init__(self, values=None, host="127.0.0.1"):
        self.values, self.host = values or {}, host

    def get_nested(self, path, default=None):
        return self.values.get(path, default)

    def get_host(self, service):
        return self.host

    def get_port(self, service):
        return 11434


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
    reader = _Reader({"backend.llm.ollama.endpoint": stored})

    assert reader.get_ollama_endpoint_for_model("small:model") == _GATEWAY
    assert reader._resolve_ollama_endpoint({"ollama": {"endpoint": stored}}) == _GATEWAY


def test_a_config_yaml_endpoint_a_person_set_still_wins(dialed):
    dialed(_GATEWAY)
    stored = "http://typed.example.test:11434"
    reader = _Reader({"backend.llm.ollama.endpoint": stored})

    assert reader.get_ollama_endpoint_for_model("small:model") == stored
    assert reader._resolve_ollama_endpoint({"ollama": {"endpoint": stored}}) == stored


def test_the_infrastructure_host_applies_only_when_no_variable_names_an_address(dialed):
    reader = _Reader(host="infra.example.test")
    dialed(_SHIPPED)
    assert reader._resolve_default_ollama_endpoint() == "http://infra.example.test:11434"
    dialed(_GATEWAY)
    assert reader._resolve_default_ollama_endpoint() == _GATEWAY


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
