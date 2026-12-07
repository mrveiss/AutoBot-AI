# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every operator LLM setting has a non-test reader (#22809).

A setting that is saved and echoed but read by no inference path tells the operator it took effect when it did not
(keep_alive, vLLM prefix caching, speculation). The declared set is the local-optimization defaults and the SLM
``llm_*`` rows; a reader is any non-test file outside the declaring files (an Ansible role counts). A setting with no
reader yet is listed in UNREAD with its reason; the list only shrinks.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DECLARING = {
    "autobot-backend/config/defaults.py",
    "autobot-backend/api/llm_optimization.py",
    "autobot-backend/api/schemas_agent.py",
    "autobot_shared/ssot_config.py",
    "autobot-slm-backend/api/llm_config.py",
}
SKIP = re.compile(r"(_test\.py|/tests?/|conftest|test_[^/]*\.py$|repo_tests/|/migrations/|generated|secret_redaction)")
#: setting -> why nothing reads it yet. Remove the entry when a reader lands.
UNREAD = {
    "vllm_multi_step": "no engine argument wired (#22809)",
    "vllm_async_output": "no engine argument wired (#22809)",
    "llm_active_provider": "read only by the SLM config loader that stores it",
    "llm_ollama_host": "read only by the SLM config loader that stores it",
    "llm_ollama_port": "read only by the SLM config loader that stores it",
}


def _declared() -> set[str]:
    defaults = (ROOT / "autobot-backend/config/defaults.py").read_text(encoding="utf-8")
    start = defaults.index("def _get_local_optimization_config")
    block = defaults[start : defaults.index("\n    }", start)]
    names = set(re.findall(r'^\s{8}"(\w+)":', block, re.M))
    slm = (ROOT / "autobot-slm-backend/api/llm_config.py").read_text(encoding="utf-8")
    names |= set(re.findall(r'"(llm_\w+)": \(', slm[slm.index("settings_map = {") :][:1500]))
    return names


def _sources() -> dict[str, str]:
    out = {}
    for pattern in ("autobot-backend", "autobot_shared", "autobot-slm-backend"):
        for path in (ROOT / pattern).rglob("*"):
            rel = path.relative_to(ROOT).as_posix()
            if path.suffix in {".py", ".yml", ".j2"} and rel not in DECLARING and not SKIP.search(rel):
                out[rel] = path.read_text(encoding="utf-8", errors="ignore")
    return out


def test_declared_set_is_not_empty():
    assert len(_declared()) >= 15  # an empty scan would pass the guard below for nothing


def test_every_llm_setting_has_a_reader():
    sources = _sources()
    unread = {n for n in _declared() if not any(n in text for text in sources.values())}
    assert unread == set(UNREAD), f"unread settings differ from the frozen list: {sorted(unread ^ set(UNREAD))}"
