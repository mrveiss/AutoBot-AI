# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every place that configures a Redis, and whether it can end up open to the network (#17551).

Three settings together leave a store open to everyone on the network: it listens on every interface,
protected mode is off, and no password is set. The password waits for a person's approval (#17038), so
today these files can produce that state, and each is listed in ``OPEN_WITHOUT_PASSWORD`` with the reason.
A new file that can do it fails, and so does an entry whose file no longer can.

**Boundary.** Configuration, playbooks, compose files, shell scripts and units under the folders below. Read
as text: a password inside a Jinja ``{% if %}`` counts as one that may be missing. Not seen: Python that writes
a Redis setting, and a script that only starts a packaged Redis without configuring it (``install-bare-metal.sh``).
The SLM's hourly check of the running Redis (``services/open_redis_check.py``) covers what those leave behind.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from tools.lint._comment_syntax import code_text
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ANSIBLE = "autobot-slm-backend/ansible"
_INFRA = "autobot-infrastructure"

#: path -> where its protected mode is switched off. Shrink-only.
OPEN_WITHOUT_PASSWORD = {
    f"{_ANSIBLE}/roles/redis/templates/redis-stack.conf.j2": "the file itself",
    f"{_ANSIBLE}/templates/redis/redis-stack.conf.j2": "redis.protected_mode in group_vars/database.yml",
    f"{_ANSIBLE}/playbooks/deploy-native-services.yml": "the packaged launcher's --protected-mode no",
    f"{_ANSIBLE}/playbooks/deploy-hybrid-docker.yml": "the image's launcher",
    f"{_ANSIBLE}/inventory/hosts.yml": "the packaged launcher",
    f"{_INFRA}/autobot-database/templates/redis.conf": "the file itself",
    f"{_INFRA}/shared/config/redis-optimized.conf": "the file itself",
    f"{_INFRA}/shared/config/hyperv-deployment.yaml": "the packaged launcher",
}

_SUFFIXES = (".conf", ".j2", ".yml", ".yaml", ".sh", ".service")
_FOLDERS = (_ANSIBLE, _INFRA, "docker")

#: A setting as a line of a Redis configuration, or as a flag on a command line.
_SETTING = r"(?:^[ \t]*|--){name}[ \t]+"
_BIND = re.compile(_SETTING.format(name="bind") + r"(\S+)", re.M)
_LOOPBACK = ("127.", "::1", "localhost")
_PROTECTION = re.compile(_SETTING.format(name="protected-mode") + r"(\S+)", re.M)
#: The packaged launcher, and the images, switch protected mode off themselves (#17444). A file that only names
#: the packaged service counts when it also writes a ``bind``: that is the configuration the launcher reads.
_LAUNCHER = re.compile(r"redis-stack-server[ \t]+--|redis/redis-stack:|REDIS_ARGS=|image:\s*[\"']?(\S*/)?redis:")
_CONDITION = re.compile(r"\{%-?\s*if\b.*?%\}.*?\{%-?\s*endif\s*-?%\}", re.S)
_PASSWORD = re.compile(_SETTING.format(name="(?:requirepass|aclfile)") + r"(?!\"\"|'')\S", re.M)


def can_be_open(text: str, name: str) -> bool:
    """Whether *text*, read as the file *name*, sets all three at once. No ``bind`` means every interface."""
    text = code_text(text, name=name)
    binds = _BIND.findall(text)
    unprotected = any(value.strip("\"'") != "yes" for value in _PROTECTION.findall(text)) or _LAUNCHER.search(text)
    unprotected = unprotected or (binds and "redis-stack-server" in text)
    reachable = not binds or any(not value.strip("\"'").startswith(_LOOPBACK) for value in binds)
    always_a_password = _PASSWORD.search(_CONDITION.sub("", text))
    return bool(unprotected and reachable and not always_a_password)


def _population(root: Path) -> list[str]:
    try:
        tracked = tracked_paths(root, *_FOLDERS, "docker-compose*.yml", "compose*.yml")
    except EmptyEnumeration:
        return []
    return [rel for rel in tracked if rel.endswith(_SUFFIXES)]


def _reference_count(root: Path) -> int:
    """The same population, counted without git pathspecs."""
    try:
        listed = tracked_paths(root)
    except EmptyEnumeration:
        return 0
    wanted = (*(f"{folder}/" for folder in _FOLDERS), "docker-compose", "compose")
    return sum(rel.startswith(wanted) and rel.endswith(_SUFFIXES) for rel in listed)


REACH = declare(
    "redis-open-without-password-17551",
    discover=_population,
    min_fraction=0.98,
    reference=_reference_count,
    what="tracked configuration, playbook and compose files",
    roots=_FOLDERS,
)


def test_the_files_that_can_leave_redis_open_are_the_listed_ones() -> None:
    root = repo_root()
    found = {rel for rel in _population(root) if can_be_open((root / rel).read_text(encoding="utf-8"), rel)}
    assert not found - set(OPEN_WITHOUT_PASSWORD), "these can leave Redis open to the network: set a password"
    assert not set(OPEN_WITHOUT_PASSWORD) - found, "these no longer can: take them off the list"


_OPEN = "bind 0.0.0.0\nprotected-mode no\n"


@pytest.mark.parametrize(
    ("text", "is_open"),
    [
        (_OPEN, True),
        (_OPEN + "# requirepass secret", True),
        (_OPEN + "{# requirepass secret #}", True),
        (_OPEN + "{% if p %}requirepass {{ p }}{% endif %}", True),
        (_OPEN + "requirepass {{ p }}", False),
        (_OPEN + "aclfile /run/secrets/users.acl", False),
        ("bind 127.0.0.1\nprotected-mode no\n", False),
        ("bind 0.0.0.0\nprotected-mode yes\n", False),
        ("protected-mode no\n", True),
        ("bind ::\nprotected-mode no\n", True),
        ("bind {{ redis_bind }}\nprotected-mode {{ mode }}\n", True),
        (_OPEN + 'requirepass ""', True),
        (_OPEN + "logfile requirepass later", True),
        ("image: redis:7\ncommand: redis-server --appendonly yes", True),
        ("image: redis:7\ncommand: redis-server --requirepass x", False),
        ('command: "redis-stack-server --bind 0.0.0.0"', True),
        ("name: redis-stack-server\ncontent: |\n  bind 0.0.0.0", True),
        ("name: redis-stack-server\nstate: started", False),
        ("- REDIS_ARGS=--appendonly yes", True),
        ("- REDIS_ARGS=--appendonly yes --aclfile /run/secrets/users.acl", False),
    ],
)
def test_all_three_settings_together_count(text: str, is_open: bool) -> None:
    assert can_be_open(text, "redis.conf.j2") is is_open
