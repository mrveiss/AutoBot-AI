# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22844: the nsenter docker-escape rule targets what docker executes, not any argument."""

import pytest

from secure_command_executor import CommandRisk, _check_argument_aware_risk


def _forbidden(cmd: str, needle: str = "nsenter") -> bool:
    result = _check_argument_aware_risk(cmd)
    return bool(result) and result[0] == CommandRisk.FORBIDDEN and any(needle in r for r in result[1])


@pytest.mark.parametrize(
    "cmd",
    [
        "docker run --name nsenter alpine",
        "docker run -e nsenter alpine env",
        "docker run -l=tool=/usr/bin/nsenter alpine true",
        "docker run --name sh --env MSG=nsenter alpine env",
        "docker run --hostname nsenter alpine true",
        "docker run --name nsenter alpine true",
    ],
)
def test_nsenter_as_plain_data_is_not_flagged(cmd):
    assert not _forbidden(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        "docker run --entrypoint=nsenter alpine -t 1 -m sh",
        "docker run --entrypoint nsenter alpine -t 1 -m sh",
        'docker run alpine sh -c "nsenter -t 1 -m sh"',
        "docker run alpine nsenter -t 1 -m sh",
        "docker run --name x alpine /usr/bin/nsenter -t 1",
        # Fail closed: unknown value flags must not hide the real command.
        "docker run --label x alpine nsenter -t 1 -m -u -n -i sh",
        "docker run --mount type=bind,src=/,dst=/h alpine nsenter -t 1 -m -u -n -i sh",
        "docker run --env-file f alpine nsenter -t 1 -m -u -n -i sh",
        "docker run -m 512m alpine nsenter -t 1 -m -u -n -i sh",
        "docker run --hostname h alpine nsenter -t 1 -m -u -n -i sh",
        'docker run alpine bash -c "id; nsenter -t 1 sh"',
        "docker run alpine sh -c 'x=1;nsenter -t 1 sh'",
        'docker run alpine bash -c "id&&nsenter -t 1 sh"',
        'docker run alpine sh -c "(nsenter -t 1 sh)"',
        "docker run alpine sh -c '$(echo nsenter) -t 1'",
        # Docker global options / group words before the verb.
        "docker --debug run alpine nsenter -t 1 sh",
        "docker --log-level debug -H tcp://h:1 run alpine nsenter -t 1 sh",
        "docker --unknownflag val run alpine nsenter -t 1 sh",
        "docker --unknownflag a b run alpine nsenter -t 1 sh",
        "docker -D container run alpine nsenter -t 1 sh",
        "docker container run alpine nsenter -t 1 -m sh",
        "docker container exec c nsenter -t 1",
        "docker compose run svc nsenter",
        # Shell / interpreter payloads, whatever flags precede -c.
        "docker run alpine bash -ec 'id; nsenter -t 1 sh'",
        "docker run alpine sh -lc 'nsenter -t 1 sh'",
        "docker run alpine bash --norc -c 'id;nsenter -t 1 sh'",
        "docker run alpine sh -o errexit -c 'nsenter -t 1 sh'",
        "docker run alpine bash -O extglob -c 'nsenter -t 1 sh'",
        "docker run --entrypoint sh alpine -c 'nsenter -t 1 -m sh'",
        "docker run --entrypoint=/bin/sh alpine -c 'nsenter -t 1 -m sh'",
        "docker run alpine env -S 'nsenter -t 1 -m sh'",
        "docker run alpine python3 -c \"import os; os.system('nsenter -t 1 sh')\"",
        # -e/-l/-h AFTER the image are container-command args, not data.
        "docker run alpine -e nsenter",
        "docker run alpine -l nsenter",
        "docker run alpine -h nsenter",
        # Quote / backslash obfuscation.
        "docker run alpine sh -c \"ns''enter -t 1\"",
        "docker run alpine sh -c 'n\\senter -t 1'",
        # Binary spelling and wrappers.
        "/usr/bin/docker run alpine nsenter -t 1",
        "sudo docker run alpine nsenter -t 1",
        "sudo -u root docker run alpine nsenter -t 1",
        "env FOO=1 docker run alpine nsenter -t 1",
        "podman run alpine nsenter -t 1",
        # Malformed quoting must not skip the check.
        "docker run alpine nsenter -t 1 'unterminated",
        # Deliberate fail-closed false positive: nsenter as a plain argument is flagged.
        "docker run alpine echo nsenter",
    ],
)
def test_executed_nsenter_is_forbidden(cmd):
    assert _forbidden(cmd)


@pytest.mark.parametrize(
    "cmd,needle",
    [
        ("docker run --pid host alpine true", "--pid host"),
        ("docker run --network host alpine true", "--network host"),
        ("docker run --net host alpine true", "--net host"),
        ("docker run --userns host alpine true", "--userns host"),
        ("docker run --ipc host alpine true", "--ipc host"),
        ("docker run --uts host alpine true", "--uts host"),
        ("docker run -v /:/x alpine true", "-v /:"),
        ("docker run --volume /:/x alpine true", "--volume /:"),
        ("docker run --device /dev/sda alpine true", "--device"),
        ("docker run --security-opt seccomp=unconfined alpine true", "--security-opt"),
        ("sudo /usr/bin/docker run --pid host alpine true", "--pid host"),
        ("docker run --cap-add SYS_ADMIN alpine true", "--cap-add"),
    ],
)
def test_spaced_escape_flags_are_forbidden(cmd, needle):
    assert _forbidden(cmd, needle)
