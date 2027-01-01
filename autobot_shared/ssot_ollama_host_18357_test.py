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
from autobot_shared.ssot_ollama_host import OllamaAddressSettings, chosen_ollama_host
from autobot_shared.ssot_ollama_host import logger as resolver_logger

_VARIABLES = (
    "AUTOBOT_OLLAMA_ENDPOINT",
    "AUTOBOT_OLLAMA_URL",
    "AUTOBOT_OLLAMA_HOST",
    "AUTOBOT_OLLAMA_PORT",
    "OLLAMA_HOST",
    "OLLAMA_URL",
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
        ("https://ollama.example.test", "127.0.0.1", "https://ollama.example.test:443"),  # a gateway is not a node
        ("https://ollama.example.test:8443/llm", "127.0.0.1", "https://ollama.example.test:8443/llm"),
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


@pytest.mark.parametrize(("written", "chosen"), [("", False), ("  ", False), ("127.0.0.1", True)])
def test_a_blank_host_is_the_default_and_not_a_choice(monkeypatch, written, chosen):
    monkeypatch.setenv("AUTOBOT_OLLAMA_HOST", written)
    vm = VMConfig(_env_file=None)

    assert (vm.ollama, "ollama" in vm.model_fields_set) == ("127.0.0.1", chosen)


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


#: inputs -> (URL dialed, node host, node port)
_CONTRACT = [
    ({}, "http://127.0.0.1:11434", "127.0.0.1", 11434),
    ({"AUTOBOT_OLLAMA_URL": "node.example.test"}, "http://node.example.test:11434", "node.example.test", 11434),
    (
        {"AUTOBOT_OLLAMA_URL": "node.example.test", "AUTOBOT_OLLAMA_PORT": "21434"},
        "http://node.example.test:21434",
        "node.example.test",
        21434,
    ),
    ({"AUTOBOT_OLLAMA_URL": "http://node.example.test"}, "http://node.example.test:80", "127.0.0.1", 11434),
    ({"AUTOBOT_OLLAMA_URL": "node.example.test:21434"}, "http://node.example.test:21434", "127.0.0.1", 11434),
    (
        {"AUTOBOT_OLLAMA_ENDPOINT": "https://gw.example.test/llm"},
        "https://gw.example.test:443/llm",
        "127.0.0.1",
        11434,
    ),
    (
        {"AUTOBOT_OLLAMA_ENDPOINT": "https://gw.example.test/llm", "AUTOBOT_OLLAMA_HOST": "node.example.test"},
        "https://gw.example.test:443/llm",
        "node.example.test",
        11434,
    ),
    ({"OLLAMA_HOST": "node.example.test:21434"}, "http://node.example.test:21434", "node.example.test", 21434),
    ({"OLLAMA_HOST": "https://gw.example.test:8443/llm"}, "https://gw.example.test:8443/llm", "127.0.0.1", 11434),
    ({"OLLAMA_HOST": "0.0.0.0:21434"}, "http://127.0.0.1:21434", "127.0.0.1", 21434),
]


@pytest.mark.parametrize(("env", "url", "host", "port"), _CONTRACT, ids=[str(i) for i in range(len(_CONTRACT))])
def test_the_url_is_the_winner_and_vm_and_port_are_the_node(monkeypatch, env, url, host, port):
    config = _config(monkeypatch, **env)

    assert (config.ollama_url, config.vm.ollama, config.port.ollama) == (url, host, port)
    assert config.llm.get_ollama_endpoint_for_model("any:model") == url
    assert config.llm.get_endpoint_for_provider("ollama") == url


@pytest.mark.parametrize("variable", ["AUTOBOT_OLLAMA_ENDPOINT", "AUTOBOT_OLLAMA_URL", "OLLAMA_HOST"])
def test_credentials_are_dropped_from_the_url_and_reported_without_them(monkeypatch, caplog, variable):
    reset_log_once(resolver_logger)
    value = "http://someone:" + "not-a-real-value" + "@node.example.test:21434"
    with caplog.at_level(logging.WARNING, logger=resolver_logger.name):
        config = _config(monkeypatch, **{variable: value})

    assert config.ollama_url == "http://node.example.test:21434"
    messages = [r.getMessage() for r in caplog.records if r.name == resolver_logger.name]
    assert len(messages) == 1 and variable in messages[0] and "not supported" in messages[0]
    assert "not-a-real-value" not in messages[0] and "someone" not in messages[0]


@pytest.mark.parametrize(
    ("value", "host"),
    [
        ("::1", "[::1]"),
        ("http://box.example.test", "box.example.test"),
        ("box.example.test:21434", "box.example.test"),
    ],
)
def test_the_autobot_host_is_read_through_the_same_parser(monkeypatch, value, host):
    config = _config(monkeypatch, AUTOBOT_OLLAMA_HOST=value)

    assert (config.vm.ollama, config.ollama_url) == (host, f"http://{host}:11434")


def test_an_unusable_autobot_host_is_ignored_and_logged_once(monkeypatch, caplog):
    reset_log_once(resolver_logger)
    with caplog.at_level(logging.WARNING, logger=resolver_logger.name):
        for _ in range(2):
            config = _config(monkeypatch, AUTOBOT_OLLAMA_HOST="ftp://box.example.test", OLLAMA_HOST="old.example.test")

    assert config.ollama_url == "http://old.example.test:11434"
    messages = [r.getMessage() for r in caplog.records if r.name == resolver_logger.name]
    assert len(messages) == 1 and "AUTOBOT_OLLAMA_HOST" in messages[0]


def test_an_explicit_gpu_endpoint_still_wins_for_its_model(monkeypatch):
    monkeypatch.setenv("AUTOBOT_OLLAMA_GPU_ENDPOINT", "http://gpu.example.test:11434")
    monkeypatch.setenv("AUTOBOT_OLLAMA_GPU_MODELS", "big:model")
    config = _config(monkeypatch, AUTOBOT_OLLAMA_HOST="node.example.test")

    assert config.get_ollama_url_for_model("big:model") == "http://gpu.example.test:11434"
    assert config.get_ollama_url_for_model("small:model") == "http://node.example.test:11434"


@pytest.mark.parametrize(
    ("legacy", "autobot_port", "dialed", "node_port"),
    [
        ("node.example.test:21434", "11434", 21434, 21434),  # the shipped default does not replace a written port
        ("https://node.example.test", "11434", 443, 11434),  # the scheme's port is dialed, but is not a node's
        ("node.example.test:21434", "31434", 31434, 31434),
        ("node.example.test", "11434", 11434, 11434),
    ],
)
def test_the_legacy_port_wins_over_a_default_autobot_port_only(monkeypatch, legacy, autobot_port, dialed, node_port):
    config = _config(monkeypatch, OLLAMA_HOST=legacy, AUTOBOT_OLLAMA_PORT=autobot_port)

    assert (urlsplit(config.ollama_url).port, config.port.ollama) == (dialed, node_port)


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
        ("http://[::1]:11434", "http://host.example.test:11434"),
        ("http://node.example.test", "http://node.example.test:80"),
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


@pytest.mark.parametrize(
    ("legacy", "autobot_port", "url"),
    [
        ("http://0.0.0.0", "11434", "http://127.0.0.1:80"),  # the port the scheme implies, as for a dialable host
        ("http://[::]", "11434", "http://127.0.0.1:80"),
        ("https://0.0.0.0", "11434", "https://127.0.0.1:443"),
        ("http://0.0.0.0", "31434", "http://127.0.0.1:31434"),  # a non-default AUTOBOT_OLLAMA_PORT still wins
        ("0.0.0.0", "11434", "http://127.0.0.1:11434"),  # no scheme, no port
    ],
)
def test_a_bind_all_legacy_url_keeps_the_port_it_implies(monkeypatch, legacy, autobot_port, url):
    config = _config(monkeypatch, OLLAMA_HOST=legacy, AUTOBOT_OLLAMA_PORT=autobot_port)

    assert (config.ollama_url, config.vm.ollama) == (url, "127.0.0.1")


@pytest.mark.parametrize(
    ("written", "chosen"), [("127.0.0.1", "127.0.0.1"), ("node.example.test", "node.example.test"), ("  ", None)]
)
def test_the_chosen_host_is_remembered_from_the_process_environment(monkeypatch, written, chosen):
    assert chosen_ollama_host(_config(monkeypatch, AUTOBOT_OLLAMA_HOST=written)) == chosen


@pytest.mark.parametrize(("line", "chosen"), [("127.0.0.1", "127.0.0.1"), ("", None)])
def test_the_chosen_host_is_remembered_from_an_env_file(monkeypatch, tmp_path, line, chosen):
    for name in _VARIABLES:
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env"
    env.write_text(f"AUTOBOT_OLLAMA_HOST={line}\n", encoding="utf-8")

    config = AutoBotConfig(
        _env_file=None,
        vm=VMConfig(_env_file=env),
        port=PortConfig(_env_file=None),
        llm=LLMConfig(_env_file=None),
        ollama_inputs=OllamaAddressSettings(_env_file=None),
    )

    assert chosen_ollama_host(config) == chosen


_LEGACY = "http://legacy.example.test:11434"


@pytest.mark.parametrize(
    ("env", "url"),
    [
        ({"OLLAMA_URL": _LEGACY}, _LEGACY),
        ({"OLLAMA_URL": _LEGACY, "AUTOBOT_OLLAMA_HOST": "node.example.test"}, "http://node.example.test:11434"),
        ({"OLLAMA_URL": _LEGACY, "OLLAMA_HOST": "bind.example.test"}, _LEGACY),
        (
            {"OLLAMA_URL": _LEGACY, "AUTOBOT_OLLAMA_URL": "http://url.example.test:11434"},
            "http://url.example.test:11434",
        ),
        (
            {"OLLAMA_URL": "http://127.0.0.1:11434", "OLLAMA_HOST": "bind.example.test"},
            "http://bind.example.test:11434",
        ),
        (
            {"OLLAMA_URL": "ftp://legacy.example.test", "OLLAMA_HOST": "bind.example.test"},
            "http://bind.example.test:11434",
        ),
    ],
)
def test_the_legacy_ollama_url_ranks_below_an_explicit_host_and_above_ollama_host(monkeypatch, env, url):
    assert _config(monkeypatch, **env).ollama_url == url


@pytest.mark.parametrize(
    ("legacy_url", "node"),
    [(_LEGACY, "legacy.example.test"), ("https://gw.example.test/llm", "127.0.0.1")],
)
def test_the_legacy_ollama_url_names_the_node_only_when_it_is_a_node(monkeypatch, legacy_url, node):
    assert _config(monkeypatch, OLLAMA_URL=legacy_url).vm.ollama == node


@pytest.mark.parametrize("field", ["llamaindex_llm_endpoint", "llamaindex_embedding_endpoint"])
@pytest.mark.parametrize(
    "written, expected",
    [
        (None, "http://node.example.test:11434"),
        ("http://127.0.0.1:11434", "http://node.example.test:11434"),
        ("http://vectors.example.test:7", "http://vectors.example.test:7"),
    ],
)
def test_a_knowledge_endpoint_nobody_chose_takes_the_resolved_address(monkeypatch, field, written, expected):
    name = "AUTOBOT_" + field.upper()
    monkeypatch.delenv(name, raising=False)
    env = {"AUTOBOT_OLLAMA_HOST": "node.example.test"} | ({name: written} if written else {})

    assert getattr(_config(monkeypatch, **env).llm, field) == expected
