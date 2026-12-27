# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24030: an update keeps the Redis address a service uses, reports a difference, and guesses nothing.

Real ansible-playbook runs of ``_shared/tasks/keep_redis_address.yml``. They skip on a
runner without ansible; ansible-role-facts-test.yml runs them with the fleet's version and fails on a skip. The walk
over every render that must use the file is ``autobot-slm-backend/tests/test_keep_redis_address_24030.py``.
"""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404 -- runs ansible-playbook on a generated local playbook
from pathlib import Path

import pytest
import yaml
from repo_tests._paths import repo_root

_KEEP = repo_root() / "autobot-slm-backend" / "ansible" / "_shared" / "tasks" / "keep_redis_address.yml"
pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible not installed")

_DEFAULT, _FLEET = "role-default", "db.example.test"
_REMOTE = {"fleet_redis_node": "db", "fleet_redis_host": _FLEET, "fleet_redis_problem": ""}
_OWN = {"fleet_redis_node": "localhost", "fleet_redis_host": "own.example.test", "fleet_redis_problem": ""}
_SEVERAL = {"fleet_redis_node": "", "fleet_redis_host": "", "fleet_redis_problem": "several nodes hold Redis: a, b"}


def _run(tmp_path: Path, facts: dict, *files: Path) -> dict:
    """What the task file leaves: the address a render would use, whether it may render, and the findings."""
    show = (
        "{{ {'address': sample_redis_host, 'readable': redis_address_readable | bool, "
        "'findings': redis_address_findings | default([])} | to_json }}"
    )
    out = tmp_path / "out.json"
    include = {
        "ansible.builtin.include_tasks": str(_KEEP),
        "vars": {
            "redis_address_for": "sample",
            "redis_address_var": "sample_redis_host",
            "redis_address_files": [str(path) for path in files],
        },
    }
    write = {"ansible.builtin.copy": {"dest": str(out), "content": show}}
    # inventory vars, as in the updater: a set_fact outranks them, an extra var would outrank the set_fact
    host_vars = {"ansible_connection": "local", "ansible_become": False, "sample_redis_host": _DEFAULT, **facts}
    inventory = {"all": {"hosts": {"localhost": host_vars}}}
    (tmp_path / "inv.yml").write_text(yaml.safe_dump(inventory), encoding="utf-8")
    play = [{"hosts": "localhost", "gather_facts": False, "tasks": [include, write]}]
    (tmp_path / "p.yml").write_text(yaml.safe_dump(play), encoding="utf-8")
    ansible = shutil.which("ansible-playbook")
    assert ansible is not None
    env = {
        "ANSIBLE_LOG_PATH": str(tmp_path / "a.log"),
        "HOME": str(tmp_path),
        "PATH": f"{Path(ansible).parent}:/usr/bin:/bin:/usr/local/bin",
    }
    cmd = [ansible, "-i", str(tmp_path / "inv.yml"), str(tmp_path / "p.yml")]
    done = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=180, check=False)  # nosec B603
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(out.read_text(encoding="utf-8"))


def _file(tmp_path: Path, text: str, name: str = "service.env") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize("text", [None, "OTHER=1\n", "REDIS_HOST=\nAUTOBOT_REDIS_HOST=\n"])
def test_a_file_without_an_address_gets_the_fleets(tmp_path: Path, text) -> None:
    path = tmp_path / "service.env" if text is None else _file(tmp_path, text)
    assert _run(tmp_path, _REMOTE, path) == {"address": _FLEET, "readable": True, "findings": []}


@pytest.mark.parametrize(
    "text",
    [
        "REDIS_HOST=used.example.test\n",
        'Environment="REDIS_HOST=other"\nEnvironment="AUTOBOT_REDIS_HOST=used.example.test"\n',
        "Environment=AUTOBOT_REDIS_HOST=used.example.test\nEnvironment=REDIS_HOST=other\n",
        "AUTOBOT_REDIS_HOST=older\nAUTOBOT_REDIS_HOST='used.example.test'\n",
    ],
    ids=["env", "unit", "the-shared-name-outranks", "last-and-quoted"],
)
def test_another_address_in_use_is_kept_and_reported(tmp_path: Path, text: str) -> None:
    found = _run(tmp_path, _REMOTE, _file(tmp_path, text))
    assert (found["address"], found["readable"]) == ("used.example.test", True)
    [finding] = found["findings"]
    assert "keeps used.example.test" in finding and _FLEET in finding


def test_loopback_written_by_an_earlier_update_is_kept_and_reported_too(tmp_path: Path) -> None:
    found = _run(tmp_path, _REMOTE, _file(tmp_path, "REDIS_HOST=127.0.0.1\n"))
    assert found["address"] == "127.0.0.1" and len(found["findings"]) == 1


@pytest.mark.parametrize("used", ["127.0.0.1", "localhost", "own.example.test"])
def test_on_the_redis_node_its_own_address_and_loopback_are_the_same(tmp_path: Path, used: str) -> None:
    facts = {**_OWN, "ansible_host": "own.example.test"}
    found = _run(tmp_path, facts, _file(tmp_path, f"REDIS_HOST={used}\n"))
    assert found == {"address": used, "readable": True, "findings": []}


def test_an_address_that_cannot_be_read_is_reported_and_not_rendered(tmp_path: Path) -> None:
    path = tmp_path / "service.env"
    path.mkdir()  # exists and cannot be read as a file, whoever runs the test
    found = _run(tmp_path, _REMOTE, path)
    assert (found["address"], found["readable"]) == (_DEFAULT, False)
    assert "could not be read" in found["findings"][0]


def test_with_several_redis_nodes_nothing_is_guessed(tmp_path: Path) -> None:
    used = _run(tmp_path, _SEVERAL, _file(tmp_path, "REDIS_HOST=used.example.test\n"))
    assert used == {"address": "used.example.test", "readable": True, "findings": []}
    new = _run(tmp_path, _SEVERAL, tmp_path / "absent.env")
    assert new["address"] == _DEFAULT and "no Redis address is known" in new["findings"][0]


def test_without_fleet_facts_the_address_in_use_is_kept(tmp_path: Path) -> None:
    """The static inventory an update falls back to when the node registry cannot be read has no such facts."""
    used = _run(tmp_path, {}, _file(tmp_path, "REDIS_HOST=used.example.test\n"))
    assert used == {"address": "used.example.test", "readable": True, "findings": []}
    new = _run(tmp_path, {}, tmp_path / "absent.env")
    assert new["address"] == _DEFAULT and "no Redis address is known" in new["findings"][0]


def test_an_inventory_that_names_redis_host_decides_itself(tmp_path: Path) -> None:
    """The setup wizard's and the production inventory: choosing the Redis there is the person's decision."""
    found = _run(tmp_path, {**_REMOTE, "redis_host": "chosen"}, _file(tmp_path, "REDIS_HOST=used.example.test\n"))
    assert found == {"address": _DEFAULT, "readable": True, "findings": []}
