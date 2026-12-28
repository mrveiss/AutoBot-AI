# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The worker's copy of the AudioSeal pin equals the registry's (#23316).

The worker cannot import ``autobot_shared``, so ``tts-watermark.py.j2`` carries copies of
``_REGISTRY["facebook/audioseal"]``. The template text is parsed here, never executed.
"""

from __future__ import annotations

import ast

from repo_tests._paths import repo_root

from autobot_shared.pinned_model_registry import _REGISTRY
from tools.lint._parse_cache import parse

_TEMPLATE = repo_root() / "autobot-slm-backend/ansible/roles/tts-worker/templates/tts-watermark.py.j2"


def _constants() -> dict:
    tree = parse(_TEMPLATE.read_text(encoding="utf-8"))
    found = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id.startswith("AUDIOSEAL_"):
                found[node.targets[0].id] = ast.literal_eval(node.value)
    return found


def test_the_worker_copy_equals_the_registry_entry():
    pinned = _REGISTRY["facebook/audioseal"]
    assert _constants() == {
        "AUDIOSEAL_REPO": pinned.repo_id,
        "AUDIOSEAL_REVISION": pinned.revision,
        "AUDIOSEAL_DIGESTS": dict(pinned.weight_digests),
    }


def test_the_watermark_weights_are_the_two_files_the_worker_loads():
    assert set(_REGISTRY["facebook/audioseal"].weight_digests) == {"generator_base.pth", "detector_base.pth"}
