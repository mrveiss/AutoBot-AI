# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A value with an SSOT definition is not written out again under the same name (#19730).

The scan groups every assignment, and every pydantic ``Field(default=...)``, by
(normalised name, literal value) across the Python trees. A group with a member in an
SSOT file and a member anywhere else is a re-hardcode: changing the SSOT value would
leave the copy behind. Each copy imports the SSOT symbol instead, or is renamed when it
is a different concept that only shares the name. A literal passed as a call argument, set
as a parameter default (bare or inside ``Query(...)`` and its kind), or given as the fallback
of ``.get("name", literal)`` is a copy in the same way. So is one stored under a dict key, an attribute or
a subscript, and one a blank setting falls back to: ``x.name or literal``, ``x.name if ... else literal`` (#23747).

NOT seen: a literal under a name the SSOT does not use (``l1_size`` for ``cache_l1_size``), an environment
variable's own default (``os.getenv("AUTOBOT_X", "3")``), and a default inside a longer expression.

``DISTINCT`` and ``DISTINCT_ARGUMENTS`` hold the matches that are a different concept. The names in
``DISTINCT`` can be renamed, and #19730 stays open until they are. A recorded argument is a call keyword,
parameter default or fallback whose value means something different from the SSOT setting of the same name.
Neither holds a copy of an SSOT value that waits to be fixed.
"""

from __future__ import annotations

import ast
import os
import re
from collections import Counter, defaultdict
from pathlib import Path
from unittest.mock import patch

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.ssot_config import LLMConfig, TimeoutConfig
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOT = repo_root()
_ROOTS = ("autobot-backend", "autobot_shared", "autobot-slm-backend")
SSOT = frozenset(
    {
        "autobot_shared/ssot_config.py",
        "autobot_shared/ssot_constants.py",
        "autobot_shared/ssot_llm_sampling.py",
        "autobot_shared/log_dir.py",
    }
)
_TEST_PATH = re.compile(r"(^|/)(tests?|testing|fixtures)/|_test\.py$|(^|/)test_[^/]*\.py$")

DISTINCT: dict[str, tuple[int, str]] = {
    "autobot-backend/llc/models/enums.py::CLOSED='closed'": (1, "a sprint status, not a circuit-breaker state"),
    "autobot-backend/llc/models/enums.py::PLAN='plan'": (1, "a work product type, not a permission mode"),
    "autobot-backend/config/settings.py::cache_ttl=300": (
        1,
        "config-file cache TTL (CONFIG_CACHE_TTL), not the LLM cache TTL",
    ),
    "autobot-backend/security/session_posture.py::DEFAULT='default'": (
        1,
        "a session ownership posture, not a permission mode",
    ),
    "autobot-backend/services/gateway/types.py::CLOSED='closed'": (
        1,
        "a gateway session status, not a circuit-breaker state",
    ),
    "autobot-backend/services/permission_matcher.py::DEFAULT='default'": (
        1,
        "MatchResult 'no rule matched', not a permission mode",
    ),
    "autobot-backend/skills/models.py::HTTP='http'": (
        1,
        "a skill-repo source kind (git/local/http/mcp), not a network protocol",
    ),
    "autobot-backend/type_defs/common.py::DEFAULT='default'": (1, "a chat message type, not a permission mode"),
    "autobot-slm-backend/models/manifest.py::retries=3": (
        1,
        "a manifest health-probe failure count, not an operation retry budget",
    ),
    "autobot-backend/llc/kb/ac_suggester.py::_DEFAULT_CACHE_TTL=300": (
        1,
        "the AC suggester's own cache, with its own AUTOBOT_AC_SUGGESTER_CACHE_TTL; not the LLM cache TTL",
    ),
    "autobot-backend/services/topic_retrieval_cache.py::_DEFAULT_SIMILARITY_THRESHOLD=0.7": (
        1,
        "topic text similarity; the SSOT match is ComputerVisionThresholds.SIMILARITY_THRESHOLD",
    ),
    "autobot-backend/services/workflow_automation/safety_limits.py::DEFAULT_MAX_CONCURRENT=3": (
        1,
        "a per-execution quota (ConcurrentWorkflowLimiter), not the scheduler's run slots (WorkflowConfig)",
    ),
}

_VENDOR = "names the vendor this code talks to, not the configured default provider"
_COMMAND = "one command's limit; the subprocess settings are 5, 30, 300 and 600 s, none of this length"
_DATABASE = "a database connection's limit, not an HTTP, Ollama or breaker one; TimeoutConfig has no such setting"
DISTINCT_ARGUMENTS: dict[str, tuple[int, str]] = {
    "autobot-backend/agents/classification_agent.py::timeout=10.0": (1, "how long a prompt waits for a typed line"),
    "autobot-backend/agents/graph_entity_extractor.py::similarity_threshold=0.7": (1, "fact grouping, not vision"),
    "autobot-backend/agents/knowledge_retrieval_agent.py::similarity_threshold=0.7": (1, "fact lookup, not vision"),
    "autobot-backend/agents/man_page_knowledge_integrator.py::timeout=10.0": (1, _COMMAND),
    "autobot-backend/agents/web_researcher.py::timeout=120": (1, "how long a CAPTCHA solver may take, not an LLM call"),
    "autobot-backend/api/analytics.py::timeout=10.0": (1, "how often an idle analytics socket wakes, not a call limit"),
    "autobot-backend/api/llm.py::provider='ollama'": (1, "the vendor of a local model, not the configured provider"),
    "autobot-backend/background_vectorization.py::provider='ollama'": (1, "what embedded the batch, not the setting"),
    "autobot-backend/chat_history/message_schema.py::default='default'": (1, "a message type, not a permission mode"),
    "autobot-backend/integrations/database_integration.py::timeout=10.0": (3, _DATABASE),
    "autobot-backend/integrations/database_integration.py::timeout=30.0": (1, _DATABASE),
    "autobot-backend/knowledge/connectors/jira.py::page_size=50": (1, "issues per Jira API request, not a list page"),
    "autobot-backend/knowledge/retrieval_gate.py::default='default'": (1, "a run label, not a permission mode"),
    "autobot-backend/llm_shared/providers/ollama.py::provider='ollama'": (3, _VENDOR),
    "autobot-backend/llm_shared/providers/ollama_response.py::provider='ollama'": (1, _VENDOR),
    "autobot-backend/rlm/rag_refiner.py::quality_threshold=0.6": (1, "query refinement, not a workflow step's score"),
    "autobot-backend/services/ai_stack_client.py::provider='ollama'": (1, _VENDOR),
    "autobot-backend/services/npu_client.py::timeout=120.0": (1, "an audio transcription's limit, not an LLM call's"),
    "autobot-backend/services/npu_worker_manager.py::check_interval=30": (1, "dead-worker polling, not cache pressure"),
    "autobot-backend/utils/async_stream_processor.py::provider='ollama'": (3, "picks a stream parser, not a provider"),
    "autobot-backend/utils/request_batcher.py::similarity_threshold=0.7": (2, "request grouping, not vision"),
    "autobot-slm-backend/api/code_sync.py::timeout=10.0": (1, _COMMAND),
    "autobot-slm-backend/api/code_sync.py::timeout=120.0": (5, _COMMAND),
    "autobot-slm-backend/api/llm_config.py::provider='ollama'": (3, _VENDOR),
    "autobot-slm-backend/services/agent_seeder.py::llm_provider='ollama'": (1, _VENDOR),
    "autobot-slm-backend/services/replication.py::timeout=120": (1, _COMMAND),
    "autobot-slm-backend/services/service_orchestrator.py::default_host='127.0.0.1'": (
        1,
        "the SLM checking itself on loopback, not the Ollama host",
    ),
    "autobot-slm-backend/services/sync_orchestrator.py::timeout=120": (2, _COMMAND),
    "autobot_shared/circuit_breaker.py::failure_threshold=3": (1, "a demo decorator, not the LLM breaker"),
    # Stored under a key or attribute, or fallen back to (#23747).
    "autobot-backend/api/api_benchmarks.py::log_level='INFO'": (1, "a sample payload to serialise, not a setting"),
    "autobot-backend/api/sequential_thinking_mcp.py::default='default'": (1, "a session id, not a permission mode"),
    "autobot-backend/api/structured_thinking_mcp.py::default='default'": (3, "a session id, not a permission mode"),
    "autobot-backend/api/vnc_mcp.py::default='default'": (1, "a session id, not a permission mode"),
    "autobot-backend/api/ws_security.py::http='http'": (1, "maps a URL scheme to its family (ws to http)"),
    "autobot-backend/api/ws_security.py::https='https'": (1, "maps a URL scheme to its family (wss to https)"),
    "autobot-backend/npu_semantic_search.py::similarity_threshold=0.7": (2, "search result relevance, not vision"),
    "autobot-backend/utils/degradation_cache.py::similarity_threshold=0.7": (1, "request text similarity, not vision"),
    "autobot-backend/utils/monitoring_alerts.py::check_interval=30": (1, "alert rule evaluation, not cache pressure"),
    "autobot_shared/live_service_probe.py::redis=6379": (1, "the port a redis:// URL implies, not the configured one"),
    "autobot_shared/tracing.py::namespace='autobot'": (1, "OpenTelemetry's, not the Redis key prefix"),
}


def normalise(name: str) -> str:
    """``DEFAULT_TIMEOUT``, ``_DEFAULT_TIMEOUT``, ``_timeout`` and ``llm_timeout`` all name a timeout.

    Leading underscores go first, so ``_DEFAULT_RETRIES`` meets ``DEFAULT_RETRIES`` (#19730 review).
    """
    bare = re.sub(r"^default_", "", name.lstrip("_"), flags=re.IGNORECASE).lower()
    return re.sub(r"^(llm_|ollama_)", "", bare)


def _literal(value: ast.AST | None) -> object | None:
    """The literal a binding sets, reading through ``Field(default=...)``; None when not one."""
    if isinstance(value, ast.Call) and getattr(value.func, "id", getattr(value.func, "attr", "")) == "Field":
        value = next((k.value for k in value.keywords if k.arg == "default"), value.args[0] if value.args else None)
    if not isinstance(value, ast.Constant) or isinstance(value.value, bool):
        return None
    v = value.value
    if isinstance(v, str):
        return v if 3 <= len(v) <= 80 else None
    return v if isinstance(v, int | float) and v not in (0, 1, -1) else None


def bindings(source: str) -> list[tuple[str, object]]:
    """``(name, literal)`` for every single-name assignment in *source* that binds a literal."""
    out = []
    for node in ast.walk(parse_cache.parse(source)):
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name, value = node.target.id, node.value
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name, value = node.targets[0].id, node.value
        else:
            continue
        literal = _literal(value)
        if literal is not None:
            out.append((name, literal))
    return out


def _is_field(call: ast.Call) -> bool:
    return getattr(call.func, "id", getattr(call.func, "attr", "")) == "Field"


_REQUEST_DEFAULTS = frozenset({"Query", "Body", "Form", "Path", "Header"})


def _parameter_default(default: ast.AST | None) -> ast.AST | None:
    """The value a parameter falls back to, reading through ``Query(10)`` and ``Query(default=10)``."""
    if not isinstance(default, ast.Call):
        return default
    if getattr(default.func, "id", getattr(default.func, "attr", "")) in _REQUEST_DEFAULTS:
        first = default.args[0] if default.args else None
        return next((k.value for k in default.keywords if k.arg == "default"), first)
    return default


_KEYED_READS = frozenset({"get", "pop", "get_nested", "setdefault"})


def _key(node: ast.AST | None) -> str:
    """The last part of a string key: ``"backend.max_retries"`` names ``max_retries``; ``""`` when not a string."""
    return node.value.rsplit(".", 1)[-1] if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""


def _keyed_read(call: ast.Call) -> tuple[str, ast.AST | None]:
    """``(name, default)`` of ``x.get("name", d)``, its kind, or ``getattr(x, "name", d)``; else ``("", None)``."""
    args = call.args[1:] if getattr(call.func, "id", "") == "getattr" else call.args
    if not args or (args is call.args and getattr(call.func, "attr", "") not in _KEYED_READS):
        return "", None
    return _key(args[0]), args[1] if len(args) == 2 else None


def _name_of(node: ast.AST) -> str:
    """The name behind ``x``, ``a.x``, ``a["x"]``, ``a.get("x")`` or ``int(x)``; else ``""``."""
    if isinstance(node, ast.Call):
        cast = getattr(node.func, "id", "") in {"int", "float", "str"} and len(node.args) == 1
        return _name_of(node.args[0]) if cast else _keyed_read(node)[0]
    return getattr(node, "id", "") or getattr(node, "attr", "") or _key(getattr(node, "slice", None))


def _stored(node: ast.AST) -> list[tuple[str, ast.AST | None]]:
    """``(name, value)`` for each dict item, attribute or subscript store, and blank-setting fallback at *node*."""
    if isinstance(node, ast.Dict):
        return [(_key(k), v) for k, v in zip(node.keys, node.values)]
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
        return [(_name_of(node.values[-2]), node.values[-1])]
    if isinstance(node, ast.IfExp):
        return [(_name_of(node.body), node.orelse), (_name_of(node.orelse), node.body)]
    if isinstance(node, ast.Assign | ast.AnnAssign):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        return [(_name_of(t), node.value) for t in targets if isinstance(t, ast.Attribute | ast.Subscript)]
    return []


def arguments(source: str) -> list[tuple[str, object]]:
    """``(name, literal)`` for every literal passed, stored under a key or attribute, or fallen back to in *source*.

    ``Field(...)`` is left to :func:`bindings`, which names the value after the field.
    """
    pairs: list[tuple[str, ast.AST | None]] = []
    for node in ast.walk(parse_cache.parse(source)):
        if isinstance(node, ast.Call) and not _is_field(node):
            pairs += [(k.arg, k.value) for k in node.keywords if k.arg] + [_keyed_read(node)]
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            args = node.args
            positional = [*args.posonlyargs, *args.args]
            defaults = [*zip(reversed(positional), reversed(args.defaults)), *zip(args.kwonlyargs, args.kw_defaults)]
            pairs += [(a.arg, _parameter_default(d)) for a, d in defaults]
        else:
            pairs += _stored(node)
    # Only a bare literal: ``x=Field(default=3)`` as an argument is not one.
    literals = [(name, _literal(value)) for name, value in pairs if name and isinstance(value, ast.Constant)]
    return [(name, value) for name, value in literals if value is not None]


def argument_occurrences(sources: dict[str, str]) -> Counter[str]:
    """How many times each ``path::name=value`` literal argument occurs, SSOT files excluded."""
    return Counter(
        f"{rel}::{name}={value!r}"
        for rel, source in sources.items()
        if rel not in SSOT
        for name, value in arguments(source)
    )


def argument_copies(sources: dict[str, str]) -> Counter[str]:
    """``path::name=value`` -> occurrences, for every argument that repeats a value an SSOT file defines."""
    defined = {(normalise(n), repr(v)) for rel in SSOT & sources.keys() for n, v in bindings(sources[rel])}
    copies = Counter()
    for key, count in argument_occurrences(sources).items():
        name, value = key.split("::", 1)[1].split("=", 1)
        if (normalise(name), value) in defined:
            copies[key] = count
    return copies


def argument_ratchet(sources: dict[str, str], recorded: dict[str, int]) -> tuple[list[str], list[str]]:
    """``(new, stale)``: copies beyond their recorded count, and records whose argument is gone or converted.

    Stale is read from every literal argument, so a record does not go stale when only the SSOT value moved.
    """
    found, every = argument_copies(sources), argument_occurrences(sources)
    new = sorted(f"{k} x{n}" for k, n in found.items() if n > recorded.get(k, 0))
    return new, sorted(f"{k} x{n}, now {every[k]}" for k, n in recorded.items() if every[k] < n)


def occurrences(sources: dict[str, str]) -> Counter[str]:
    """How many times each ``path::name=value`` literal binding occurs, SSOT files excluded."""
    return Counter(
        f"{rel}::{name}={literal!r}"
        for rel, source in sources.items()
        if rel not in SSOT
        for name, literal in bindings(source)
    )


def rehardcodes(sources: dict[str, str]) -> Counter[str]:
    """``path::name=value`` -> occurrences, for every copy of a value an SSOT file defines.

    Counted, not a set: a second identical binding in a recorded file is a new copy, and fixing one
    of two is visible (#19730 review).
    """
    groups: dict[tuple[str, str], set[str]] = defaultdict(set)
    for rel, source in sources.items():
        for name, literal in bindings(source):
            groups[(normalise(name), repr(literal))].add(rel)
    copies = Counter()
    every = occurrences(sources)
    for key, count in every.items():
        rel, binding = key.split("::", 1)
        name, value = binding.split("=", 1)
        files = groups[(normalise(name), value)]
        if files & SSOT and len(files) > 1:
            copies[key] = count
    return copies


def _live_paths(root: Path) -> list[str]:
    """Tracked non-test Python under the three roots; ``[]`` on an empty tree, so the floor refuses it."""
    try:
        paths = tracked_paths(root, *(f"{r}/*.py" for r in _ROOTS))
    except EmptyEnumeration:
        return []
    return [p for p in paths if not _TEST_PATH.search(p)]


REACH = declare(
    "ssot-rehardcode-scan-19730",
    discover=_live_paths,
    growth=300,
    what="non-test Python files scanned for a re-hardcoded SSOT value (#19730)",
    roots=_ROOTS,
)


def _live_sources() -> dict[str, str]:
    return {p: (_ROOT / p).read_text(encoding="utf-8") for p in REACH.examined(_ROOT)}


def test_no_ssot_value_is_rehardcoded_on_the_live_tree() -> None:
    sources = _live_sources()
    found, every = rehardcodes(sources), occurrences(sources)
    recorded = {key: count for key, (count, _why) in DISTINCT.items()}
    new = sorted(f"{k} x{n}" for k, n in found.items() if n > recorded.get(k, 0))
    # Stale when the binding itself is gone or converted -- not when the SSOT value moved (#19730 review).
    stale = sorted(f"{k} x{n}, now {every[k]}" for k, n in recorded.items() if every[k] < n)
    assert not new, "import the SSOT symbol, or rename a different concept:\n" + "\n".join(new)
    assert not stale, "fixed or gone -- delete the record entry:\n" + "\n".join(stale)


def test_no_argument_repeats_an_ssot_value_on_the_live_tree() -> None:
    recorded = {key: count for key, (count, _why) in DISTINCT_ARGUMENTS.items()}
    new, stale = argument_ratchet(_live_sources(), recorded)
    assert not new, "read the SSOT symbol, or record why it is a different concept:\n" + "\n".join(new)
    assert not stale, "fixed or gone -- lower or delete the record entry:\n" + "\n".join(stale)


def test_a_planted_argument_copy_is_caught() -> None:
    sources = {
        "autobot_shared/ssot_llm_sampling.py": "DEFAULT_TEMPERATURE = 0.7\n",
        "autobot_shared/ssot_constants.py": "class Q:\n    DEFAULT_TOP_K: int = 10\n",
        "autobot-backend/call.py": "chat(prompt, temperature=0.7)\nchat(prompt, temperature=0.2)\n",
        "autobot-backend/param.py": "def f(q, top_k: int = 10): ...\nasync def g(q, *, limit, top_k=10): ...\n",
        "autobot-backend/route.py": (
            "def f(top_k: int = Query(10, ge=1)): ...\ndef g(top_k=fastapi.Body(default=10)): ...\n"
        ),
        "autobot-backend/get.py": (
            "k = args.get('top_k', 10)\np = args.pop('top_k', 10)\nn = args.get('other', 10)\nm = args.get(name, 10)\n"
        ),
        "autobot-backend/field.py": "class M(BaseModel):\n    size: int = Field(default=5, top_k=10)\n",
        "autobot-backend/ok.py": "def f(top_k=QueryDefaults.DEFAULT_TOP_K, other=10): ...\n",
    }
    assert argument_copies(sources) == {
        "autobot-backend/call.py::temperature=0.7": 1,
        "autobot-backend/param.py::top_k=10": 2,
        "autobot-backend/route.py::top_k=10": 2,
        "autobot-backend/get.py::top_k=10": 2,
    }


def test_a_planted_stored_or_fallback_copy_is_caught() -> None:
    sources = {
        "autobot_shared/ssot_constants.py": "class Q:\n    DEFAULT_TOP_K: int = 10\n",
        "autobot-backend/dict.py": "a = {'top_k': 10, 'other': 10, **b}\nc = {name: 10, 'llm.top_k': 10}\n",
        "autobot-backend/blank.py": "a = cfg.rag.top_k or 10\nb = args.get('top_k') or 10\nc = cfg.other or 10\n"
        "d = int(cfg.top_k) or 10\n",
        "autobot-backend/ternary.py": (
            "a = r.top_k if r.top_k is not None else 10\nb = 10 if top_k is None else top_k\n"
        ),
        "autobot-backend/store.py": "self.top_k = 10\nself.top_k: int = 10\nd['top_k'] = 10\nself.other = 10\n",
        "autobot-backend/read.py": (
            "a = c.get_nested('rag.top_k', 10)\nb = getattr(c, 'top_k', 10)\nd.setdefault('top_k', 10)\n"
        ),
        "autobot-backend/ok.py": "a = {'top_k': Q.DEFAULT_TOP_K}\nb = cfg.top_k or declared_default('rag.top_k')\n",
    }
    assert argument_copies(sources) == {
        "autobot-backend/dict.py::top_k=10": 2,
        "autobot-backend/blank.py::top_k=10": 3,
        "autobot-backend/ternary.py::top_k=10": 2,
        "autobot-backend/store.py::top_k=10": 3,
        "autobot-backend/read.py::top_k=10": 3,
    }


def test_a_planted_copy_of_an_ssot_value_is_caught() -> None:
    sources = {
        "autobot_shared/ssot_constants.py": "class RetryConfig:\n    MAX_RETRIES = 5\n",
        "autobot-backend/x.py": "class C(BaseModel):\n    max_retries: int = Field(default=5, ge=0)\n",
        "autobot-backend/y.py": "_MAX_RETRIES = 5\nmax_retries = 4\nother_name = 5\n",
    }
    assert rehardcodes(sources) == {"autobot-backend/x.py::max_retries=5": 1, "autobot-backend/y.py::_MAX_RETRIES=5": 1}


def test_a_second_identical_copy_in_one_file_is_counted() -> None:
    sources = {
        "autobot_shared/ssot_constants.py": "class C:\n    QUALITY_THRESHOLD = 0.7\n",
        "autobot-backend/s.py": "class A:\n    quality_threshold = 0.7\nclass B:\n    quality_threshold = 0.7\n",
    }
    assert rehardcodes(sources) == {"autobot-backend/s.py::quality_threshold=0.7": 2}


def test_a_leading_underscore_before_default_still_normalises() -> None:
    sources = {
        "autobot_shared/ssot_constants.py": "class RetryConfig:\n    DEFAULT_RETRIES = 3\n",
        "autobot_shared/x.py": "_DEFAULT_RETRIES = 3\n_RETRY_LIMIT = 3\n",
    }
    assert rehardcodes(sources) == {"autobot_shared/x.py::_DEFAULT_RETRIES=3": 1}


def test_a_recorded_copy_stays_recorded_when_the_ssot_value_moves() -> None:
    """The copy is still there after the SSOT changes 0.7 -> 0.8; only removing it may clear the entry."""
    sources = {
        "autobot_shared/ssot_constants.py": "QUALITY_THRESHOLD = 0.8\n",
        "autobot-backend/s.py": "quality_threshold = 0.7\n",
    }
    assert rehardcodes(sources) == {}
    assert occurrences(sources)["autobot-backend/s.py::quality_threshold=0.7"] == 1


def test_a_recorded_argument_stays_recorded_when_the_ssot_value_moves() -> None:
    """The argument is still there after the SSOT changes 0.6 -> 0.65; only removing it may clear the entry."""
    key = "autobot-backend/s.py::quality_threshold=0.6"
    call = {"autobot-backend/s.py": "refine(quality_threshold=0.6)\n"}
    before = {"autobot_shared/ssot_constants.py": "QUALITY_THRESHOLD = 0.6\n"}
    after = {"autobot_shared/ssot_constants.py": "QUALITY_THRESHOLD = 0.65\n"}
    assert argument_ratchet(before | call, {}) == ([f"{key} x1"], [])
    assert argument_ratchet(before | call, {key: 1}) == ([], [])
    assert argument_ratchet(after | call, {key: 1}) == ([], []), "only the SSOT value moved"
    removed = {"autobot-backend/s.py": "refine(quality_threshold=limit)\n"}
    assert argument_ratchet(after | removed, {key: 1}) == ([], [f"{key} x1, now 0"])


def test_a_value_no_ssot_file_defines_is_not_a_rehardcode() -> None:
    sources = {"autobot-backend/a.py": 'STATUS = "failed"\n', "autobot-backend/b.py": 'status = "failed"\n'}
    assert rehardcodes(sources) == {}


def test_every_record_entry_says_why() -> None:
    assert all(n >= 1 and why.strip() for n, why in (*DISTINCT.values(), *DISTINCT_ARGUMENTS.values()))


@pytest.mark.parametrize("unusable", ["0", "-1", "nan", "inf"])
def test_an_unusable_number_of_seconds_falls_back_to_the_default(unusable, caplog) -> None:
    """The copies now read ``TimeoutConfig``: zero switches an aiohttp deadline off and ``int(nan)`` raises."""
    fields = {f.alias: name for name, f in TimeoutConfig.model_fields.items() if f.annotation is float}
    assert {"AUTOBOT_TIMEOUT_HTTP", "AUTOBOT_TIMEOUT_CONNECT", "AUTOBOT_TIMEOUT_MCP_CALL"} <= set(fields)
    with patch.dict(os.environ, dict.fromkeys(fields, unusable), clear=True), caplog.at_level("WARNING"):
        config = TimeoutConfig(_env_file=None)
    for alias, name in fields.items():
        assert getattr(config, name) == TimeoutConfig.model_fields[name].default, alias
        assert alias in caplog.text


def test_a_usable_number_of_seconds_is_kept() -> None:
    """A sub-second override is valid, and the int fields are not durations in seconds."""
    env = {"AUTOBOT_TIMEOUT_CONNECT": "0.25", "AUTOBOT_API_RETRY_ATTEMPTS": "0"}
    with patch.dict(os.environ, env, clear=True):
        config = TimeoutConfig(_env_file=None)
    assert config.connect == 0.25
    assert config.api_retry_attempts == 0


def test_the_embedding_provider_is_lowercase() -> None:
    """Readers compare it with lowercase names."""
    with patch.dict(os.environ, {"AUTOBOT_LLAMAINDEX_EMBEDDING_PROVIDER": " Ollama "}, clear=True):
        assert LLMConfig(_env_file=None).llamaindex_embedding_provider == "ollama"
