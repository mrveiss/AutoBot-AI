# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A company scope is an argument a caller has to give, never a default (#15989).

An optional ``company_id`` is off by default: every call site that leaves it out keeps working, unscoped, and no
diff shows it (#13704, #15930, #15931). So outside the routes, where a default is FastAPI's way to declare a query
parameter, no function in ``llc/`` gives a company parameter a default. Where "no company" has a meaning, the
parameter is still required and the caller writes ``None``; those functions are listed with that meaning.

What this does not see: a function whose ``None`` means something other than its line here says; a second class in the
same file with a method of a listed name; and a call to the work item service through a name other than the ones
:func:`_calls_without_company` knows.
"""

from __future__ import annotations

import ast
import inspect
import re
from pathlib import Path
from typing import Iterator

from autobot_shared.testfile_names import is_test_filename
from llc.services.work_item_service import WorkItemService

_LLC = Path(__file__).resolve().parent.parent
#: ``parent_org_id`` is a value a caller sets (``None`` moves a company to the top), not the scope it works in.
_COMPANY = re.compile(r"^(?!parent_|new_parent_)(\w+_)?(company|org|organization|tenant)_id$")

#: ``file::function(parameter)`` -> why leaving the company out is safe. Only for a parameter that HAS a default.
_DEFAULT_ALLOWED = {
    "services/portability.py::preview_import(target_company_id)": "the import makes a new company, none is read",
    "services/portability.py::execute_import(target_company_id)": "the import makes a new company, none is read",
}

#: ``file::function(parameter)`` -> what an explicit ``None`` means. The parameter has no default.
_NONE_HAS_A_MEANING = {
    "agent_tools.py::dispatch_llc_tool(company_id)": "a chat without a company: the tool is refused",
    "kb/diary_writer.py::write_from_run(company_id)": "an agent without a company: no work item's run",
    "scheduler/routine_scheduler.py::on_run_complete(company_id)": "an agent without a company: as write_from_run",
    "kb/diary_writer.py::_write_patterns(company_id)": "an agent without a company: the learner skips",
    "kb/write_guard.py::assert_not_writing_to_ancestor_kb(requester_org_id)": "no company: no ancestor",
    "kb/write_guard.py::assert_not_writing_to_ancestor_kb(target_org_id)": "no company: no ancestor",
    "scheduler/dispatch_gate.py::_pause_flag_reason(company_id)": "no company: only the agent's own pause",
    "services/portability.py::_refuse_agents_into_gated_company(target_company_id)": "the import makes a new company",
    "services/portability.py::_resolve_or_create_company(target_company_id)": "the import makes a new company",
    "services/routine_service.py::list(company_id)": "every company: the one scheduler runs them all",
    "services/template.py::publish(company_id)": "a template that no company owns",
    "services/template.py::list_templates(requesting_company_id)": "only public templates",
    "services/template.py::get(requesting_company_id)": "only a public template",
    "services/template.py::_check_access(requesting_company_id)": "only a public template",
    "services/template.py::_build_list_filters(company_id)": "only public templates",
    "services/workspace_lease.py::live_lease_count(company_id)": "every company: the pool has one cap for all",
}


def _sources() -> Iterator[tuple[str, str]]:
    for path in sorted(_LLC.rglob("*.py")):
        name = path.relative_to(_LLC).as_posix()
        if "tests/" in name or is_test_filename(path.name):
            continue
        yield name, path.read_text(encoding="utf-8")


def _company_params(source: str) -> Iterator[tuple[str, bool, bool]]:
    """``(function(parameter), has a default, accepts None)`` for each company parameter."""
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        a = node.args
        positional = a.posonlyargs + a.args
        defaults = [None] * (len(positional) - len(a.defaults)) + list(a.defaults)
        for param, default in [*zip(positional, defaults), *zip(a.kwonlyargs, a.kw_defaults)]:
            if _COMPANY.search(param.arg):
                kind = ast.unparse(param.annotation) if param.annotation else ""
                yield f"{node.name}({param.arg})", default is not None, bool(re.search(r"\bOptional\b|\bNone\b", kind))


def _found() -> tuple[set[str], set[str], int]:
    with_default, takes_none, seen = set(), set(), 0
    for name, source in _sources():
        if name.startswith("api/"):
            continue
        for function, default, none in _company_params(source):
            seen += 1
            if default:
                with_default.add(f"{name}::{function}")
            elif none:
                takes_none.add(f"{name}::{function}")
    return with_default, takes_none, seen


def test_the_scan_tells_a_default_from_a_required_none() -> None:
    source = (
        "def a(s, company_id=None): ...\n"
        "async def b(s, *, target_company_id: Optional[str] = None): ...\n"
        "def c(s, *, company_id: str | None): ...\n"
        "def d(s, company_id: str): ...\n"
        "def e(s, org_id: str = ''): ...\n"
        "def f(s, company_name=None, parent_org_id=None): ...\n"
    )
    assert list(_company_params(source)) == [
        ("a(company_id)", True, False),
        ("b(target_company_id)", True, True),
        ("c(company_id)", False, True),
        ("d(company_id)", False, False),
        ("e(org_id)", True, False),
    ]


def test_no_function_gives_a_company_a_default() -> None:
    with_default, _, seen = _found()
    assert seen > 100, f"only {seen} company parameters found: the scan does not see the package"
    assert with_default == set(_DEFAULT_ALLOWED), "a company parameter has no default: make the caller name it (#15989)"


def test_each_function_that_takes_no_company_says_what_that_means() -> None:
    _, takes_none, _ = _found()
    assert takes_none == set(_NONE_HAS_A_MEANING), "take a company, or list what None means there (#15989)"


def _needs_company() -> dict[str, int]:
    """Each work item service method with a required company -> its position in a call."""
    needs = {}
    for name, method in inspect.getmembers(WorkItemService, inspect.isfunction):
        params = list(inspect.signature(method).parameters.values())
        if isinstance(inspect.getattr_static(WorkItemService, name), staticmethod):
            params.insert(0, None)
        for index, param in enumerate(params):
            if param is not None and param.name == "company_id" and param.default is param.empty:
                needs[name] = index - 1 if param.kind is param.POSITIONAL_OR_KEYWORD else len(params)
    return needs


def _calls_without_company(source: str) -> list[str]:
    """Calls to the work item service that leave out a company the method requires."""
    tree = ast.parse(source)
    names = {"get_work_item_service()", "WorkItemService()"}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Call):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value, target = ast.unparse(node.value), ast.unparse(targets[0])
            if value == "service_dep(WorkItemService)":
                names.add(f"{target}()")
            elif value.startswith(("get_work_item_service(", "WorkItemService(")):
                names.add(target)
    needs, found = _needs_company(), []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in needs):
            continue
        given = len(node.args) > needs[node.func.attr] or any(k.arg == "company_id" for k in node.keywords)
        if ast.unparse(node.func.value) in names and not given:
            found.append(f"{node.func.attr}:{node.lineno}")
    return found


def test_a_route_that_leaves_the_company_out_is_found() -> None:
    route = (
        "_service = service_dep(WorkItemService)\n"
        "async def read(session, i, ctx):\n"
        "    await _service().get(session, i, company_id=str(ctx.org_id))\n"
        "    return await _service().get(session, i)\n"
        "async def move(session, i, status):\n"
        "    svc: WorkItemService = get_work_item_service()\n"
        "    await svc.transition_status(session, i, status)\n"
        "    await svc.transition_to_done(session, i, 'co')\n"
        "    await svc.update(session, i, **changes)\n"
        "    return await other.get(session, i)\n"
    )
    assert _calls_without_company(route) == ["get:4", "transition_status:7", "update:9"]


def test_every_call_to_the_work_item_service_names_a_company() -> None:
    needs = _needs_company()
    assert {"get", "update", "checkout", "release", "transition_status", "transition_to_done"} <= set(needs)
    missing = {name: calls for name, source in _sources() if (calls := _calls_without_company(source))}
    assert not missing, f"{missing} leave out the company (#15989)"
