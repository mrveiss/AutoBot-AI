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

from repo_tests._paths import repo_root

ROOT = repo_root()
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
    "llm_providers": "stored and listed by the SLM config loader; no inference path reads the row (#22809)",
    "quantization_type": "declared in the defaults only; hf_quantizer keeps its own attribute, "
    "nothing reads misc (#22809)",
}
#: setting -> a precise caveat on a reader that exists but does not yet cover every consumer.
READ_WITH_CAVEAT = {
    "llm_keep_alive": "read by the llm role (OLLAMA_KEEP_ALIVE) only: the backend request path "
    "(chat_keep_alive_field, AUTOBOT_LLM_KEEP_ALIVE) is inert until the apply flow renders that variable into the "
    "backend env (#22833)",
}


def _declared() -> set[str]:
    defaults = (ROOT / "autobot-backend/config/defaults.py").read_text(encoding="utf-8")
    start = defaults.index("def _get_local_optimization_config")
    block = defaults[start : defaults.index("\n    }", start)]
    names = set(re.findall(r'^\s{8}"(\w+)":', block, re.M))
    slm = (ROOT / "autobot-slm-backend/api/llm_config.py").read_text(encoding="utf-8")
    start = slm.index("settings_map = {")
    names |= set(re.findall(r'"(llm_\w+)": \(', slm[start : slm.index("\n    }", start)]))
    return names


def _is_read(name: str, rel: str, text: str) -> bool:
    """A real read: a word-bounded access in Python, or the variable/key used in an Ansible role or template.

    A comment is no read, and a YAML line that only assigns the name (``name: "10m"``) is a declaration, not a use.
    Accepted under-detection: a ``#`` inside a string on the same line hides the rest of that line, and a
    self-referencing ``name: "{{ name }}"`` counts as a declaration.
    """
    n = re.escape(name)
    text = re.sub(r"\{#.*?#\}", "", text, flags=re.S)  # a Jinja comment
    text = re.sub(r"(?m)(?:^|[ \t])#.*$", "", text)  # a Python / YAML comment, whole-line or trailing
    if rel.endswith(".py"):
        access = rf'\bmisc\.{n}\b|\[["\']{n}["\']\]|\.get\(\s*["\']{n}["\']|getattr\([^)]*["\']{n}["\']'
        return re.search(access, text) is not None
    text = re.sub(rf"(?m)^[ \t]*(?:-[ \t]+)?{n}[ \t]*:.*$", "", text)  # a declaration of the variable
    return re.search(rf"(?<![\w.]){n}\b", text) is not None


def _sources() -> dict[str, str]:
    out = {}
    for pattern in ("autobot-backend", "autobot_shared", "autobot-slm-backend"):
        for path in (ROOT / pattern).rglob("*"):
            rel = path.relative_to(ROOT).as_posix()
            if path.suffix in {".py", ".yml", ".j2"} and rel not in DECLARING and not SKIP.search(rel):
                out[rel] = path.read_text(encoding="utf-8", errors="ignore")
    return out


def test_matcher_rejects_a_bare_substring():
    assert not _is_read("quantization_type", "a.py", "hnsw_quantization_type = 1; self.quantization_type")
    assert _is_read("quantization_type", "a.py", "config.misc.quantization_type")
    assert _is_read("llm_x", "a.py", 'row.get("llm_x")') and _is_read("llm_x", "r.yml", "v: {{ llm_x }}")


def test_matcher_ignores_a_comment_and_a_declaration_but_keeps_an_executable_read():
    """The contrast pair: each fixture below SHOULD trip the detector, its commented / declared twin should not."""
    assert not _is_read("vllm_prefix_caching", "a.py", "# config.misc.vllm_prefix_caching")
    assert not _is_read("vllm_prefix_caching", "a.py", "x = 1  # config.misc.vllm_prefix_caching")
    assert _is_read("vllm_prefix_caching", "a.py", "x = config.misc.vllm_prefix_caching  # on")
    assert not _is_read("llm_keep_alive", "r.yml", "# llm_keep_alive removed")
    assert not _is_read("llm_keep_alive", "r.yml", 'llm_keep_alive: "10m"')
    assert not _is_read("llm_keep_alive", "r.j2", "{# {{ llm_keep_alive }} #}")
    assert _is_read("llm_keep_alive", "r.yml", 'OLLAMA_KEEP_ALIVE: "{{ llm_keep_alive }}"  # applied')
    assert _is_read("llm_keep_alive", "r.yml", "when: llm_keep_alive is defined")


def test_declared_set_is_not_empty():
    assert len(_declared()) >= 15  # an empty scan would pass the guard below for nothing


def test_every_llm_setting_has_a_reader():
    sources = _sources()
    unread = {n for n in _declared() if not any(_is_read(n, rel, text) for rel, text in sources.items())}
    assert unread == set(UNREAD), f"unread settings differ from the frozen list: {sorted(unread ^ set(UNREAD))}"


def test_caveated_settings_are_declared_read_and_not_unread():
    declared, sources = _declared(), _sources()
    for name in READ_WITH_CAVEAT:
        assert name in declared, f"{name} carries a caveat but is not a declared setting"
        assert any(_is_read(name, rel, text) for rel, text in sources.items()), f"{name} has no reader"
        assert name not in UNREAD, f"{name} cannot be both read (with a caveat) and unread"
