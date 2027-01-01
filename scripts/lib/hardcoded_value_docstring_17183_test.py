# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A docstring may cite a model tag or a source URL; the same text as a live value is refused (#17183)."""

from __future__ import annotations

import subprocess  # nosec B404  # fixed argv, no shell
from pathlib import Path

import pytest

LIB = Path(__file__).resolve().parent / "hardcoded-value-rules.sh"
_TAG = "dolphin-llama3" + ":8b"
_URL = "https://" + "ollama.invalid/library/mistral"


def _findings(tmp_path: Path, source: str) -> list[str]:
    """The records of a whole-file scan, as the commit hook runs it."""
    (tmp_path / "mod.py").write_text(source, encoding="utf-8")
    script = f'source "{LIB}"\nhv_scan_file mod.py\n'
    result = subprocess.run(
        ["bash", "-c", script], cwd=tmp_path, capture_output=True, text=True, timeout=60
    )  # nosec B603 B607  # fixed argv
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


def test_docstring_citations_pass_beside_code_that_imports_the_constant(tmp_path: Path) -> None:
    source = f'''"""Tier sizes.

Read from {_URL} ({_TAG}, 4.7 GB).
"""

from autobot_shared.ssot_config import ROUTING_MODEL


class Tiers:
    """Sizes as published for {_TAG}."""

    def size(self):
        """See {_URL}."""
        return ROUTING_MODEL
'''
    assert _findings(tmp_path, source) == []


@pytest.mark.parametrize(
    "source",
    [
        f'MODEL = "{_TAG}"\n',
        f'def load(model="{_TAG}"):\n    """Load it."""\n',
        f'TIERS = {{"small": "{_TAG}"}}\n',
        f'PROMPT = """\nUse {_TAG} for this.\n"""\n',
        f'send(\n    """\n    Use {_TAG} for this.\n    """\n)\n',
        f'def load():\n    """Load it."""; model = "{_TAG}"\n',
        f'def load():\n    """Load it.\n    """; model = "{_TAG}"\n',
        f'"""Cites it."""\nURL = "{_URL}"\n',
        f'def broken(:\n    """\n    {_URL}\n    """\n',
    ],
    ids=[
        "assigned",
        "default-argument",
        "dict-value",
        "assigned-block",
        "passed-block",
        "same-line",
        "closing-line",
        "url",
        "unparsed-file",
    ],
)
def test_a_live_value_is_still_refused(tmp_path: Path, source: str) -> None:
    assert len(_findings(tmp_path, source)) == 1
