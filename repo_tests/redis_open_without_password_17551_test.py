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
a Redis setting, what an ``aclfile`` allows (it counts as a password), and a script that only starts a packaged
Redis without configuring it (``install-bare-metal.sh``).
The SLM's hourly check of the running Redis (``services/open_redis_check.py``) covers what those leave behind.
"""

from __future__ import annotations

import ipaddress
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
#: Every address of the setting; on a command line they end at the next flag.
_BIND = re.compile(_SETTING.format(name="bind") + r"((?!--)\S+(?:[ \t]+(?!--)\S+)*)", re.M)
_PROTECTION = re.compile(_SETTING.format(name="protected-mode") + r"(\S+)", re.M)
#: The packaged launcher, and the images, switch protected mode off themselves (#17444). A file that only names
#: the packaged service counts when it also writes a ``bind``: that is the configuration the launcher reads.
_LAUNCHER = re.compile(r"redis-stack-server[ \t]+--|redis/redis-stack:|REDIS_ARGS=|image:\s*[\"']?(\S*/)?redis:")
_CONDITION = re.compile(r"\{%[-+]?\s*(if|endif)\b.*?%\}", re.S)
#: A command that goes on in the next line is one command.
_CONTINUED = re.compile(r"[ \t]*\\\n[ \t]*")
#: A command given as a list of its arguments, in brackets or one per line; only one with a flag in it counts.
_ARGUMENT = re.compile(r"\"([^\"]*)\"|'([^']*)'|([^\s,\"'][^,\n]*)")
_FLOW_LIST = re.compile(r"\[([^\[\]]*)\]")
_BLOCK_LIST = re.compile(r"^(?P<indent>[ \t]*)-[ \t]+\S.*(?:\n(?P=indent)-[ \t]+\S.*)+", re.M)
#: The services of a compose file, whatever the file is called, and the indentation of the first one.
_SERVICES = re.compile(r"^services:[ \t]*\n\s*?(?P<block>(?P<indent>[ \t]+)\S.*\n?(?:[ \t]+\S.*\n?|[ \t]*\n)*)", re.M)
_PASSWORD = re.compile(_SETTING.format(name="(?:requirepass|aclfile)") + r"(?!\"\"|''|--)\S", re.M)


def _is_loopback(address: str) -> bool:
    address = address.strip("\"'").removeprefix("-")  # Redis: "-" marks an address that may be missing
    try:
        return address == "localhost" or ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def _without_conditions(text: str) -> str:
    """*text* without what stands inside a Jinja condition, nested ones included."""
    kept, depth, end = [], 0, 0
    for tag in _CONDITION.finditer(text):
        if depth == 0:
            kept.append(text[end : tag.start()])
        depth = max(0, depth + (1 if tag.group(1) == "if" else -1))
        end = tag.end()
    return "".join(kept) + (text[end:] if depth == 0 else "")


def can_be_open(text: str, name: str) -> bool:
    """Whether *text*, read as the file *name*, sets all three at once for any Redis in it."""
    has_trailing_comments = name.removesuffix(".j2").endswith((".sh", ".yml", ".yaml"))
    text = _CONTINUED.sub(" ", code_text(text, name=name, strip_trailing=has_trailing_comments))
    return any(map(_one_can_be_open, _parts(_with_commands_in_one_line(text))))


def _with_commands_in_one_line(text: str) -> str:
    """*text* with every list of arguments written as the command it stands for; an empty argument stays ``""``."""

    def joined(whole: str, listed: list[str]) -> str:
        arguments = ["".join(found) or '""' for item in listed for found in _ARGUMENT.findall(item)]
        return " ".join(arguments) if any(argument.startswith("--") for argument in arguments) else whole

    text = _FLOW_LIST.sub(lambda found: joined(found[0], [found[1]]), text)
    return _BLOCK_LIST.sub(
        lambda found: found["indent"] + joined(found[0], re.findall(r"^[ \t]*-[ \t]+(.*)", found[0], re.M)).lstrip(),
        text,
    )


def _parts(text: str) -> list[str]:
    """Each service under ``services:`` by itself, and what stands around them; else the whole *text*."""
    services = _SERVICES.search(text)
    if services is None:
        return [text]
    around = text[: services.start()] + text[services.end() :]
    return [around, *re.split(rf"^(?={services['indent']}\S)", services["block"], flags=re.M)]


def _one_can_be_open(text: str) -> bool:
    """No ``bind`` means every interface."""
    binds = [address for found in _BIND.findall(text) for address in found.split()]
    unprotected = any(value.strip("\"'") != "yes" for value in _PROTECTION.findall(text)) or _LAUNCHER.search(text)
    unprotected = unprotected or (binds and "redis-stack-server" in text)
    reachable = not binds or not all(map(_is_loopback, binds))
    always_a_password = _PASSWORD.search(_without_conditions(text))
    return bool(unprotected and reachable and not always_a_password)


def _population(root: Path) -> list[str]:
    try:
        tracked = tracked_paths(root, *_FOLDERS, "docker-compose*.yml")
    except EmptyEnumeration:
        return []
    return [rel for rel in tracked if rel.endswith(_SUFFIXES)]


def _reference_count(root: Path) -> int:
    """The same population, counted without git pathspecs."""
    try:
        listed = tracked_paths(root)
    except EmptyEnumeration:
        return 0
    wanted = (*(f"{folder}/" for folder in _FOLDERS), "docker-compose")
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


def test_a_compose_file_in_the_root_has_a_name_the_sweep_reads() -> None:
    """The sweep reads ``docker-compose*.yml`` there; its declared scope can name no file that does not exist yet."""
    in_root = [rel for rel in tracked_paths(repo_root()) if "/" not in rel and rel.endswith((".yml", ".yaml"))]
    compose = {rel for rel in in_root if rel.startswith(("docker-compose", "compose"))}
    assert compose, "the root has a docker-compose.yml"
    unread = compose - set(_population(repo_root()))
    assert not unread, f"add {sorted(unread)} to the sweep, to its roots and to repo_tests/_reach_declared_scopes.py"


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
        ("bind 127.0.0.1 -::1\nprotected-mode no\n", False),
        ("bind 127.0.0.1 192.0.2.8\nprotected-mode no\n", True),
        ("bind ::1:2\nprotected-mode no\n", True),
        ("redis-server --bind 127.0.0.1 --protected-mode no", False),
        (_OPEN + "{% if p %}{% if t %}maxmemory 1gb{% endif %}\nrequirepass {{ p }}\n{% endif %}", True),
        (_OPEN + "{% if t %}maxmemory 1gb{% endif %}\nrequirepass {{ p }}", False),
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


def test_a_password_in_a_shell_comment_does_not_count() -> None:
    command = "redis-server --bind 0.0.0.0 --protected-mode no"
    assert can_be_open(f"{command} # --requirepass x", "start.sh")
    assert not can_be_open(f"{command} --requirepass x # why", "start.sh")


def test_a_command_that_goes_on_in_the_next_line_is_read_as_one() -> None:
    command = "redis-server --bind {} \\\n  --protected-mode no\n"
    assert not can_be_open(command.format("127.0.0.1"), "start.sh")
    assert not can_be_open(command.format("127.0.0.1 -::1"), "start.sh")
    assert can_be_open(command.format("127.0.0.1 192.0.2.8"), "start.sh")


@pytest.mark.parametrize("name", ["docker-compose.yml", "stack.yml"])
@pytest.mark.parametrize("indent", ["  ", "    "])
def test_each_service_of_a_compose_file_is_looked_at_by_itself(name: str, indent: str) -> None:
    closed = "services:\n\n  one:\n    image: redis:7\n    command: redis-server --aclfile /run/users.acl\n"
    another = "  two:\n    image: redis:7\n"
    volumes = "volumes:\n  data:\n"
    assert not can_be_open((closed + volumes).replace("  ", indent), name)
    assert can_be_open((closed + another + volumes).replace("  ", indent), name)


_FLOW = "image: {}\ncommand: [{}]\n"
_BLOCK = "image: {}\ncommand:\n  - {}\n"


@pytest.mark.parametrize(
    ("image", "arguments", "is_open"),
    [
        ("myorg/cache:1", ("redis-server", "--bind", "0.0.0.0", "--protected-mode", "no"), True),  # nosec B104
        ("myorg/cache:1", ("redis-server", "--bind", "127.0.0.1", "--protected-mode", "no"), False),
        ("redis:7", ("redis-server", "--bind", "0.0.0.0", "--requirepass", "secret"), False),  # nosec B104
        ("redis:7", ("redis-server", "--requirepass", "", "--appendonly", "yes"), True),
        ("redis:7", ("redis-server", "--appendonly", "yes"), True),
    ],
)
def test_a_command_given_as_a_list_is_read_like_a_plain_one(image: str, arguments: tuple, is_open: bool) -> None:
    quoted = [f'"{argument}"' for argument in arguments]
    assert can_be_open(_FLOW.format(image, ", ".join(quoted)), "stack.yml") is is_open
    assert can_be_open(_BLOCK.format(image, "\n  - ".join(quoted)), "stack.yml") is is_open
    if all(arguments):
        assert can_be_open(_BLOCK.format(image, "\n  - ".join(arguments)), "stack.yml") is is_open


@pytest.mark.parametrize("name", ["open-redis.yml", "open-redis.yaml", "open-redis.yml.j2"])
def test_a_password_in_a_yaml_comment_does_not_count(name: str) -> None:
    service = "services:\n  cache:\n    image: redis:7\n    command: redis-server --bind 0.0.0.0 --protected-mode no"
    assert can_be_open(f"{service} # --requirepass unused\n", name)
    assert not can_be_open(f"{service} --requirepass used # why\n", name)
