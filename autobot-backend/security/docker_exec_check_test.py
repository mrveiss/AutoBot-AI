# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22844: the nsenter docker-escape rule targets what docker executes, not any argument."""

import pytest

from secure_command_executor import CommandRisk, _check_argument_aware_risk


def _forbidden(cmd: str) -> bool:
    result = _check_argument_aware_risk(cmd)
    return bool(result) and result[0] == CommandRisk.FORBIDDEN and any("nsenter" in r for r in result[1])


@pytest.mark.parametrize(
    "cmd",
    [
        "docker run --name nsenter alpine",
        "docker run -e nsenter alpine env",
        "docker run -l=tool=/usr/bin/nsenter alpine true",
        "docker run --name sh -c 2 --env MSG=nsenter alpine env",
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
        # Docker global options before the verb, and combined shell -c clusters.
        "docker --debug run alpine nsenter -t 1 sh",
        "docker --log-level debug -H tcp://h:1 run alpine nsenter -t 1 sh",
        "docker --unknownflag val run alpine nsenter -t 1 sh",
        "docker run alpine bash -ec 'id; nsenter -t 1 sh'",
        "docker run alpine sh -lc 'nsenter -t 1 sh'",
        "docker run alpine bash -xec 'nsenter -t 1 sh'",
        # Deliberate fail-closed false positive: nsenter as a plain argument is flagged.
        "docker run alpine echo nsenter",
    ],
)
def test_executed_nsenter_is_forbidden(cmd):
    assert _forbidden(cmd)
