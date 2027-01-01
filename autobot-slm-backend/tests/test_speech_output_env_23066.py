# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23066: the backend environment names the speech worker as the speech output exactly where one was deployed, so
an update does not silence an install that speaks; elsewhere the line is written empty."""

from pathlib import Path
from types import SimpleNamespace

import jinja2
import pytest
import yaml

from services.provision_inventory import PROVISION_TARGET, build_provision_inventory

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


def _node(name: str, roles: list, detected: list | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        node_id=name,
        hostname=name,
        ip_address=f"{name}.example.test",
        ssh_user="svc",
        ssh_port=22,
        roles=roles,
        detected_roles=detected or [],
    )


@pytest.mark.parametrize(
    ("fleet", "value"),
    [
        ([_node("app", ["backend", "tts-worker"])], "local"),
        ([_node("app", ["backend"], ["autobot-tts-worker"])], "local"),
        ([_node("app", ["backend"]), _node("voice", ["tts-worker"])], "local"),
        ([_node("app", ["backend"])], ""),
    ],
    ids=["assigned on the node", "running on the node", "on another node", "nowhere"],
)
def test_provisioning_only_the_backend_still_sees_the_speech_worker(fleet, value):
    text = build_provision_inventory("app", fleet[0], ["backend"], fleet, lambda _ip: False)
    hosts = yaml.safe_load(text)["all"]["hosts"]
    target = hosts[PROVISION_TARGET]

    assert target["node_roles"] == ["backend"]  # what is provisioned is not widened
    assert _rendered(**target, groups={"all": list(hosts)}, hostvars=hosts) == value
