# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Ollama host has one home, and an ``OLLAMA_HOST``-only installation keeps its host (#18357)."""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

import pytest

from autobot_shared.logging_once import reset_log_once
from autobot_shared.ssot_config import AutoBotConfig, LLMConfig, PortConfig, VMConfig
from autobot_shared.ssot_ollama_host import OllamaAddressSettings
from autobot_shared.ssot_ollama_host import logger as resolver_logger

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


_EVERY_INPUT = [
    {},
    {"AUTOBOT_OLLAMA_ENDPOINT": "https://node.example.test/gateway/"},
    {"AUTOBOT_OLLAMA_URL": "node.example.test:21434"},
    {"AUTOBOT_OLLAMA_HOST": "node.example.test", "AUTOBOT_OLLAMA_PORT": "21434"},
    {"OLLAMA_HOST": "https://node.example.test"},
    {"OLLAMA_HOST": "0.0.0.0:21434"},
]


@pytest.mark.parametrize("env", _EVERY_INPUT, ids=lambda env: "+".join(env) or "nothing")
def test_every_reader_of_the_address_agrees_with_the_url(monkeypatch, env):
    config = _config(monkeypatch, **env)
    url = urlsplit(config.ollama_url)

    assert (url.hostname, url.port) == (config.vm.ollama, config.port.ollama)
    assert config.llm.get_ollama_endpoint_for_model("any:model") == config.ollama_url
    assert config.llm.get_endpoint_for_provider("ollama") == config.ollama_url


def test_an_explicit_gpu_endpoint_still_wins_for_its_model(monkeypatch):
    monkeypatch.setenv("AUTOBOT_OLLAMA_GPU_ENDPOINT", "http://gpu.example.test:11434")
    monkeypatch.setenv("AUTOBOT_OLLAMA_GPU_MODELS", "big:model")
    config = _config(monkeypatch, AUTOBOT_OLLAMA_HOST="node.example.test")

    assert config.get_ollama_url_for_model("big:model") == "http://gpu.example.test:11434"
    assert config.get_ollama_url_for_model("small:model") == "http://node.example.test:11434"


@pytest.mark.parametrize(
    ("legacy", "autobot_port", "port"),
    [
        ("node.example.test:21434", "11434", 21434),  # the shipped default does not replace a written port
        ("https://node.example.test", "11434", 443),  # nor the port the scheme implies
        ("node.example.test:21434", "31434", 31434),
        ("node.example.test", "11434", 11434),
    ],
)
def test_the_legacy_port_wins_over_a_default_autobot_port_only(monkeypatch, legacy, autobot_port, port):
    config = _config(monkeypatch, OLLAMA_HOST=legacy, AUTOBOT_OLLAMA_PORT=autobot_port)

    assert config.port.ollama == port


@pytest.mark.parametrize("variable", ["AUTOBOT_OLLAMA_ENDPOINT", "AUTOBOT_OLLAMA_URL"])
@pytest.mark.parametrize(
    ("value", "url"),
    [
        ("node.example.test", "http://node.example.test:11434"),
        ("node.example.test:21434/", "http://node.example.test:21434"),
        ("http://node.example.test:21434/api", "http://node.example.test:21434"),
        ("http://node.example.test:21434/api/generate", "http://node.example.test:21434"),
        ("HTTPS://node.example.test/llm/api/", "https://node.example.test:443/llm"),
        ("ftp://node.example.test", "http://host.example.test:11434"),
        ("http://node.example.test:not-a-port", "http://host.example.test:11434"),
        ("http://localhost:11434/api/generate", "http://host.example.test:11434"),  # a shipped default
    ],
)
def test_the_url_and_the_endpoint_are_normalised_the_same_way(monkeypatch, variable, value, url):
    config = _config(monkeypatch, **{variable: value, "AUTOBOT_OLLAMA_HOST": "host.example.test"})

    assert config.ollama_url == url


def test_an_ignored_value_is_logged_once_without_its_credentials(monkeypatch, caplog):
    reset_log_once(resolver_logger)
    value = "ftp://someone:" + "not-a-real-value" + "@node.example.test"
    with caplog.at_level(logging.WARNING, logger=resolver_logger.name):
        _config(monkeypatch, AUTOBOT_OLLAMA_URL=value)
        _config(monkeypatch, AUTOBOT_OLLAMA_URL=value)

    messages = [r.getMessage() for r in caplog.records if r.name == resolver_logger.name]
    assert len(messages) == 1 and "AUTOBOT_OLLAMA_URL" in messages[0]
    assert "not-a-real-value" not in messages[0] and "someone" not in messages[0]
