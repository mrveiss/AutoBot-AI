# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Ollama host has one home, and an ``OLLAMA_HOST``-only installation keeps its host (#18357)."""

from __future__ import annotations

import pytest

from autobot_shared.ssot_config import AutoBotConfig, LLMConfig, PortConfig, VMConfig
from autobot_shared.ssot_ollama_host import OllamaAddressSettings

_VARIABLES = (
    "AUTOBOT_OLLAMA_ENDPOINT",
    "AUTOBOT_OLLAMA_URL",
    "AUTOBOT_OLLAMA_HOST",
    "AUTOBOT_OLLAMA_PORT",
    "OLLAMA_HOST",
)


def _config(monkeypatch: pytest.MonkeyPatch, **env: str) -> AutoBotConfig:
    """A config built from *env* alone: no inherited variable and no ``.env`` file."""
    for name in _VARIABLES:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return AutoBotConfig(
        _env_file=None,
        vm=VMConfig(_env_file=None),
        port=PortConfig(_env_file=None),
        llm=LLMConfig(_env_file=None),
        ollama_inputs=OllamaAddressSettings(_env_file=None),
    )


@pytest.mark.parametrize(
    ("legacy", "host", "url"),
    [
        ("ollama.example.test", "ollama.example.test", "http://ollama.example.test:11434"),
        ("ollama.example.test:21434", "ollama.example.test", "http://ollama.example.test:21434"),
        ("http://ollama.example.test:21434/", "ollama.example.test", "http://ollama.example.test:21434"),
        ("https://ollama.example.test", "ollama.example.test", "https://ollama.example.test:443"),
        ("https://ollama.example.test:8443/llm", "ollama.example.test", "https://ollama.example.test:8443/llm"),
    ],
)
def test_a_legacy_only_installation_keeps_its_host(monkeypatch, legacy, host, url):
    config = _config(monkeypatch, OLLAMA_HOST=legacy)

    assert (config.vm.ollama, config.ollama_url) == (host, url)


@pytest.mark.parametrize(
    ("legacy", "url"),
    [
        ("0.0.0.0", "http://127.0.0.1:11434"),
        ("0.0.0.0:21434", "http://127.0.0.1:21434"),
        ("[::]:21434", "http://127.0.0.1:21434"),
        (":21434", "http://127.0.0.1:21434"),
        ("ollama.example.test:not-a-port", "http://127.0.0.1:11434"),
    ],
)
def test_a_bind_address_is_never_dialed(monkeypatch, legacy, url):
    config = _config(monkeypatch, OLLAMA_HOST=legacy)

    assert (config.vm.ollama, config.ollama_url) == ("127.0.0.1", url)


@pytest.mark.parametrize("primary", ["primary.example.test", "127.0.0.1"])
def test_the_autobot_host_beats_the_legacy_name(monkeypatch, primary):
    config = _config(monkeypatch, AUTOBOT_OLLAMA_HOST=primary, OLLAMA_HOST="https://legacy.example.test:8443")

    assert (config.vm.ollama, config.ollama_url) == (primary, f"http://{primary}:11434")


@pytest.mark.parametrize("primary", ["", "   ", "0.0.0.0"])
def test_a_blank_or_bind_all_autobot_host_does_not_hide_the_legacy_one(monkeypatch, primary):
    config = _config(monkeypatch, AUTOBOT_OLLAMA_HOST=primary, OLLAMA_HOST="legacy.example.test")

    assert config.ollama_url == "http://legacy.example.test:11434"


def test_an_explicit_autobot_port_beats_the_legacy_port(monkeypatch):
    config = _config(monkeypatch, OLLAMA_HOST="ollama.example.test:21434", AUTOBOT_OLLAMA_PORT="31434")

    assert config.ollama_url == "http://ollama.example.test:31434"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://url.example.test:21434", "http://url.example.test:21434"),
        ("http://127.0.0.1:11434", "http://host.example.test:11434"),  # the shipped default is not a choice
        ("http://0.0.0.0:11434", "http://host.example.test:11434"),
        ("", "http://host.example.test:11434"),
    ],
)
def test_the_autobot_url_beats_the_host_only_when_it_names_a_node(monkeypatch, url, expected):
    config = _config(monkeypatch, AUTOBOT_OLLAMA_URL=url, AUTOBOT_OLLAMA_HOST="host.example.test")

    assert config.ollama_url == expected


def test_a_configured_endpoint_still_wins(monkeypatch):
    config = _config(
        monkeypatch,
        AUTOBOT_OLLAMA_ENDPOINT="http://endpoint.example.test:11434",
        AUTOBOT_OLLAMA_URL="http://url.example.test:11434",
    )

    assert config.ollama_url == "http://endpoint.example.test:11434"
