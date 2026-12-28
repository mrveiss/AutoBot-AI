# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The sudoers grant for the interpreter playbook allows the bounded command, and no unbounded one (#23744)."""

import fnmatch
import re
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from jinja2 import Environment

from api import code_sync_paths

_PLAYBOOKS = Path(__file__).resolve().parents[1] / "ansible" / "playbooks"
_VARS = {"autobot": {"base_dir": "/srv/x"}, "ansible_facts": {"date_time": {"iso8601": "now"}}}


def _rendered_file() -> str:
    """The sudoers file as Ansible writes it."""
    play = yaml.safe_load((_PLAYBOOKS / "configure-python-provision-permissions.yml").read_text(encoding="utf-8"))[0]
    (content,) = [t["ansible.builtin.copy"]["content"] for t in play["tasks"] if "ansible.builtin.copy" in t]
    environment, text = Environment(), content
    while "{{" in text:
        text = environment.from_string(text).render(**play["vars"], **_VARS)
    return text


def _granted() -> list[str]:
    return re.findall(r"NOPASSWD: (.+)$", _rendered_file(), re.MULTILINE)


def _command(seconds: float) -> str:
    """The backend's own command as sudo sees it, with ``timeout`` found in the secure path."""
    playbook = Path("/srv/x/code_source/autobot-slm-backend/ansible/playbooks/provision-local-python.yml")
    with patch.object(code_sync_paths, "_PYTHON_PROVISION_TIMEOUT", seconds):
        argv = code_sync_paths.python_provision_argv(playbook)
    return " ".join(["/usr/bin/timeout", *argv[2:]])


def _allowed(command: str) -> bool:
    return any(fnmatch.fnmatchcase(command, grant.replace("\\,", ",")) for grant in _granted())


@pytest.mark.parametrize("seconds", [120, 600, 3600, 10000])
def test_the_grant_allows_the_bounded_command(seconds):
    assert _allowed(_command(seconds)), _granted()


def test_contrast_a_command_without_a_limit_or_with_another_playbook_is_not_granted():
    bounded = _command(600)
    assert not _allowed(bounded.split(" ", 3)[3])
    assert not _allowed(bounded.replace("provision-local-python", "other"))
    assert not _allowed(bounded.replace(" 594 ", " 0 "))


def test_no_grant_holds_a_bare_comma():
    """sudoers reads one as the end of the command; the shipped line had it, and visudo refused the file."""
    for grant in _granted():
        assert not re.search(r"(?<!\\),", grant), grant


def test_the_bare_playbook_command_is_looked_up_in_a_fixed_path():
    assert re.search(r'^Defaults:autobot secure_path="/[^"]+"$', _rendered_file(), re.MULTILINE)
