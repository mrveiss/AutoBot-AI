# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No document, prompt or comment states a number of machines as AutoBot's architecture (#15194).

Roles are fixed; how many machines carry them is a choice of whoever installs AutoBot (ADR-010). One
installation's count, written down as the architecture, had spread to 54 documents, to the configuration
SSOT's comments and to the chat's own prompts, which told users that AutoBot "uses 5 VMs".

Read: every git-tracked file outside changelogs, the same files as the "no Pro edition" guard. Skipped,
because history may say what was true then: ``docs/archives/``, the decision records in ``docs/adr/``,
the mockups' sample chats, and a document that says near its top, in a quoted note, that it is historical.

Found: "6-VM", "five VMs", "3/5 VMs", "all 9 nodes" (or hosts, machines, servers) and "AutoBot needs five
machines" (or hosts, servers). Not found, so an empty result does not speak for them: one machine, a number
above nineteen, a count of nodes without "all", which mostly speaks of graphs and clusters, and a count of
hosts, machines or servers in a sentence with neither "all" nor "AutoBot" before it.
"""

from __future__ import annotations

import re

from repo_tests._paths import repo_root
from repo_tests.autobot_has_no_pro_edition_19982_test import NAME_REACH

_THIS_FILE = "repo_tests/no_fixed_machine_count_15194_test.py"
_HISTORY = ("docs/archives/", "docs/adr/", "docs/design/mockups/")
_NOTE_LINES = 40

_N = r"(?:[2-9]|1\d|two|three|four|five|six|seven|eight|nine|ten)"
FIXED_COUNT = re.compile(
    rf"(?<![\d.#§\w-]){_N}[- ](?:VMs?|virtual[- ]machines?)\b"
    r"|\b\d+/\d+ VMs?\b"
    rf"|\ball (?:the )?{_N} (?:fleet |AutoBot )?(?:VMs|nodes|hosts|machines|servers)\b"
    rf"|\bAutoBot (?:\w+ ){{1,4}}{_N} (?:\w+ )?(?:machines|hosts|servers)\b",
    re.IGNORECASE,
)

#: Every text FIXED_COUNT can match holds one of these.
_WORDS = ("vm", "virtual", "all ", "machines", "hosts", "servers")

#: A quoted note that marks the whole document as history, or corrects its count.
_HISTORICAL_NOTE = re.compile(
    r"^> (?:\W*(?:Freshness\W+|SUPERSEDED\W+)?historical\b|.*\bhistorical (?:record|reference)\b|.*#15194\))",
    re.IGNORECASE,
)

#: (path, the words found): places that do not describe the architecture.
_ALLOWED = frozenset(
    {
        # A sentence a test hands to the classifier.
        ("autobot-backend/code_intelligence/conversation_flow_analyzer_test.py", "5 VMs"),
        # The number of rows in one test's answer.
        ("autobot-frontend/src/composables/__tests__/useSystemStatus.staleState.test.ts", "two VMs"),
        # A recorded measurement and a recorded chat.
        ("autobot-infrastructure/shared/tests/performance/results/KB-ASYNC-010_SUMMARY.txt", "4 VMs"),
        ("autobot-infrastructure/shared/mcp/tools/mcp-autobot-tracker/completion_conversation.json", "all 6 VMs"),
        # Comments that say which hardcoded list is gone.
        ("autobot-slm-frontend/src/config/ssot-config.ts", "seven VMs"),
        ("autobot-slm-frontend/src/views/tools/admin/TerminalTool.test.ts", "seven VMs"),
        # The nodes of a graph in a third-party article.
        ("data/file_manager_root/Rag_optimization_methods.md", "all three nodes"),
    }
)


def is_history(rel: str, text: str) -> bool:
    """Whether *rel* records the past: by its place, or by a note near its top."""
    if rel.startswith(_HISTORY):
        return True
    return any(_HISTORICAL_NOTE.match(line) for line in text.splitlines()[:_NOTE_LINES])


def counts_in(text: str) -> list[tuple[int, str]]:
    """(line number, words found) for each fixed machine count in *text*."""
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        lowered = line.lower()
        if any(word in lowered for word in _WORDS):  # the pattern alone takes over a minute on the whole tree
            found.extend((number, match.group(0)) for match in FIXED_COUNT.finditer(line))
    return found


def _found() -> list[tuple[str, int, str]]:
    root = repo_root()
    found = []
    for rel in NAME_REACH.examined(root):
        if rel == _THIS_FILE:
            continue
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        hits = counts_in(text)
        if hits and not is_history(rel, text):
            found.extend((rel, line, words) for line, words in hits)
    return found


def test_nothing_states_a_fixed_number_of_machines() -> None:
    found = _found()
    offenders = [f"{rel}:{line}: {words!r}" for rel, line, words in found if (rel, words) not in _ALLOWED]
    assert not offenders, (
        "AutoBot has no fixed number of machines (ADR-010): name the roles, or say that a role can share a machine "
        "or have its own. A document kept as history says so in a quoted note at its top:\n" + "\n".join(offenders)
    )
    unused = _ALLOWED - {(rel, words) for rel, _line, words in found}
    assert not unused, f"these allowed places no longer hold their words, remove them: {sorted(unused)}"


def test_the_detector_finds_each_way_a_count_is_written() -> None:
    for text in (
        "Distributed 6-VM Architecture",
        "AutoBot uses 5 VMs in its distributed architecture",
        "deployed on five virtual machines",
        "3/5 VMs are reachable",
        "Node: **ALL 9 nodes**",
        "Create all 5 AutoBot VMs",
        "scrapes all 9 fleet nodes",
        "certificates for all 6 hosts",
        "AutoBot requires five machines",
        "AutoBot runs on 6 dedicated hosts",
    ):
        assert counts_in(f"first line\n{text}\n"), text
        assert counts_in(text)[0][0] == 1


def test_other_numbers_are_not_counts_of_machines() -> None:
    for text in (
        "a single VM or Docker",
        "every VM that carries a role",
        "issue #6 VMs",
        "version 1.5 VMs",
        "a graph of three nodes",
        "all nodes",
        "${reachable}/${#VMS[@]} VMs",
    ):
        assert not counts_in(text), text


def test_only_a_note_near_the_top_makes_a_document_history() -> None:
    note = "> **Historical record:** describes the installation of that time.\n"
    assert is_history("docs/x.md", "# Title\n\n" + note)
    assert is_history("docs/x.md", "> **Correction (2026-08-30, #15194):** the count is one example.\n")
    assert is_history("docs/archives/x.md", "")
    assert not is_history("docs/x.md", "# Title\n" * _NOTE_LINES + note)
    assert not is_history("docs/x.md", "> We keep historical metrics for 30 days.\n")
    assert not is_history("docs/x.md", "# Title\n\nThis historical text is no note.\n")
