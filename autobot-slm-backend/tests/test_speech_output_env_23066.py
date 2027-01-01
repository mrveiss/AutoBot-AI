# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23066: the backend environment names the speech worker as the speech output exactly where one was deployed, so
an update does not silence an install that speaks; elsewhere the line is written empty."""

from pathlib import Path

import jinja2
import pytest

_TEMPLATE = Path(__file__).resolve().parents[1] / "ansible" / "roles" / "backend" / "templates" / "backend.env.j2"
_NAME = "AUTOBOT_SPEECH_OUTPUT_PROVIDER="


def _rendered(**facts) -> str:
    """The value of the line, from the template's own block."""
    text = _TEMPLATE.read_text(encoding="utf-8")
    start = text.index("{% set _speech = ")
    end = text.index("\n", text.index("\n" + _NAME) + 1)
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True)
    lines = env.from_string(text[start:end]).render(**facts).splitlines()
    (line,) = [line for line in lines if line.startswith(_NAME)]
    return line[len(_NAME) :]


def _fleet(**roles) -> dict:
    return {"groups": {"all": ["backend", "other"]}, "hostvars": {"backend": {}, "other": roles}}


@pytest.mark.parametrize(
    "facts",
    [
        {"tts_host": "10.0.0.9"},
        _fleet(node_roles=["autobot-tts-worker"]),
        _fleet(node_roles=["tts-worker"]),
        _fleet(services=["tts-worker"]),
    ],
    ids=["wizard", "registry role", "short role name", "static inventory service"],
)
def test_a_deployed_speech_worker_is_the_speech_output(facts):
    assert _rendered(**facts) == "local"


@pytest.mark.parametrize("facts", [{}, _fleet(node_roles=["backend"])], ids=["no inventory", "no worker"])
def test_without_a_speech_worker_the_line_is_written_empty(facts):
    assert _rendered(**facts) == ""
