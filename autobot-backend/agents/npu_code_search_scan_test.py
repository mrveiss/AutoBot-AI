# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Built-in patterns match as patterns, and a failed index is a failure (#24409)."""

import asyncio
import json
import os
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from agents import npu_code_search_agent as agent_module
from agents import npu_code_search_scan as scan_module
from agents.development_speedup_agent import DevelopmentSpeedupAgent
from agents.development_speedup_patterns import (
    ANTI_PATTERNS,
    CAMEL_CASE_FUNCTION,
    COMPLEX_CONDITION_PATTERNS,
    DEAD_CODE_PATTERNS,
    MISSING_DOCSTRING,
)
from agents.npu_code_search_agent_test import _AsyncView, _FakeRedis, _make_agent
from agents.npu_code_search_scan import (
    REGEX_NOT_OFFERED,
    CodeIndexError,
    PatternScan,
    ScanPattern,
    _match_file,
    count_names,
    scan_patterns,
)
from agents.npu_code_search_store import INDEX_TO_BE_REBUILT, NOT_INDEXED, CodeIndexStale, CodeNotIndexed
from api import code_search as mod
from api.code_search_declarations import build_declarations_summary
from api.schemas_code import CodeAnalyticsRequest, CodeSearchRequest
from autobot_shared.security import path_validator
from constants.ttl_constants import TTL_24_HOURS

_NAMED = {p.name: p.scan for p in (*ANTI_PATTERNS, *DEAD_CODE_PATTERNS)}
_NAMED.update({"and": COMPLEX_CONDITION_PATTERNS["and"], "or": COMPLEX_CONDITION_PATTERNS["or"]})
_NAMED.update({"camel": CAMEL_CASE_FUNCTION, "docstring": MISSING_DOCSTRING})

_DEEP = " " * 16
_LONG = "def build(first_argument: str,\n    second_argument: int,\n    third_argument: bool = False):\n"
_UNREACHABLE = "try:\n    go()\nexcept Exception:\n    log()\nexcept {}:\n    log()\n"

# (pattern, text it must find and the line it reports, text it must not find)
_CASES = [
    ("Exception Handling Anti-pattern", "except ValueError:\n    # why\n    pass\n", 1, "except E:\n    log()\n"),
    ("TODO/FIXME Comments", "x = 1  # TODO: later\n", 1, 'name = "TODO"\n'),
    ("Hardcoded Values", 'host = "localhost"\n', 1, "host = settings.host\n"),
    ("Long Parameter Lists", _LONG, 1, "def f(a, b):\n"),
    ("Deep Nesting", f"{_DEEP}if ready:\n", 1, f"{_DEEP}value = 1\n"),
    ("Star Imports", "from os import *\n", 1, "from os import path\n"),
    ("Code after return", "def f():\n    return 1\n    go()\n", 3, "def f():\n    return 1\n\ndef g():\n    pass\n"),
    ("Unreachable except clause", _UNREACHABLE.format("ValueError"), 5, _UNREACHABLE.format("KeyboardInterrupt")),
    ("Dead if conditions", "if False:\n    go()\n", 1, "if value is False:\n    go()\n"),
    ("and", "if (\n    a\n    and b\n    and c\n    and d\n):\n    go()\n", 1, "if a and b:\n    go()\n"),
    ("or", "if a or b or c or d:\n    go()\n", 1, "if a or b:\n    go()\n"),
    ("camel", "def getValue(self):\n", 1, "def get_value(self):\n"),
    ("docstring", "def f(a=g(h())) -> dict:\n    return a\n", 1, 'def f(a):\n    # note\n    """Doc."""\n'),
]


def _lines_found(name: str, text: str) -> list[int]:
    result = PatternScan(hits={name: []})
    _match_file("f.py", text, {name: _NAMED[name]}, result)
    return [hit.line_number for hit in result.hits[name]]


def test_every_built_in_pattern_has_a_case():
    assert {case[0] for case in _CASES} == set(_NAMED)


@pytest.mark.parametrize(("name", "found", "line", "not_found"), _CASES)
def test_a_built_in_pattern_means_what_its_name_says(name, found, line, not_found):
    assert _lines_found(name, found) == [line]
    assert _lines_found(name, not_found) == []


@pytest.fixture
def indexer(tmp_path, monkeypatch):
    """A code search agent over fake Redis whose project root is *tmp_path*."""
    root = tmp_path.resolve()
    monkeypatch.setattr(path_validator, "project_root", lambda: root)
    monkeypatch.setattr(agent_module, "PROJECT_ALLOWED_ROOTS", (str(root),))
    agent = _make_agent()
    agent.redis_client = _FakeRedis()
    agent.redis_async_client = _AsyncView(agent.redis_client)
    agent._generate_and_store_embeddings = AsyncMock(return_value=0)
    return agent


def _write(tmp_path, source: str) -> str:
    (tmp_path / "shop.py").write_text(source, encoding="utf-8")
    return str(tmp_path.resolve())


_SHOP = (
    "from money import (\n    euro,\n    cent as penny,\n)\n\n\n"
    "class Invoice:\n    pass\n\n\n"
    "async def total_of(items):\n    return sum(items)\n\n\n"
    "first = Invoice()\n"
    "one = total_of([1])\n"
    "two = total_of([2])\n"
)


async def _declarations(agent, root: str) -> dict:
    async def _index(path, force_reindex=False, *, source_id=None):
        return await agent.index_codebase(path, force_reindex, source_id=source_id)

    with (
        patch.object(mod, "authorize_source_access", AsyncMock()),
        patch.object(mod, "bind_root_to_source", AsyncMock(return_value=root)),
        patch.object(mod, "index_project", _index),
        patch.object(mod, "_get_code_search_agent", return_value=agent),
    ):
        request = CodeAnalyticsRequest(root_path=root, source_id="src-a")
        return json.loads((await mod.analyze_declarations(request, {"u": 1})).body)


def _by_name(body: dict, kind: str) -> dict:
    return {d["name"]: (d["definition_count"], d["usage_count"]) for d in body["declarations_by_type"][kind]}


@pytest.mark.asyncio
async def test_the_declarations_route_finds_a_class_and_a_function_with_their_usages(tmp_path, indexer):
    body = await _declarations(indexer, _write(tmp_path, _SHOP))

    assert _by_name(body, "classes") == {"Invoice": (1, 2)}
    assert _by_name(body, "functions") == {"total_of": (1, 3)}  # an async def is one definition, not two
    assert set(_by_name(body, "imports")) == {"euro", "penny"}
    assert body["summary"]["capped_pattern_types"] == []


@pytest.mark.asyncio
async def test_usages_of_all_names_are_counted_in_one_pass(tmp_path, indexer):
    walks = []
    real_walk = indexer.redis_async_client.scan_iter

    def _counting(match, count=None):
        walks.append(match)
        return real_walk(match, count)

    indexer.redis_async_client.scan_iter = _counting
    await _declarations(indexer, _write(tmp_path, _SHOP))

    # one to find the declarations, one to count every name's usages
    assert len([match for match in walks if "file:" in match]) == 2


@pytest.mark.asyncio
async def test_a_typed_regex_is_refused_by_the_route_and_the_agent(indexer):
    search = AsyncMock(return_value=[])
    request = CodeSearchRequest(query="a+", source_id="src-a", search_type="regex")
    with patch.object(mod, "authorize_source_access", AsyncMock()), patch.object(mod, "search_codebase", search):
        with pytest.raises(HTTPException) as refused:
            await mod.search_code(request, {"u": 1})

    assert (refused.value.status_code, refused.value.detail) == (400, REGEX_NOT_OFFERED)
    search.assert_not_awaited()
    with pytest.raises(ValueError, match="not offered"):
        await indexer.search_code("a+", "regex", source_id="src-a")


def _speedup(code_agent) -> DevelopmentSpeedupAgent:
    agent = DevelopmentSpeedupAgent.__new__(DevelopmentSpeedupAgent)
    agent.logger, agent.npu_code_search, agent.min_duplicate_lines = MagicMock(), code_agent, 5
    return agent


_FAILED_RUNS = [{"status": "error"}, {"status": "success", "indexed_files": 0, "errors": ["a.py: broke"]}]
_INDEX_ANALYSES = [
    "identify_code_patterns",
    "analyze_imports_and_dependencies",
    "detect_dead_code",
    "find_refactoring_opportunities",
    "analyze_code_quality_consistency",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("run", _FAILED_RUNS)
@pytest.mark.parametrize("analysis", _INDEX_ANALYSES)
async def test_a_failed_index_is_a_failure_not_nothing_found(tmp_path, analysis, run):
    speedup = _speedup(MagicMock(index_codebase=AsyncMock(return_value=run)))

    with pytest.raises(CodeIndexError) as failed:
        await getattr(speedup, analysis)(str(tmp_path))

    assert str(tmp_path) not in str(failed.value)


@pytest.mark.asyncio
async def test_a_run_where_every_file_failed_is_tried_again(tmp_path, indexer):
    indexer._index_file = AsyncMock(side_effect=OSError("broke"))
    root = _write(tmp_path, _SHOP)

    await indexer.index_codebase(root, source_id="src-a")

    assert (await indexer.index_codebase(root, source_id="src-a"))["status"] == "success"


@pytest.mark.asyncio
async def test_todo_items_are_counted_and_a_passed_cap_is_said(tmp_path, indexer):
    root = _write(tmp_path, "# TODO one\n" * 51)

    found = await _speedup(indexer).identify_code_patterns(root)

    assert found["high_priority_issues"] == 50
    assert found["capped"] is True
    assert found["patterns"][0]["capped"] is True


@pytest.mark.asyncio
async def test_the_duplicate_block_size_is_the_calls_own(tmp_path, indexer):
    block = "alpha_value = compute_the_first(1)\nbeta_value = compute_the_second(2)\ngamma = alpha_value\n"
    root = _write(tmp_path, f"{block}x = 1\n{block}")
    speedup = _speedup(indexer)

    assert (await speedup.find_duplicate_code(root, 3))["code_block_duplicates"]
    assert not (await speedup.find_duplicate_code(root))["code_block_duplicates"]
    assert speedup.min_duplicate_lines == 5


_ALL = {"todo": _NAMED["TODO/FIXME Comments"]}


def _put(root, name: str, source: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")


@pytest.mark.asyncio
async def test_an_index_whose_files_cannot_be_read_is_a_failure(tmp_path, indexer):
    root = _write(tmp_path, _SHOP)
    await indexer.index_codebase(root, source_id="src-a")
    (tmp_path / "shop.py").unlink()
    (tmp_path / "shop.py").mkdir()  # still there, and not readable

    with pytest.raises(CodeIndexError):
        await scan_patterns(indexer, "src-a", _ALL, root=root)


def _lose_entries(agent) -> None:
    for key in [k for k in agent.redis_client.data if ":file:" in k]:
        del agent.redis_client.data[key]


@pytest.mark.asyncio
async def test_lost_entries_are_indexed_again_once(tmp_path, indexer):
    root = _write(tmp_path, "# TODO one\n")
    await indexer.index_codebase(root, source_id="src-a")
    _lose_entries(indexer)

    assert len((await scan_patterns(indexer, "src-a", _ALL, root=root)).hits["todo"]) == 1

    _lose_entries(indexer)
    indexer.index_codebase = AsyncMock()  # and this time nothing comes back
    with pytest.raises(CodeIndexError):
        await scan_patterns(indexer, "src-a", _ALL, root=root)
    indexer.index_codebase.assert_awaited_once_with(root, source_id="src-a", replacing=ANY)


@pytest.mark.asyncio
async def test_a_record_of_the_older_form_is_indexed_again(tmp_path, indexer):
    root = _write(tmp_path, _SHOP)
    key = indexer._get_index_key(root, "src-a")
    indexer.redis_client.setex(key, TTL_24_HOURS, json.dumps({"root_path": root, "indexed_files": 1}))

    assert (await indexer.index_codebase(root, source_id="src-a"))["status"] == "success"


@pytest.mark.asyncio
async def test_two_folders_of_one_source_do_not_overwrite_each_other(tmp_path, indexer):
    for name in ("x", "y"):
        _put(tmp_path, f"{name}/mod.py", f"# TODO {name}\n")
        await indexer.index_codebase(str((tmp_path / name).resolve()), source_id="src-a")

    found = await scan_patterns(indexer, "src-a", _ALL, root=str((tmp_path / "x").resolve()))

    assert [hit.content for hit in found.hits["todo"]] == ["# TODO x"]


@pytest.mark.asyncio
@pytest.mark.parametrize("deleted", [["one.py"], ["one.py", "two.py"]])
async def test_a_deleted_file_is_counted_and_is_no_failure(tmp_path, indexer, deleted):
    for name in ("one.py", "two.py"):
        _put(tmp_path, name, "x = 1\n")
    root = str(tmp_path.resolve())
    await indexer.index_codebase(root, source_id="src-a")
    for name in deleted:
        (tmp_path / name).unlink()

    files = (await scan_patterns(indexer, "src-a", _ALL, root=root)).files

    assert (files.removed, files.read, files.not_read) == (len(deleted), 2 - len(deleted), 0)


@pytest.mark.asyncio
async def test_a_file_that_became_blank_loses_its_entry(tmp_path, indexer):
    root = _write(tmp_path, _SHOP)
    await indexer.index_codebase(root, source_id="src-a")
    _write(tmp_path, "\n")
    await indexer.index_codebase(root, True, source_id="src-a")

    assert not [k for k in indexer.redis_client.data if ":file:" in k]


@pytest.mark.asyncio
async def test_a_cache_that_cannot_be_read_is_skipped(tmp_path, indexer):
    root = _write(tmp_path, _SHOP)
    await indexer.index_codebase(root, source_id="src-a")
    index = dict(indexer.redis_client.data)

    def only_the_index(key):
        if key not in index:
            raise ConnectionError("down")
        return index[key]

    indexer.redis_client.get = MagicMock(side_effect=only_the_index)

    assert await indexer.search_code("class Invoice", "exact", source_id="src-a")


@pytest.mark.asyncio
@pytest.mark.parametrize(("search_type", "broken"), [("exact", "scan"), ("exact", "mget"), ("element", "smembers")])
async def test_a_store_failure_during_a_search_is_not_nothing_found(tmp_path, indexer, search_type, broken):
    await indexer.index_codebase(_write(tmp_path, _SHOP), source_id="src-a")
    down = ConnectionError("down")
    indexer.redis_client.get = MagicMock(side_effect=down)
    if broken == "scan":
        indexer.redis_async_client.scan_iter = MagicMock(side_effect=down)
    elif broken == "mget":
        indexer.redis_async_client.mget = AsyncMock(side_effect=down)
    else:
        indexer.redis_client.smembers = MagicMock(side_effect=down)

    with pytest.raises(CodeIndexError):
        await indexer.search_code("Invoice", search_type, source_id="src-a")


@pytest.mark.asyncio
async def test_refactoring_says_which_files_it_saw(tmp_path, indexer):
    root = _write(tmp_path, _SHOP)

    assert (await _speedup(indexer).find_refactoring_opportunities(root))["files"]["read"] == 1


def _numbered(count: int) -> str:
    return "".join(f"value_number_{i} = compute_something_long({i})\n" for i in range(count))


@pytest.mark.asyncio
async def test_a_repeated_run_is_one_finding_that_does_not_overlap_itself(tmp_path, indexer):
    found = await _speedup(indexer).find_duplicate_code(_write(tmp_path, _numbered(6) * 3))

    (only,) = found["code_block_duplicates"]
    assert (only["size_lines"], [line for _, line in only["locations"]]) == (6, [1, 7, 13])
    assert found["potential_savings"]["lines_of_code"] == 12


@pytest.mark.asyncio
async def test_no_line_is_counted_twice_in_the_savings(tmp_path, indexer):
    whole = _numbered(30)
    _put(tmp_path, "a.py", whole)
    _put(tmp_path, "b.py", whole)
    _put(tmp_path, "c.py", "".join(whole.splitlines(keepends=True)[9:21]))

    found = await _speedup(indexer).find_duplicate_code(str(tmp_path.resolve()))

    assert found["potential_savings"]["lines_of_code"] == 30 + 12
    assert sorted(d["size_lines"] for d in found["code_block_duplicates"]) == [12, 13, 13]


@pytest.mark.asyncio
async def test_files_that_failed_to_index_are_said_in_the_answer(tmp_path, indexer):
    _put(tmp_path, "good.py", "x = 1\n")
    _put(tmp_path, "bad.py", "y = 2\n")
    real = indexer._index_file

    async def _fail_one(path, *args):
        if path.endswith("bad.py"):
            raise OSError("broke")
        return await real(path, *args)

    indexer._index_file = _fail_one

    found = await _speedup(indexer).identify_code_patterns(str(tmp_path.resolve()))

    assert (found["files"]["read"], found["files"]["failed_to_index"]) == (1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("search_type", ["exact", "hybrid"])
async def test_a_search_over_an_unavailable_index_fails(indexer, search_type):
    indexer.redis_async_client = None
    indexer._ensure_redis = AsyncMock()
    indexer._search_code_embeddings = AsyncMock(return_value=[])

    with pytest.raises(CodeIndexError):
        await indexer.search_code("total", search_type, source_id="src-a")


def test_declaration_totals_are_counted_before_the_lists_are_cut():
    items = [
        {"name": f"n{i}", "definition_count": 4, "usage_count": 60 - i, "reusability_score": 10.0} for i in range(60)
    ]

    body = build_declarations_summary({"functions": items}, [], {}, "/r", "src-a")

    assert body["summary"]["total_declarations"] == 60
    assert body["summary"]["shortened_pattern_types"] == ["functions"]
    assert len(body["declarations_by_type"]["functions"]) == 50


@pytest.mark.asyncio
async def test_only_the_requested_folder_is_scanned_and_each_file_once(tmp_path, indexer):
    _put(tmp_path, "top.py", "# TODO top\n")
    _put(tmp_path, "sub/inner.py", "# TODO inner\n")
    root = tmp_path.resolve()
    await indexer.index_codebase(str(root), source_id="src-a")
    await indexer.index_codebase(str(root / "sub"), source_id="src-a")

    whole = await scan_patterns(indexer, "src-a", _ALL, root=str(root))
    part = await scan_patterns(indexer, "src-a", _ALL, root=str(root / "sub"))

    assert sorted(hit.content for hit in whole.hits["todo"]) == ["# TODO inner", "# TODO top"]
    assert [hit.content for hit in part.hits["todo"]] == ["# TODO inner"]


@pytest.mark.asyncio
async def test_names_are_counted_in_the_given_source_only(tmp_path, indexer):
    for name in ("a", "b"):
        _put(tmp_path, f"{name}/mod.py", "total = 1\n" * (1 if name == "a" else 3))
        await indexer.index_codebase(str((tmp_path / name).resolve()), source_id=f"src-{name}")

    assert (await count_names(indexer, "src-a", {"total"}))["total"] == 1


@pytest.mark.asyncio
async def test_a_file_above_the_size_limit_is_left_out_and_counted(tmp_path, indexer, monkeypatch):
    monkeypatch.setattr(scan_module, "MAX_FILE_BYTES", 40)
    _put(tmp_path, "small.py", "x = 1\n")
    _put(tmp_path, "large.py", "# TODO\n" + "y = 2\n" * 20)

    found = await _speedup(indexer).identify_code_patterns(str(tmp_path.resolve()))

    assert found["files"]["left_out_large"] == 1
    assert found["high_priority_issues"] == 0


@pytest.mark.asyncio
async def test_one_long_duplicate_is_one_finding(tmp_path, indexer):
    block = "".join(f"value_number_{i} = compute_something_long({i})\n" for i in range(12))
    root = _write(tmp_path, f"{block}separator = 0\n{block}")

    found = await _speedup(indexer).find_duplicate_code(root)

    (only,) = found["code_block_duplicates"]
    assert (only["size_lines"], [line for _, line in only["locations"]]) == (12, [1, 14])
    assert (found["total_duplicates"], found["capped"]) == (1, False)


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("Code after return", 'def f():\n    return """\n    text\n    """\n'),
        ("Code after return", 'def f():\n    """Say:\n        return x\n        y\n    """\n'),
        ("Star Imports", 'x = """\nfrom os import *\n"""\n'),
        ("Code after return", 'def f():\n    return f"""{g("""\n    a\n    """)}"""\n'),
        ("camel", "def setUp(self):\n    pass\ndef visit_Name(self, node):\ndef do_GET(self):\n"),
    ],
)
def test_strings_and_framework_names_are_not_findings(name, text):
    assert _lines_found(name, text) == []


def test_tab_indented_nesting_is_found():
    assert _lines_found("Deep Nesting", "\t\t\t\tif ready:\n") == [1]


def test_a_pattern_runs_on_its_own_languages_only():
    pattern = ScanPattern(_NAMED["camel"].regex, ("python", "ruby"))

    assert (pattern.applies("ruby"), pattern.applies("markdown")) == (True, False)


def _older_index(agent, root: str) -> None:
    """What a source indexed before the key change holds: relative file keys and an unversioned record."""
    scope = agent._scope("src-a")
    agent.redis_client.setex(
        f"{scope}file:shop.py", TTL_24_HOURS, json.dumps({"file_path": "shop.py", "root_path": root})
    )
    agent.redis_client.setex(agent._get_index_key(root, "src-a"), TTL_24_HOURS, json.dumps({"indexed_files": 1}))


@pytest.mark.asyncio
@pytest.mark.parametrize("search_type", ["exact", "hybrid", "element"])
@pytest.mark.parametrize(("older", "said"), [(True, INDEX_TO_BE_REBUILT), (False, NOT_INDEXED)])
async def test_a_source_without_a_current_index_is_not_no_matches(tmp_path, indexer, search_type, older, said):
    indexer._search_code_embeddings = AsyncMock(return_value=[])
    if older:
        _older_index(indexer, _write(tmp_path, _SHOP))

    with pytest.raises(CodeIndexStale, match=said):
        await indexer.search_code("Invoice", search_type, source_id="src-a")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("refusal", "said"),
    [(CodeIndexStale, "has to be built again"), (CodeNotIndexed, "has not been indexed")],
)
async def test_the_search_route_answers_409_with_a_fixed_text(refusal, said):
    stale = AsyncMock(side_effect=refusal("text of the exception"))
    request = CodeSearchRequest(query="a", source_id="src-a", search_type="exact")
    with patch.object(mod, "authorize_source_access", AsyncMock()), patch.object(mod, "search_codebase", stale):
        with pytest.raises(HTTPException) as refused:
            await mod.search_code(request, {"user_id": "u1"})

    assert refused.value.status_code == 409
    assert said in refused.value.detail and "Dev Tools" in refused.value.detail
    assert "text of the exception" not in refused.value.detail


async def _element_lines(agent, name: str) -> list[int]:
    return [found.line_number for found in await agent._search_elements(name, None, 10, "src-a")]


@pytest.mark.asyncio
async def test_a_reindex_replaces_the_elements_of_a_file(tmp_path, indexer):
    root = _write(tmp_path, "def old_name():\n    pass\n")
    await indexer.index_codebase(root, source_id="src-a")
    await indexer.index_codebase(root, True, source_id="src-a")
    assert await _element_lines(indexer, "old_name") == [1]

    _write(tmp_path, "\ndef new_name():\n    pass\n")
    await indexer.index_codebase(root, True, source_id="src-a")

    assert (await _element_lines(indexer, "old_name"), await _element_lines(indexer, "new_name")) == ([], [2])
    (tmp_path / "shop.py").unlink()
    assert await _element_lines(indexer, "new_name") == []


@pytest.mark.asyncio
async def test_a_search_says_when_the_entries_of_an_indexed_folder_are_gone(tmp_path, indexer):
    await indexer.index_codebase(_write(tmp_path, _SHOP), source_id="src-a")
    _lose_entries(indexer)

    with pytest.raises(CodeIndexStale, match=INDEX_TO_BE_REBUILT):
        await indexer.search_code("Invoice", "exact", source_id="src-a")


@pytest.mark.asyncio
async def test_other_languages_do_not_fill_an_element_search(tmp_path, indexer):
    await asyncio.to_thread((tmp_path / "a.js").write_text, "function start() {}\n", encoding="utf-8")
    await indexer.index_codebase(_write(tmp_path, "def start():\n    pass\n"), source_id="src-a")

    any_language = await indexer._search_elements("start", None, 1, "src-a")
    python_only = await indexer._search_elements("start", "python", 1, "src-a")

    assert [os.path.basename(r.file_path) for r in any_language + python_only] == ["a.js", "shop.py"]


@pytest.mark.asyncio
async def test_sections_that_find_the_entries_gone_rebuild_once(tmp_path, indexer):
    root = _write(tmp_path, "# TODO one\n")
    await indexer.index_codebase(root, source_id="src-a")
    _lose_entries(indexer)
    walks, walk = [], indexer._index_tree

    async def _counted(*args):
        walks.append(args[0])
        return await walk(*args)

    indexer._index_tree = _counted

    found = await asyncio.gather(*(scan_patterns(indexer, "src-a", _ALL, root=root) for _ in range(5)))

    assert walks == [root]
    assert [len(scan.hits["todo"]) for scan in found] == [1] * 5


@pytest.mark.asyncio
async def test_savings_use_each_copys_own_length(tmp_path, indexer):
    head = "def total(alpha_value, beta_value):\n"
    body = "    return compute_something_long(alpha_value, beta_value)\n"
    root = _write(tmp_path, head + "    # why\n" * 10 + body + "\n\n" + head + body)

    found = await _speedup(indexer).find_duplicate_code(root)

    assert found["potential_savings"]["lines_of_code"] == 2  # the second copy's lines, not the first's
