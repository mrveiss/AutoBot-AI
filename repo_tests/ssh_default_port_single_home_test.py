# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The default SSH port has ONE home, ``DEFAULT_SSH_PORT`` in ``autobot_shared/ssot_ssh.py`` (#22391).

Python reads it through ``effective_ssh_port(node.ssh_port)`` (or the constant for a signature
default); ``autobot-frontend`` imports ``DEFAULT_SSH_PORT`` from ``@autobot/ui``
(``libs/autobot-ui/src/utils/sshPort.ts``). A literal fallback --
``ssh_port or 22``, ``ssh_port=22``, ``ssh_port: int = 22``, ``.get("ssh_port", 22)``,
``ssh_port || 22`` -- in non-test code is a second home and fails here.

``_DEFERRED`` lists the files still carrying the literal because an open PR owns them; each entry
must still match (a file that was fixed has to leave the list) so the list can only shrink.
"""

from __future__ import annotations

import re
from pathlib import Path

from repo_tests._paths import repo_root
from repo_tests._reach import declare

from tools.lint._comment_syntax import code_lines
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_REPO_ROOT = repo_root()
_NAME = r"(?:ssh_port|node_port)"
_LITERAL = re.compile(
    rf"\b{_NAME}\b\s*(?:(?:or|\|\||\?\?)\s*22\b|(?::\s*[\w |\[\]]+)?=\s*22\b|:\s*22\b)"
    rf"|\.get\(\s*[\"']{_NAME}[\"']\s*,\s*22\s*\)"
)
_SCAN = (
    "autobot-backend/*.py",
    "autobot-slm-backend/*.py",
    "autobot_shared/*.py",
    "autobot-frontend/src/*.ts",
    "autobot-frontend/src/*.vue",
    "autobot-slm-frontend/src/*.ts",
    "autobot-slm-frontend/src/*.vue",
)
_TEST_PARTS = (
    "_test.py",
    "/tests/",
    "/__tests__/",
    ".test.ts",
    ".spec.ts",
    ".stories.ts",
    "/migrations/",
    "/node_modules/",
)

#: Files an open PR owns; each still carries the literal and is left to that PR (shrink-only).
_DEFERRED = frozenset(
    {
        "autobot-slm-backend/api/nodes_execution.py",  # PR #22390
        "autobot-slm-backend/services/sync_orchestrator.py",  # PR #22390
        "autobot-slm-backend/models/schemas.py",  # PR #22418
        "autobot-slm-frontend/src/views/SetupWizardView.vue",  # PR #22659
    }
)


def _scanned(root: Path) -> list[str]:
    """Tracked non-test source files that could carry an SSH-port literal; ``[]`` on an empty tree."""
    try:
        paths = tracked_paths(root, *_SCAN)
    except EmptyEnumeration:
        return []
    return [p for p in paths if not any(part in f"/{p}" for part in _TEST_PARTS)]


#: Measured 5197 scanned sources after merging main (2026-12-06; git ls-files over _SCAN minus _TEST_PARTS);
#: pinned mid-window at 5197 - growth/2 = 4897 (#17356). A declaration new in this PR has no base declaration to
#: compute a floor from, so it pins ``floor=`` until it lands (#19676).
_SCANNED_FLOOR = 4897

REACH = declare(
    "ssh-default-port-single-home-scan",
    discover=_scanned,
    floor=_SCANNED_FLOOR,
    growth=600,
    skips=0,
    what="tracked source files scanned for a literal SSH-port fallback (#22391)",
)


def literal_lines(text: str, name: str = "x.py") -> list[str]:
    """Lines of *text* that define a literal SSH-port default, comments excluded.

    *name* picks the comment syntax (``tools.lint._comment_syntax``, #17941): ``#`` for Python, ``//`` and
    ``/* */`` for TypeScript and Vue.
    """
    return [kept.text.strip() for kept in code_lines(text, name=name) if _LITERAL.search(kept.text)]


def _offenders(root: Path) -> tuple[list[str], set[str]]:
    found, deferred_hit = [], set()
    for rel in _scanned(root):
        try:
            hits = literal_lines((root / rel).read_text(encoding="utf-8"), rel)
        except (OSError, UnicodeDecodeError):
            continue
        if rel in _DEFERRED and hits:
            deferred_hit.add(rel)
        elif hits:
            found += [f"{rel}: {h[:120]}" for h in hits]
    return found, deferred_hit


def test_known_bad_control_is_rejected() -> None:
    """The matcher fires on every spelling it exists for, and not on the fixed form."""
    bad = [
        "port = node.ssh_port or 22",
        "ssh_port=22,",
        "    ssh_port: int = 22,",
        'meta.get("ssh_port", 22)',
        "ssh_port: s.metadata?.ssh_port || 22,",
    ]
    assert all(literal_lines(line) for line in bad)
    assert not literal_lines("port = effective_ssh_port(node.ssh_port)")
    assert not literal_lines("ssh_port: DEFAULT_SSH_PORT,")


def test_no_literal_ssh_port_default() -> None:
    found, _ = _offenders(_REPO_ROOT)
    assert not found, "use effective_ssh_port()/DEFAULT_SSH_PORT (autobot_shared/ssot_ssh.py, #22391):\n" + "\n".join(
        found
    )


def test_deferred_files_still_carry_the_literal() -> None:
    _, hit = _offenders(_REPO_ROOT)
    assert hit == _DEFERRED, f"fixed file(s) must leave _DEFERRED: {sorted(_DEFERRED - hit)}"


def _first_int(pattern: str, text: str) -> int:
    match = re.search(pattern, text, re.DOTALL)
    assert match, f"pattern not found: {pattern}"
    return int(match.group(1))


def test_the_ts_and_registry_defaults_match_the_python_constant() -> None:
    """The TypeScript constant and the env-registry default are read as TEXT and equal the Python home."""
    from autobot_shared.ssot_ssh import DEFAULT_SSH_PORT  # noqa: PLC0415

    root = repo_root()
    ts = (root / "libs/autobot-ui/src/utils/sshPort.ts").read_text(encoding="utf-8")
    registry = (root / "autobot_shared/env_registry_terminal.py").read_text(encoding="utf-8")
    assert _first_int(r"export const DEFAULT_SSH_PORT\s*=\s*(\d+)", ts) == DEFAULT_SSH_PORT
    assert _first_int(r'name="AUTOBOT_SSH_PORT".*?default=(\d+)', registry) == DEFAULT_SSH_PORT
