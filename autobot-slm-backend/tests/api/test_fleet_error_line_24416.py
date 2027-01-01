# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The fleet update's error line never names a failure that was handled (#24416)."""

import sys
from pathlib import Path

# #12572: import api.code_sync via the shared helper, see its module docstring.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _code_sync_import import import_code_sync  # noqa: E402

import_code_sync()

from api.code_sync import _extract_ansible_fatal  # noqa: E402

_IGNORED = 'TASK [probe] **\nfatal: [vnc]: FAILED! => {"msg": "no marker"}\n...ignoring\n'


def test_the_failure_after_an_ignored_one_is_named() -> None:
    real = 'TASK [install] **\nfatal: [vnc]: FAILED! => {"msg": "no space"}\n'
    assert "no space" in _extract_ansible_fatal(_IGNORED + real)


def test_an_ignored_failure_is_not_named_when_nothing_else_failed() -> None:
    assert _extract_ansible_fatal(_IGNORED + "ERROR! the limit ran no task\n") == "ERROR! the limit ran no task"


def test_a_fatal_line_of_another_tool_is_still_named() -> None:
    line = "fatal: could not read from the remote repository"
    assert _extract_ansible_fatal(_IGNORED + line + "\nmore output\n") == line


def test_a_failure_printed_over_several_lines_is_named_with_its_message() -> None:
    record = 'fatal: [vnc]: FAILED! => {\n    "changed": false,\n    "msg": "no space"\n}\n'
    assert _extract_ansible_fatal(_IGNORED + "TASK [install] **\n" + record) == 'vnc failed at "install": no space'


def test_the_message_far_down_a_long_record_is_named() -> None:
    keys = "".join(f'    "key{number}": {number},\n' for number in range(12))
    record = "fatal: [vnc]: FAILED! => {\n" + keys + '    "msg": "no space"\n}\n'
    assert _extract_ansible_fatal("TASK [install] **\n" + record) == 'vnc failed at "install": no space'
