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

import ast
import hashlib
import re

from repo_tests._paths import repo_root

from tools.lint import _parse_cache as parse_cache
from tools.lint._comment_syntax import code_text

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
    return names | _slm_saved_keys()


def _slm_saved_keys() -> set[str]:
    """The ``llm_*`` keys ``_settings_map`` in the SLM config route returns, read from the function's syntax tree."""
    slm = (ROOT / "autobot-slm-backend/api/llm_config.py").read_text(encoding="utf-8")
    for func in ast.walk(parse_cache.parse(slm)):
        if isinstance(func, ast.FunctionDef) and func.name == "_settings_map":
            return {
                key.value
                for node in ast.walk(func)
                if isinstance(node, ast.Dict)
                for key in node.keys
                if isinstance(key, ast.Constant) and isinstance(key.value, str) and key.value.startswith("llm_")
            }
    raise AssertionError("FIX THE SWEEP: `_settings_map` is gone from autobot-slm-backend/api/llm_config.py")


def _const_name(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _node_reads(node: ast.AST) -> set[str]:
    """The setting names one AST node reads: ``misc.<n>``, ``x["<n>"]``, ``x.get("<n>")``, ``getattr(x, "<n>")``."""
    if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
        owner = node.value.attr if isinstance(node.value, ast.Attribute) else getattr(node.value, "id", None)
        return {node.attr} if owner == "misc" else set()
    if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
        return {n for n in [_const_name(node.slice)] if n}
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
        return {n for n in [_const_name(node.args[0]) if node.args else None] if n}
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr":
        return {n for n in map(_const_name, node.args) if n}
    return set()


#: Parsed reads per ``(path, sha256 of its text)``: only the name sets are kept, never the file text itself.
_READS: dict[tuple[str, str], frozenset[str] | None] = {}


def _python_reads(rel: str, text: str) -> frozenset[str] | None:
    """The memoised :func:`_parse_reads` of *text*, keyed so the cache never pins a file's source."""
    key = (rel, hashlib.sha256(text.encode("utf-8")).hexdigest())
    if key not in _READS:
        _READS[key] = _parse_reads(text)
    return _READS[key]


def _parse_reads(text: str) -> frozenset[str] | None:
    """Every setting name the Python *text* reads in executable code, or None when it does not parse.

    Parsed, not matched: an assignment target (``config.misc.x = 1``) and a string that merely contains the text of a
    read are no reads, and a comment is not code. Only the names are kept, so the parse itself is not retained.
    """
    try:
        tree = parse_cache.parse(text)
    except (SyntaxError, ValueError):
        return None
    return frozenset(name for node in ast.walk(tree) for name in _node_reads(node))


def _is_read(name: str, rel: str, text: str) -> bool:
    """A real read: a load access in Python, or the variable/key used in an Ansible role or template.

    A comment is no read, and a YAML line that only assigns the name (``name: "10m"``) is a declaration, not a use.
    YAML comments go through the shared quote-aware stripper (#17941), so a ``#`` inside a string is data. A Python
    file that does not parse falls back to the word-bounded match on its stripped text. Accepted under-detection:
    a self-referencing ``name: "{{ name }}"`` counts as a declaration.
    """
    n = re.escape(name)
    if rel.endswith(".py") and (reads := _python_reads(rel, text)) is not None:
        return name in reads
    text = code_text(text, name=rel, strip_trailing=True)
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


def test_matcher_counts_a_load_only_never_a_write_or_a_string_that_mentions_one():
    assert not _is_read("vllm_prefix_caching", "a.py", "config.misc.vllm_prefix_caching = True")
    assert not _is_read("vllm_prefix_caching", "a.py", 'text = "config.misc.vllm_prefix_caching"')
    assert not _is_read("llm_x", "a.py", 'row["llm_x"] = 1')
    assert not _is_read("llm_x", "a.py", '"""docs: row.get("llm_x")"""')
    assert _is_read("vllm_prefix_caching", "a.py", "flag = bool(config.misc.vllm_prefix_caching)")
    assert _is_read("llm_x", "a.py", 'v = row["llm_x"]') and _is_read("llm_x", "a.py", 'getattr(cfg, "llm_x", 1)')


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
