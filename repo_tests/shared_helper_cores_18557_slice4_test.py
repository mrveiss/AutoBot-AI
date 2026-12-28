# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18557 slice 4: the native-vm scripts share one configuration block.

Kept separate on purpose: the two `index_documentation.py` shims differ only in their depth,
and each keeps a documented command working (#18129).
"""

import re

import pytest
from repo_tests._paths import repo_root

from tools.lint._comment_syntax import code_text

NATIVE_VM = repo_root() / "autobot-infrastructure/shared/scripts/native-vm"
SCRIPTS = ("start_autobot_native.sh", "stop_autobot_native.sh", "status_autobot_native.sh")
_OWN_BLOCK = re.compile(r"^\s*(?:declare -A (?:VMS|SERVICES)\b|RED=|SSH_USER=)", re.MULTILINE)
#: An executed `source`/`.` of the common file; a comment or an echo naming it is not one (#20407). Matched
#: against `_shell_code`, so comments are removed by the shared stripper (#17941), never by this pattern.
_SOURCES_COMMON = re.compile(r'^[ \t]*(?:source|\.)[ \t]+"[^\n]*/_native_common\.sh"[ \t]*$', re.MULTILINE)
#: The four declarations the common file owns, each of which must appear exactly once (#20407).
_DECLARATIONS = {
    "VMS": re.compile(r"^\s*declare -A VMS\b", re.MULTILINE),
    "SERVICES": re.compile(r"^\s*declare -A SERVICES\b", re.MULTILINE),
    "RED": re.compile(r"^\s*RED=", re.MULTILINE),
    "SSH_USER": re.compile(r"^\s*SSH_USER=", re.MULTILINE),
}


def _shell_code(text: str) -> str:
    """*text* with every shell comment removed by the one shared stripper, so a commented line is not code."""
    return code_text(text, name="script.sh", strip_trailing=True)


def _declaration_counts(text: str) -> dict[str, int]:
    code = _shell_code(text)
    return {name: len(pattern.findall(code)) for name, pattern in _DECLARATIONS.items()}


@pytest.mark.parametrize("script", SCRIPTS)
def test_each_script_reads_the_common_block(script: str) -> None:
    text = (NATIVE_VM / script).read_text("utf-8")
    assert _SOURCES_COMMON.search(_shell_code(text)), f"{script} does not source _native_common.sh"
    assert not _OWN_BLOCK.search(text), f"{script} restates a block that lives in _native_common.sh"


def test_the_common_block_defines_what_the_scripts_read() -> None:
    counts = _declaration_counts((NATIVE_VM / "_native_common.sh").read_text("utf-8"))
    assert counts == dict.fromkeys(_DECLARATIONS, 1), counts


@pytest.mark.parametrize(
    ("source", "flagged"),
    [
        ("declare -A VMS\n", True),
        ("RED='\\033[0;31m'\n", True),
        ('SSH_USER="${AUTOBOT_SSH_USER:-autobot}"\n', True),
        ('echo -e "${RED}failed${NC}"\n', False),
        ("declare -A OTHER\n", False),
    ],
)
def test_the_detector_has_both_sides(source: str, flagged: bool) -> None:
    assert bool(_OWN_BLOCK.search(source)) is flagged


@pytest.mark.parametrize(
    ("source", "sources"),
    [
        ('source "$(dirname "$0")/_native_common.sh"\n', True),
        ('  . "${DIR}/_native_common.sh"  # shared block\n', True),
        ('# source "$DIR/_native_common.sh"\n', False),
        ('echo "see $DIR/_native_common.sh"\n', False),
        ('source ./other.sh # not /_native_common.sh"\n', False),
    ],
)
def test_only_an_executed_source_counts_as_reading_the_common_block(source: str, sources: bool) -> None:
    assert bool(_SOURCES_COMMON.search(_shell_code(source))) is sources


def test_a_repeated_declaration_cannot_hide_a_missing_one() -> None:
    complete = "declare -A VMS\ndeclare -A SERVICES\nRED=1\nSSH_USER=u\n"
    assert _declaration_counts(complete) == dict.fromkeys(_DECLARATIONS, 1)
    four_lines = "declare -A VMS\nRED=1\nRED=2\nSSH_USER=u\n"  # four matches, SERVICES missing, RED twice
    assert _declaration_counts(four_lines) != dict.fromkeys(_DECLARATIONS, 1)
    commented = "declare -A VMS\n# declare -A SERVICES\nRED=1\nSSH_USER=u\n"  # a commented declaration is not one
    assert _declaration_counts(commented)["SERVICES"] == 0
