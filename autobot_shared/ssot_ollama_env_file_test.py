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


def _ask(env_text: str, **ambient: str) -> tuple[int, str]:
    done = subprocess.run(
        [sys.executable, "-m", "autobot_shared.ssot_ollama_env_file"],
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


def test_only_the_given_file_counts():
    answer = _ask("AUTOBOT_OLLAMA_HOST=llm-node\n", AUTOBOT_OLLAMA_URL="http://elsewhere:1")

    assert answer == (0, "http://llm-node:11434")


def test_a_reference_is_not_filled_in_from_the_callers_environment():
    _, out = _ask("AUTOBOT_OLLAMA_HOST=${CALLER_NODE}\n", CALLER_NODE="elsewhere")

    assert "elsewhere" not in out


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
