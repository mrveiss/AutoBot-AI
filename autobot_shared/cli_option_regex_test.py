# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22000: the shared option run takes `-X value`, `-Xvalue` and bare flags, and stays linear."""

import re
import time

import pytest

from autobot_shared.cli_option_regex import option_run
from autobot_shared.regex_whitespace import WS

TARGET = re.compile(rf"\bcmd{WS}+{option_run('pC')}run\b")


@pytest.mark.parametrize(
    "text",
    [
        "cmd run",
        "cmd -v run",
        "cmd -p 22 run",
        "cmd -C dir run",
        "cmd -p22 run",
        "cmd -v -p 22 -x run",
        "cmd --long run",
    ],
)
def test_run_is_reached_through_every_option_form(text):
    assert TARGET.search(text)


@pytest.mark.parametrize("text", ["cmd -p run", "cmd -p 22", "cmd runx", "cmd 22 run", "cmd - run"])
def test_what_is_not_the_command_is_still_missed(text):
    # `-p run` spends `run` as the value of -p, so no target is left.
    assert not TARGET.search(text)


@pytest.mark.parametrize(
    "text",
    [
        "cmd " + "-p 1 " * 50_000 + "z",
        "cmd " + "-p -p " * 50_000 + "z",
        "cmd " + "-C" * 50_000,
        "cmd -p" + "\x7f" * 50_000,
    ],
)
def test_search_is_linear_on_a_long_option_run(text):
    start = time.perf_counter()
    TARGET.search(text)
    assert time.perf_counter() - start < 2.0
