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
    ["docker run --name nsenter alpine", "docker run alpine echo nsenter"],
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
    ],
)
def test_executed_nsenter_is_forbidden(cmd):
    assert _forbidden(cmd)
