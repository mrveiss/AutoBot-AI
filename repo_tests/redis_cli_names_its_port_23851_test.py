# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A ``redis-cli`` command names its port; without ``-p`` it asks 6379 whatever the server listens on (#23851).

Not seen: a command split over several lines, built from separate list items, or starting with a word
that ``_COMMAND`` does not list; and files with another suffix than ``_SUFFIXES``. Out of scope: test
files, prose, the Ansible tree (#23838 checks it) and the CI workflows, whose Redis containers always
listen on 6379.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from tools.lint._comment_syntax import code_lines
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOT = repo_root()
_SUFFIXES = (".sh", ".py", ".js", ".service")
_OUT_OF_SCOPE = re.compile(
    r"^autobot-slm-backend/ansible/|(^|/)(tests?|repo_tests|testing|fixtures|node_modules)/"
    r"|_test\.py$|(^|/)(test_[^/]*|conftest)\.py$"
)

#: ``redis-cli`` followed by something it would run or an option, not by prose about the program.
_VERBS = (
    "ping|info|shutdown|monitor|flush\\w+|config|dbsize|save|bgsave|keys|scan|get|set|del|acl|memory|slowlog|client"
)
_COMMAND = re.compile(rf"""redis-cli(?= +(?:-|\{{|"?\$|(?:{_VERBS})\b))""", re.I)
_PORT = re.compile(r"\s-p\s*\S")

#: The database stack in ``autobot-database/templates`` ships its own ``redis.conf``, which sets this port.
_OWN_SERVER = "autobot-infrastructure/autobot-database/templates/"


def _files(root: Path) -> list[str]:
    try:
        return [p for p in tracked_paths(root) if p.endswith(_SUFFIXES)]
    except EmptyEnumeration:
        return []


def _source_files(root: Path) -> list[str]:
    return [p for p in _files(root) if not _OUT_OF_SCOPE.search(p)]


REACH = declare(
    "redis-cli-names-its-port-23851",
    discover=_source_files,
    reference=lambda root: len(_files(root)),
    min_fraction=0.3,
    what="non-test script or source file",
)


def portless(text: str, name: str = "x.sh") -> list[str]:
    """Lines with a ``redis-cli`` command that names no port; a container's own client is not one."""
    found = []
    for _lineno, line in code_lines(text, name=name):
        for command in re.split(r"&&|\|\||[;|]", line):
            match = _COMMAND.search(command)
            if match and "docker exec" not in command and not _PORT.search(command[match.end() :]):
                found.append(line.strip())
                break
    return found


def test_every_redis_cli_command_names_its_port() -> None:
    found, named = {}, 0
    for rel in REACH.examined(_ROOT):
        text = (_ROOT / rel).read_text(encoding="utf-8", errors="replace")
        if "redis-cli" not in text:
            continue
        named += sum(1 for line in text.splitlines() if _COMMAND.search(line) and _PORT.search(line))
        if not rel.startswith(_OWN_SERVER) and (lines := portless(text, rel)):
            found[rel] = lines
    assert named > 15, f"only {named} commands with a port were found: the scan is broken"
    assert not found, f"redis-cli asks 6379 unless -p names the configured port: {found}"


def test_the_exempt_stack_still_sets_the_default_port() -> None:
    conf = (_ROOT / _OWN_SERVER / "redis.conf").read_text(encoding="utf-8")
    assert re.findall(r"^port (\d+)$", conf, re.M) == ["6379"]


@pytest.mark.parametrize(
    "command",
    [
        "redis-cli ping",
        "x = f'redis-cli {flag}{args}'",
        "redis-cli -h h INFO keyspace",
        "redis-cli -n 2 FLUSHDB",
        "redis-cli -p 1 PING && redis-cli DBSIZE",
        "redis-cli PING | grep -p x",
        'redis-cli "$@"',
        "docker exec c redis-cli ping && redis-cli ping",
    ],
)
def test_a_command_without_a_port_is_seen(command: str) -> None:
    assert portless(command) == [command]


@pytest.mark.parametrize(
    "line",
    [
        "redis-cli -p '${PORT}' info",
        "redis-cli -h h -p 1 PING && redis-cli -p 1 DBSIZE",
        "docker exec c redis-cli ping",
        "command -v redis-cli > /dev/null",
        "# redis-cli ping",
        "the redis-cli invocations",
    ],
)
def test_other_lines_pass(line: str) -> None:
    assert portless(line) == []
