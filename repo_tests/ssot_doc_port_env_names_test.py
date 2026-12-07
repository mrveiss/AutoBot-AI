# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SSOT architecture doc's SERVICE PORTS env block names only variables ``ssot_config`` reads (#19435).

The doc states the env names a second time, so it is a second definition that drifts. Every
``AUTOBOT_*`` name in the block must be a field alias of ``autobot_shared/ssot_config.py``.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "architecture" / "SSOT_CONFIGURATION_ARCHITECTURE.md"
SSOT = ROOT / "autobot_shared" / "ssot_config.py"
_BLOCK_START = "# SERVICE PORTS"
_BLOCK_END = "# LLM CONFIGURATION"


def _block_names(text: str) -> list[str]:
    block = text.split(_BLOCK_START, 1)[1].split(_BLOCK_END, 1)[0]
    return re.findall(r"^(AUTOBOT_[A-Z0-9_]+)=", block, flags=re.MULTILINE)


def _read_aliases(text: str) -> set[str]:
    return set(re.findall(r'alias="(AUTOBOT_[A-Z0-9_]+)"', text))


def test_every_service_port_name_in_the_doc_is_an_alias_ssot_config_reads() -> None:
    names = _block_names(DOC.read_text(encoding="utf-8"))
    assert names, "the SERVICE PORTS block lists no AUTOBOT_* names; the guard would pass on nothing"
    stale = sorted(set(names) - _read_aliases(SSOT.read_text(encoding="utf-8")))
    assert not stale, f"names the doc gives that ssot_config does not read: {stale}"


def test_the_guard_fails_on_a_stale_name() -> None:
    """The names this block carried before #19435 are not aliases, so the comparison must reject them."""
    doc = f"{_BLOCK_START}\nAUTOBOT_PORT_NPU=8081\n{_BLOCK_END}\n"
    stale = set(_block_names(doc)) - _read_aliases(SSOT.read_text(encoding="utf-8"))
    assert stale == {"AUTOBOT_PORT_NPU"}
