# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Every AUTOBOT_* name CONFIGURATION_GUIDE.md documents is real (#15151).

#15151 found three names (AUTOBOT_PLAYWRIGHT_HOST, AUTOBOT_PLAYWRIGHT_API_PORT,
AUTOBOT_PLAYWRIGHT_VNC_PORT) that the guide documented but nothing read --
"referenced is not the same as working." #16554 did the same for the rest, so
every name in the guide is registered in autobot_shared.env_registry.REGISTRY.
"""

from __future__ import annotations

import re

import autobot_shared.env_registry  # noqa: F401 -- side-effecting import populates REGISTRY
from autobot_shared.env_registry import REGISTRY
from autobot_shared.paths import project_root

GUIDE_PATH = "docs/guides/CONFIGURATION_GUIDE.md"


def _guide_names() -> set[str]:
    text = (project_root() / GUIDE_PATH).read_text(encoding="utf-8")
    return set(re.findall(r"\bAUTOBOT_[A-Z0-9_]+\b", text))


def test_the_guide_documents_at_least_one_name() -> None:
    assert _guide_names(), f"{GUIDE_PATH} documents no AUTOBOT_* names -- nothing for this guard to check"


def test_every_documented_name_is_registered() -> None:
    """A name nothing reads looks like a setting and does nothing; a wrong one hides the setting that works."""
    unregistered = _guide_names() - set(REGISTRY)
    assert not unregistered, (
        f"{sorted(unregistered)} are documented in {GUIDE_PATH} but not registered -- find what reads each: "
        "register it, name the setting that is read, or take it out of the guide"
    )
