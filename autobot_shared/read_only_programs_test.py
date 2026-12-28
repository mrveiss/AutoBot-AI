# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The read-only rules both command surfaces use (#23786)."""

import pytest

from autobot_shared.read_only_programs import TAIL_FLAGS, UNBOUNDED_PATHS, ip_is_read_only, ps_is_read_only


@pytest.mark.parametrize("args", [["addr"], ["-br", "a", "show"], ["route", "get", "192.0.2.1"]])
def test_ip_reads(args: list[str]) -> None:
    assert ip_is_read_only(args)


@pytest.mark.parametrize("args", [[], ["netns", "exec", "x", "sh"], ["link", "set", "eth0", "down"], ["-b", "f"]])
def test_ip_changes_are_not_reads(args: list[str]) -> None:
    assert not ip_is_read_only(args)


def test_tail_may_not_follow() -> None:
    assert TAIL_FLAGS.match("-n5")
    assert not TAIL_FLAGS.match("-f")


def test_devices_are_unbounded() -> None:
    assert "/dev/" in UNBOUNDED_PATHS


@pytest.mark.parametrize(
    "line",
    [
        "",
        "aux",
        "-aux",
        "auxf",
        "-ef",
        "-eF",
        "-A",
        "-p 1",
        "-p1,2 -o pid,cmd",
        "-eo pid,user,%cpu",
        "-u root",
        "-C nginx",
        "-ef --sort=-%mem",
        "aux --sort=-%mem",
        "-ef --no-headers",
    ],
)
def test_ps_lists_processes(line: str) -> None:
    assert ps_is_read_only(line.split())


@pytest.mark.parametrize(
    "line",
    [
        "e",
        "auxe",
        "-auxe",
        "-aue",
        "-ue",
        "-uroot",
        "-u -1",
        "-p -1",
        "-ef e",
        "-aux -e",
        "-ef -aux",
        "-ef -O s",
        "-u e aux",
        "-p e",
        "-ef -o pid",
        "-o pid -o pid",
        "-f --format=pid",
        "-eT -H",
        "-eT --forest",
        "-eL",
        "-ef --forest",
        "-ely",
        "-o environ",
        "-eo pid,e",
        "--sort -%mem",
        "-p",
        "--pid=x",
        "-ef -E",
        "k e",
    ],
)
def test_ps_may_not_print_an_environment(line: str) -> None:
    assert not ps_is_read_only(line.split())
