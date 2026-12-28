# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The backend's fallback model server and embedding model are defined once (#19876).

The address was written in four files that feed ``backend.env.j2``. Changing one of them made the deploy ask one
server which models it holds while the backend called another. ``_shared/vars/ollama_defaults.yml`` is the one home;
``resolve_models.yml`` loads it, and ``backend_models_resolved_for_the_server_19731_test.py`` checks that every render
of the template includes that file first.
"""

from __future__ import annotations

import re

import pytest
import yaml
from repo_tests._paths import repo_root

from autobot_shared.ssot_config import DEFAULT_EMBEDDING_MODEL, PortConfig, VMConfig
from tools.lint._comment_syntax import strip_trailing_comment

_ANSIBLE = "autobot-slm-backend/ansible"
_HOME = f"{_ANSIBLE}/_shared/vars/ollama_defaults.yml"
_RESOLVE = f"{_ANSIBLE}/roles/backend/tasks/resolve_models.yml"
#: Every file that takes part in reading, checking or writing the backend's model server settings.
_READERS = (
    f"{_ANSIBLE}/_shared/tasks/read_deployed_embedding_model.yml",
    f"{_ANSIBLE}/playbooks/vars/backend-env.yml",
    f"{_ANSIBLE}/roles/backend/defaults/main.yml",
    f"{_ANSIBLE}/roles/backend/templates/backend.env.j2",
    _RESOLVE,
)


#: A setting with a literal of its own behind ``default(``: quoted, or a number.
_LITERAL_FALLBACK = re.compile(
    r"(?:ollama_host|ollama_port|embedding_model) *\| *default\( *(?:['\"][A-Za-z0-9]|[0-9])"
)


def _load(rel: str):
    return yaml.safe_load((repo_root() / rel).read_text(encoding="utf-8"))


def respelled(text: str) -> list[str]:
    """Code lines that state a fallback themselves: today's port or model, or any literal beside one of the settings."""
    home = _load(_HOME)
    values = (str(home["ollama_default_port"]), home["ollama_default_embedding_model"].partition(":")[0])
    lines = (strip_trailing_comment(line, ("#", "{#")) for line in text.splitlines())
    return [line.strip() for line in lines if any(value in line for value in values) or _LITERAL_FALLBACK.search(line)]


@pytest.mark.parametrize("rel", _READERS)
def test_no_reader_states_a_fallback_itself(rel: str) -> None:
    found = respelled((repo_root() / rel).read_text(encoding="utf-8"))
    assert not found, f"{rel}: use the variables of {_HOME} (#19876): {found}"


@pytest.mark.parametrize(
    "line",
    [
        "AUTOBOT_OLLAMA_HOST={{ backend_ollama_host | default('127.0.0.1') }}",
        "url: \"{{ backend_ollama_host | default('node') }}\"",
        "AUTOBOT_OLLAMA_PORT={{ backend_ollama_port | default(11434) }}",
        "AUTOBOT_OLLAMA_PORT={{ backend_ollama_port | default(12000) }}",
        "AUTOBOT_EMBEDDING_MODEL={{ backend_embedding_model | default('other-embed:latest', true) }}",
        "AUTOBOT_EMBEDDING_MODEL={{ backend_embedding_model | default('nomic-embed-text:latest', true) }}",
    ],
)
def test_a_second_spelling_is_flagged(line: str) -> None:
    assert respelled(line) == [line]


def test_the_variables_and_prose_are_not_flagged() -> None:
    assert respelled("H={{ backend_ollama_host | default(ollama_default_host) }}\n# the server on 11434\n") == []


def test_the_shared_file_is_loaded_before_the_first_read() -> None:
    first = _load(_RESOLVE)[0]
    assert first["ansible.builtin.include_vars"]["file"].endswith("_shared/vars/ollama_defaults.yml")
    assert "when" not in first and set(first["tags"]) == {"backend", "config", "env"}


def test_the_values_are_the_platforms_own_defaults() -> None:
    home = _load(_HOME)
    assert home["ollama_default_host"] == VMConfig.model_fields["ollama"].default
    assert home["ollama_default_port"] == PortConfig.model_fields["ollama"].default
    assert home["ollama_default_embedding_model"] == DEFAULT_EMBEDDING_MODEL
    pulled = _load(f"{_ANSIBLE}/roles/agent_config/defaults/main.yml")["ollama_embedding_model"]
    assert pulled == DEFAULT_EMBEDDING_MODEL, "an install must pull the model the backend falls back to"
