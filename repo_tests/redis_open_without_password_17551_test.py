# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every place that configures a Redis, and whether it can end up open to the network (#17551).

Three settings together leave a store open to everyone on the network: it listens on every interface,
protected mode is off, and no password is set. The password waits for a person's approval (#17038), so
today these files can produce that state, and each is listed in ``OPEN_WITHOUT_PASSWORD`` with the reason.
A new file that can do it fails, and so does an entry whose file no longer can.

**Boundary.** Configuration, playbooks, compose files, shell scripts and units under the folders below, read by
``_redis_settings.py`` with the parser of their format, one Redis at a time. Not seen:

* Python that writes a Redis setting, and a setting that a task edits into a file line by line;
* the launcher started without a flag: it reads its configuration file, and that file is looked at instead, but
  one that only the package brings along is not (``install-bare-metal.sh``);
* what an ``aclfile`` allows (it counts as a password), and a port that a container publishes on loopback only;
* the value of a variable: a password from one counts as set, an address from one as reachable;
* a YAML template that does not parse without its Jinja tags is judged as one text for the whole file.

The SLM's hourly check of the running Redis (``services/open_redis_check.py``) covers what those leave behind.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare
from repo_tests._redis_settings import can_be_open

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

_CONFIGURATIONS = [
    (_OPEN, True),
    (_OPEN + "# requirepass secret", True),
    (_OPEN + "{# requirepass secret #}", True),
    (_OPEN + "{% if p %}requirepass {{ p }}{% endif %}", True),
    (_OPEN + "{% if p %}{% if t %}maxmemory 1gb{% endif %}\nrequirepass {{ p }}\n{% endif %}", True),
    (_OPEN + "{% if t %}maxmemory 1gb{% endif %}\nrequirepass {{ p }}", False),
    (_OPEN + "requirepass {{ p }}", False),
    (_OPEN + "requirepass --secret", False),  # here the rest of the line is the value
    (_OPEN + "aclfile /run/secrets/users.acl", False),
    (_OPEN + 'requirepass ""', True),
    (_OPEN + 'requirepass first\nrequirepass ""', True),
    (_OPEN + "logfile requirepass later", True),
    ("bind 127.0.0.1\nprotected-mode no\n", False),
    ("bind 0.0.0.0\nprotected-mode yes\n", False),
    ("bind 127.0.0.1 -::1\nprotected-mode no\n", False),
    ("bind 127.0.0.1 192.0.2.8\nprotected-mode no\n", True),
    ("bind ::1:2\nprotected-mode no\n", True),
    ("protected-mode no\n", True),
    ("bind ::\nprotected-mode no\n", True),
    ("bind {{ redis_bind }}\nprotected-mode {{ mode }}\n", True),
    ("[Service]\nExecStart=/opt/bin/redis-stack-server --bind 0.0.0.0\n", True),
    ("[Service]\nExecStart=/opt/bin/redis-stack-server /etc/redis-stack.conf\n", False),
]

_START = "redis-server --bind 0.0.0.0 --protected-mode no"
_SCRIPTS = [
    (_START, True),
    (f"{_START} # --requirepass x", True),
    (f"{_START} --requirepass x # why", False),
    (f"{_START} --requirepass --appendonly yes", True),
    (f"{_START} --requirepass '' --appendonly yes", True),
    (f"{_START} --logfile 'audit --requirepass secret'", True),
    ("redis-server --logfile /tmp/redis#log --bind 0.0.0.0 --protected-mode no", True),
    (f"{_START} --requirepass x\nredis-server --port 7001 --bind 0.0.0.0 --protected-mode no", True),
    (f"{_START} --requirepass x && {_START} --aclfile /run/users.acl", False),
    ("redis-server --bind 127.0.0.1 \\\n  --protected-mode no\n", False),
    ("redis-server --bind 127.0.0.1 -::1 \\\n  --protected-mode no\n", False),
    ("redis-server --bind 127.0.0.1 192.0.2.8 \\\n  --protected-mode no\n", True),
    (f"sh -c '{_START}'", True),
    (f'# it\'s a note\nsh -c "{_START} --requirepass $P"', False),
    ("systemctl start redis-stack-server", False),
    ("docker run -d -p 1:1 redis:7", True),
    ("docker run -d redis:7 redis-server --requirepass x", False),
    ("docker run -e REDIS_ARGS='--requirepass x' redis/redis-stack:7", False),
    (f"cat > redis.conf <<'EOF'\n{_OPEN}EOF\necho done", True),
    (f"cat > redis.conf <<EOF\n{_OPEN}requirepass $P\nEOF\n", False),
    ("redis-server --bind $(hostname -I) --protected-mode no", True),
    ('redis-server --bind $(hostname -I) --protected-mode no --requirepass "$(cat /run/p)"', False),
    (f"x=$({_START})", True),
    ("docker run -d -v $(pwd)/d:/data redis:7", True),
    ("docker run -d -p 1:1 redis", True),
    ("docker run -d ubuntu redis-server --bind 0.0.0.0 --protected-mode no", True),
    ("docker run --link redis:redis --name redis myorg/app", False),
    ('OPTS="--protected-mode no"\nredis-server --bind 0.0.0.0 $OPTS', True),
    ('sh -c "redis-server --protected-mode no; /usr/bin/redis-server"', True),
    (f"{_START} --requirepass '' >> log 2>&1", True),
    ("redis-server --protected-mode yes >/dev/null 2>&1", False),
]

_YAML_FILES = [
    ("image: redis:7\ncommand: redis-server --appendonly yes", True),
    ("image: redis:7\ncommand: redis-server --requirepass x", False),
    ("image: redis:7\ncommand: --requirepass x", False),
    ('image: redis:7\ncommand: [redis-server, --requirepass, "", --appendonly, yes]', True),
    ("image: redis:7\ncommand: [sh, -c, 'redis-server --requirepass $$P']", False),
    ("image: oliver006/redis_exporter:v1", False),
    ("image: myorg/cache:1\ncommand: [redis-server]\nargs: [--protected-mode, no]", True),
    ("image: myorg/cache:1\ncommand: [redis-server]\nargs: [--protected-mode, no, --requirepass, x]", False),
    ("image: myorg/cache:1\ncommand: [redis-server, --protected-mode, yes]", False),
    ('command: "redis-stack-server --bind 0.0.0.0"', True),
    ("image: myorg/cache:1\ncommand: [redis-server, --logfile, /tmp/redis#log, --protected-mode, no]", True),
    ('command: ["redis-server", "--protected-mode", "no", "--logfile", "audit --requirepass secret"]', True),
    ("name: redis-stack-server\ncopy:\n  content: |\n    bind 0.0.0.0\n", True),
    ("name: redis-stack-server\ncopy:\n  content: |\n    bind 0.0.0.0\n    requirepass {{ p }}\n", False),
    ("name: redis-stack-server\nstate: started", False),
    ("content: |\n  services:\n    one:\n      image: redis:7", True),
    ("image: redis:7\nenvironment:\n  - REDIS_ARGS=--appendonly yes", True),
    ("image: redis:7\nenvironment:\n  - REDIS_ARGS=--appendonly yes --aclfile /run/users.acl", False),
    ("image: redis:7\nenvironment:\n  REDIS_ARGS: --requirepass x", False),
    ("image: redis:7\nenvironment:\n  - REDIS_ARGS=--save 1{% if p %} --requirepass {{ p }}{% endif %}", True),
    ("image: {{ cache_image | default('redis:7') }}", True),
    ("x: &base\n  command: --requirepass x\none:\n  <<: *base\n  image: redis:7", False),
    (
        "- shell: |\n    redis-server --protected-mode no --requirepass x\n- shell: redis-server --protected-mode no",
        True,
    ),
    ("one:\n  command: sh -c 'echo $${#X}'\ntwo:\n  image: redis:7", True),
    ("image: ${REDIS_IMAGE:-redis:7}\ncommand: redis-server --appendonly yes", True),
    ("image: redis:7\ncommand: redis-server --protected-mode yes", False),
    ('content: |\n  REDIS_ARGS="--requirepass {{ p }}"\n', False),
    ("content: |\n  REDIS_ARGS=--save 1\n  redis-server --protected-mode no\n  redis-server --requirepass x\n", True),
    ("x-redis: &r\n  image: redis:7\none:\n  <<: *r\n  command: --requirepass x", False),
    ("x-a: &a\n  image: redis:7\nx-b: &b\n  command: --requirepass x\none:\n  <<: [*a, *b]", False),
    ("x-a: &a\n  image: redis:7\none:\n  <<: *a", True),
    # two texts the YAML parser refuses: one rule for the whole file
    ("a: b: c\nimage: redis:7", True),
    ("a: b: c\nimage: redis:7\ncommand: --requirepass x", False),
]


@pytest.mark.parametrize(("text", "is_open"), _CONFIGURATIONS)
def test_a_configuration_is_read_line_by_line(text: str, is_open: bool) -> None:
    assert can_be_open(text, "redis.conf.j2") is is_open


@pytest.mark.parametrize(("text", "is_open"), _SCRIPTS)
def test_a_script_is_read_command_by_command(text: str, is_open: bool) -> None:
    assert can_be_open(text, "start.sh") is is_open


@pytest.mark.parametrize("name", ["stack.yml", "stack.yaml", "stack.yml.j2"])
@pytest.mark.parametrize(("text", "is_open"), _YAML_FILES)
def test_a_yaml_file_is_read_as_its_parser_reads_it(name: str, text: str, is_open: bool) -> None:
    assert can_be_open(text, name) is is_open


@pytest.mark.parametrize("name", ["docker-compose.yml", "stack.yml"])
@pytest.mark.parametrize("indent", ["  ", "    "])
def test_each_service_of_a_compose_file_is_looked_at_by_itself(name: str, indent: str) -> None:
    closed = "services:\n\n  one:\n    image: redis:7\n    command: redis-server --aclfile /run/users.acl\n"
    another = "  two:\n    image: redis:7\n"
    volumes = "volumes:\n  data:\n"
    assert not can_be_open((closed + volumes).replace("  ", indent), name)
    assert can_be_open((closed + another + volumes).replace("  ", indent), name)


@pytest.mark.parametrize("name", ["open-redis.yml", "open-redis.yaml", "open-redis.yml.j2"])
def test_a_password_in_a_yaml_comment_does_not_count(name: str) -> None:
    service = "services:\n  cache:\n    image: redis:7\n    command: redis-server --bind 0.0.0.0 --protected-mode no"
    assert can_be_open(f"{service} # --requirepass unused\n", name)
    assert not can_be_open(f"{service} --requirepass used # why\n", name)
