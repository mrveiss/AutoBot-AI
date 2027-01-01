# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The address a deployment task is told is the one the env file's backend dials (#18357)."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]


def _ask(env_text: str, *flags: str, **ambient: str) -> tuple[int, str]:
    done = subprocess.run(
        [sys.executable, "-m", "autobot_shared.ssot_ollama_env_file", *flags],
        input=env_text,
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(_ROOT), **ambient},
        cwd=_ROOT,
    )
    return done.returncode, done.stdout.strip()


@pytest.mark.parametrize(
    "env_text, url",
    [
        ("AUTOBOT_OLLAMA_HOST=llm-node\nAUTOBOT_OLLAMA_PORT=9\n", "http://llm-node:9"),
        (
            'export AUTOBOT_OLLAMA_URL="https://user:secret@llm-node/api"\r\n',  # pragma: allowlist secret
            "https://llm-node:443",
        ),
        ("AUTOBOT_OLLAMA_HOST=llm-node\nAUTOBOT_OLLAMA_ENDPOINT=http://gateway:7/ollama\n", "http://gateway:7/ollama"),
        ("OTHER=1\n", "http://127.0.0.1:11434"),
    ],
)
def test_the_answer_follows_the_one_precedence(env_text, url):
    assert _ask(env_text) == (0, url)


@pytest.mark.parametrize(
    "setting, url",
    [
        ("", "http://llm-node:11434"),
        ("AUTOBOT_LLAMAINDEX_EMBEDDING_ENDPOINT=http://127.0.0.1:11434\n", "http://llm-node:11434"),
        (
            "AUTOBOT_LLAMAINDEX_EMBEDDING_ENDPOINT=http://user:secret@vectors:7\n",  # pragma: allowlist secret
            "http://vectors:7",
        ),
    ],
)
def test_the_embedding_answer_is_the_knowledge_bases_server(setting, url):
    assert _ask(f"AUTOBOT_OLLAMA_HOST=llm-node\n{setting}", "--embedding") == (0, url)


def test_a_kept_embedding_endpoint_without_a_scheme_has_no_answer():
    env_text = "AUTOBOT_OLLAMA_PORT=9\nAUTOBOT_LLAMAINDEX_EMBEDDING_ENDPOINT=vectors\n"

    code, out = _ask(env_text, "--embedding")

    assert code != 0 and out == ""


def test_a_reference_in_the_embedding_endpoint_has_no_answer():
    code, out = _ask("AUTOBOT_LLAMAINDEX_EMBEDDING_ENDPOINT=http://${NODE}:7\n", "--embedding")

    assert code != 0 and out == ""


def test_only_the_given_file_counts():
    answer = _ask("AUTOBOT_OLLAMA_HOST=llm-node\n", AUTOBOT_OLLAMA_URL="http://elsewhere:1")

    assert answer == (0, "http://llm-node:11434")


@pytest.mark.parametrize("reference", ["${CALLER_NODE}", "'$CALLER_NODE'", "http://${CALLER_NODE}:9"])
def test_an_address_with_a_reference_in_it_has_no_answer(reference):
    code, out = _ask(f"AUTOBOT_OLLAMA_HOST={reference}\n", CALLER_NODE="elsewhere")

    assert code != 0 and out == ""


def test_a_dollar_in_another_setting_changes_nothing():
    answer = _ask("OTHER=a$b\nAUTOBOT_OLLAMA_HOST=llm-node\n")

    assert answer == (0, "http://llm-node:11434")


def test_a_comment_after_another_setting_or_in_quotes_changes_nothing():
    answer = _ask('OTHER=1 # note\nAUTOBOT_OLLAMA_HOST="llm-node" # note\n')

    assert answer == (0, "http://llm-node:11434")


@pytest.mark.parametrize(
    "env_text",
    [
        "",
        "# nothing set\n",
        "AUTOBOT_OLLAMA_PORT=not-a-port\n",
        'AUTOBOT_OLLAMA_HOST="llm-node\nOTHER=1\n',
        "AUTOBOT_OLLAMA_HOST=llm-node # the service manager keeps this note in the value\n",
    ],
)
def test_no_answer_is_no_output(env_text):
    code, out = _ask(env_text)

    assert code != 0 and out == ""


def test_a_service_file_has_no_answer_for_an_exported_address():
    env_text = "AUTOBOT_OLLAMA_HOST=llm-node\n\n# note\nexport AUTOBOT_OLLAMA_URL=http://other:9\n"

    code, out = _ask(env_text, "--service-env")

    assert code != 0 and out == ""
    assert _ask(env_text) == (0, "http://other:9")  # a shell's .env: export lines count
    assert _ask("export OTHER=1\nAUTOBOT_OLLAMA_HOST=llm-node\n", "--service-env") == (0, "http://llm-node:11434")
