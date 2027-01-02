# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One converter per provider wire format (#16815), and one place that builds a provider client (#18560).

The Anthropic / OpenAI tool-schema dicts were inlined in five provider modules and could drift
apart. They now live once in `autobot-backend/llm_shared/providers/message_formatting.py`. The
Anthropic system/chat split is guarded separately (`one_anthropic_message_split_16815_test.py`).

The markers are dict literals in the syntax tree, so prose naming them is not a definition:
  * Anthropic tool entry: keys `name`, `description` and `input_schema`;
  * OpenAI function tool: keys `type` (value "function") and `function`;
  * a `dict(...)` call or dict literal pairing `name` with `input_schema` or `parameters`.

The converter check covers every non-test python file under `autobot-backend/llm_shared` (providers and
adapters) plus exactly two request builders outside it, listed in `_EXTRA_FILES`: `api/llm.py` and
`chat_workflow/manager.py`.
Out of scope: MCP tool registries and tool-definition modules (they define tools, they do not build
provider requests) including `api/browser_mcp.py`, and any other module not named above. See
`_inlined_formatters` for the shapes the matcher cannot see.

The client check covers every non-test python file under `_SCAN_ROOTS`. Vendor clients are built in
`_CLIENT_HOME` only, so one set of rules in `LLMService` and the base provider holds for every call; `_OWN_CLIENT` lists
each exception with its reason, and an entry that no longer builds a client fails. Not seen: a client class
bound to another name (`import ... as`, a variable), and plain HTTP calls to a vendor's address.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_SCAN_ROOTS = ("autobot-backend", "autobot_shared", "plugins", "libs")
_ROOT_DIR = "autobot-backend/llm_shared"
_EXTRA_FILES = (
    "autobot-backend/api/llm.py",
    "autobot-backend/chat_workflow/manager.py",
)
_CANONICAL = f"{_ROOT_DIR}/providers/message_formatting.py"
_ANTHROPIC_KEYS = {"name", "description", "input_schema"}
_SCHEMA_KEYS = {"input_schema", "parameters"}
_CLIENT_HOME = f"{_ROOT_DIR}/providers/"
#: The vendor SDK classes a provider talks through.
_CLIENT_CLASSES = frozenset(
    {prefix + name for prefix in ("", "Async") for name in ("OpenAI", "AzureOpenAI", "Anthropic", "Groq")}
    | {prefix + name for prefix in ("", "Async") for name in ("AnthropicVertex", "AnthropicBedrock")}
    | {"GenerativeModel"}
)
#: `{file: why it builds its own client}`.
_OWN_CLIENT = {
    "plugins/core-plugins/image-generation-plugin/tools/generate_image.py": (
        "asks for a picture, not for text: no shared provider makes images"
    ),
}


def _dict_keys(node: ast.Dict) -> set[str]:
    return {k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}


def _is_function_tool(node: ast.Dict) -> bool:
    if not {"type", "function"} <= _dict_keys(node):
        return False
    pairs = {k.value: v for k, v in zip(node.keys, node.values) if isinstance(k, ast.Constant)}
    kind = pairs["type"]
    return isinstance(kind, ast.Constant) and kind.value == "function"


def _is_dict_call(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "dict"


def _pairs_name_with_schema(keys: set[str]) -> bool:
    return "name" in keys and bool(keys & _SCHEMA_KEYS)


def _inlined_formatters(source: str) -> list[str]:
    """Names of the inlined formatter shapes `source` contains.

    Flagged: a dict literal with `name`+`description`+`input_schema`; an OpenAI function tool
    (`type`="function" + `function`); a `dict(...)` call, or any other dict literal, pairing `name` with
    `input_schema` or `parameters`.

    Known limits (not detected): a schema assembled key by key (`d["name"] = ...; d["input_schema"] = ...`),
    keys built from non-literal expressions or `**` unpacking, a dict built from `dict(zip(...))` or a
    comprehension, and a tool dict whose `name` is added after the schema in a separate statement.
    """
    found: list[str] = []
    for node in ast.walk(parse_cache.parse(source)):
        if isinstance(node, ast.Dict) and _ANTHROPIC_KEYS <= _dict_keys(node):
            found.append("anthropic tool schema dict")
        elif isinstance(node, ast.Dict) and _is_function_tool(node):
            found.append("openai function tool dict")
        elif isinstance(node, ast.Dict) and _pairs_name_with_schema(_dict_keys(node)):
            found.append("partial tool schema dict")
        elif _is_dict_call(node) and _pairs_name_with_schema({k.arg for k in node.keywords if k.arg}):
            found.append("tool schema dict() call")
    return found


@pytest.mark.parametrize(
    ("label", "source", "expected"),
    [
        (
            "anthropic tool dict",
            'x = {"name": n, "description": d, "input_schema": s}\n',
            ["anthropic tool schema dict"],
        ),
        ("openai tool dict", 'x = {"type": "function", "function": {"name": n}}\n', ["openai function tool dict"]),
        ("dict() call with input_schema", "x = dict(name=n, input_schema=s)\n", ["tool schema dict() call"]),
        ("dict() call with parameters", "x = dict(name=n, parameters=s)\n", ["tool schema dict() call"]),
        ("dict() call without a schema key", "x = dict(name=n, description=d)\n", []),
        ("partial dict with input_schema", 'x = {"name": n, "input_schema": s}\n', ["partial tool schema dict"]),
        ("partial dict with parameters", 'x = {"name": n, "parameters": s}\n', ["partial tool schema dict"]),
        ("a dict with only a schema key", 'x = {"parameters": s}\n', []),
        ("a call to the helper", "x = openai_function_tool_schemas(tools)\n", []),
        ("a non-function type dict", 'x = {"type": "text", "function": 1}\n', []),
        ("a comment naming it", '# {"type": "function", "function": 1}\nx = 1\n', []),
    ],
)
def test_the_matcher_tells_an_inlined_formatter_from_a_use(label: str, source: str, expected: list[str]) -> None:
    assert _inlined_formatters(source) == expected, label


def _is_source_python(rel: str) -> bool:
    return rel.endswith(".py") and not (
        is_test_filename(rel, include_js=False, include_conftest=False) or "/tests/" in rel
    )


def _population(root: Path) -> list[str]:
    try:
        tracked = tracked_paths(root, *_SCAN_ROOTS)
    except EmptyEnumeration:
        return []
    return [rel for rel in tracked if _is_source_python(rel)]


REACH = declare(
    "provider-tool-schema-scan",
    discover=_population,
    what="non-test python source",
    roots=_SCAN_ROOTS,
    growth=300,
    # mid-window: population 4192, window (3892, 4192). The base counts the narrower scan it had, which leaves no
    # usable floor for this one, so the pin stays until the wider scan is on the base (#19676).
    floor=4042,
)


@functools.lru_cache(maxsize=1)
def _offenders() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for rel in REACH.examined(repo_root()):
        if rel == _CANONICAL or not (rel.startswith(f"{_ROOT_DIR}/") or rel in _EXTRA_FILES):
            continue
        hits = _inlined_formatters((repo_root() / rel).read_text(encoding="utf-8"))
        if hits:
            out[rel] = hits
    return out


def _built_clients(source: str) -> list[str]:
    """Names of the vendor clients `source` builds: a call to one of `_CLIENT_CLASSES`, bare or through a module."""
    if not any(name in source for name in _CLIENT_CLASSES):
        return []  # most files name none of them, and a file is only parsed when it might
    calls = (node.func for node in ast.walk(parse_cache.parse(source)) if isinstance(node, ast.Call))
    names = [func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "") for func in calls]
    return [name for name in names if name in _CLIENT_CLASSES]


@pytest.mark.parametrize(
    ("label", "source", "expected"),
    [
        ("through its module", "import openai\nclient = openai.AsyncOpenAI(api_key=key)\n", ["AsyncOpenAI"]),
        ("by its own name", "from anthropic import Anthropic\nclient = Anthropic()\n", ["Anthropic"]),
        ("through a held module", "model = self.client.GenerativeModel(name)\n", ["GenerativeModel"]),
        ("a type check", "ok = isinstance(client, anthropic.Anthropic)\n", []),
        ("a subclass", "class Rotating(Anthropic):\n    pass\n", []),
        ("a comment naming it", "# openai.AsyncOpenAI(api_key=key)\nx = 1\n", []),
    ],
)
def test_the_matcher_tells_a_built_client_from_a_mention(label: str, source: str, expected: list[str]) -> None:
    assert _built_clients(source) == expected, label


@functools.lru_cache(maxsize=1)
def _clients() -> dict[str, list[str]]:
    sources = ((rel, (repo_root() / rel).read_text(encoding="utf-8")) for rel in REACH.examined(repo_root()))
    return {rel: built for rel, source in sources if (built := _built_clients(source))}


def _second_layers(clients: dict[str, list[str]]) -> dict[str, list[str]]:
    """The files of `clients` that neither live in the provider package nor are listed with a reason."""
    return {rel: built for rel, built in clients.items() if not rel.startswith(_CLIENT_HOME) and rel not in _OWN_CLIENT}


def test_a_planted_second_layer_is_reported_and_a_provider_is_not() -> None:
    planted = {"autobot-backend/second_layer.py": ["AsyncOpenAI"], f"{_CLIENT_HOME}new_vendor.py": ["AsyncGroq"]}
    assert _second_layers(planted) == {"autobot-backend/second_layer.py": ["AsyncOpenAI"]}


def test_only_a_provider_builds_a_provider_client() -> None:
    clients = _clients()
    assert any(rel.startswith(_CLIENT_HOME) for rel in clients), "the scan no longer sees the providers' own clients"
    assert _second_layers(clients) == {}, (
        f"#18560: {_second_layers(clients)} build a provider client outside {_CLIENT_HOME}. Ask through "
        "`services.llm_service.LLMService`; a vendor it does not know yet becomes a provider in that package."
    )
    assert set(_OWN_CLIENT) <= set(clients), "an entry of _OWN_CLIENT builds no client any more: remove it"


def test_the_scan_reaches_the_providers() -> None:
    examined = REACH.examined(repo_root())
    assert {_CANONICAL, *_EXTRA_FILES} <= set(examined)


def test_the_canonical_module_defines_each_formatter() -> None:
    hits = set(_inlined_formatters((repo_root() / _CANONICAL).read_text(encoding="utf-8")))
    assert {"anthropic tool schema dict", "openai function tool dict"} <= hits


def test_no_provider_inlines_a_formatter() -> None:
    assert _offenders() == {}, (
        f"#16815: {_offenders()} inline a provider wire-format conversion; call the converter in "
        f"{_CANONICAL} instead of copying it."
    )
