# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""New code that nothing connects to fails CI; existing cases are frozen, and only shrink (#20512).

Built, merged, never wired: the chat frontend never called the approval resume route (#20401),
``file_cleanup_queue`` has no consumer (#20234), role credentials are attached and never used at
runtime, ``get_api_key_user`` is reachable only through a dependency no route uses. This guard
fails a change that adds the next one.

WHAT IT FAILS ON
----------------
Detected, compared with ``unconnected_code_baseline.txt`` (a key not in it fails):

``module:``  a backend module (autobot-backend, autobot-slm-backend, autobot_shared) that no
             production file imports, names as a dotted string, or launches. Population form of
             ``pipeline-scripts/check-new-module-callers.sh`` -- see ``_unconnected_modules``.
``route:``   a route decorator in the two backends that no frontend, production client or
             declared external prefix calls -- see ``_unconnected_routes``.
``queue:``   a Redis list or stream pushed and never read -- see ``_unconnected_stores``.
``table:``   a SQL table defined and never read or written -- see ``_unconnected_stores``.
``frontend:`` a frontend source file no production file imports and no ``import.meta.glob`` reaches -- see
             ``_unconnected_frontend`` (#21583).

``declared:`` entries are hand-recorded for what no detector can see; each is true only while its
stated set of referencing files is exactly the live one.

WHAT IT CANNOT SEE (each detector's module docstring has the full list)
------------------------------------------------------------------------
* A function nobody calls inside a module somebody imports. Only module, route, queue and table
  granularity exists; a new function in an old module is not seen.
* A caller of a route, queue or table that is itself dead, and modules that import only each other. (A chain of
  modules that ends in one nobody imports is reported whole.)
* A caller that builds its path or key at runtime.
* Loading by directory scan (plugins, ``skills/builtin``, migrations): no textual reference.
* Redis keys held in a variable or another module's constant; non-list/stream Redis types.
* Anything outside the trees named in the detectors. Ansible and shell code that is never called is not
  judged; frontend source files are judged only for having an importer (``_unconnected_frontend`` lists its limits).

WHICH CI JOB
------------
``repo_tests`` run inside the ``python-shard`` matrix of ``.github/workflows/ci.yml`` (the shard
``repo_tests/stable_shard.py`` assigns this file), reported through the **required** context
``python-suite``, which re-asserts the matrix result. It also runs in pre-push, selected by the
``roots=`` below, which name the backends and the two frontend ``src`` trees. The matrix runs only when
the ``changes`` job sees a path in ``.github/filters/python-paths.yml``; that filter covers
``autobot-frontend/src/**`` and ``autobot-slm-frontend/src/**``, so a frontend source change that removes the
last caller of a route, or the last importer of a file, is judged. A frontend file outside ``src/**`` (build
config, ``index.html``) is neither selected by pre-push nor covered by the filter; the gate reads none of them.

THE REMEDY IS WIRING, NEVER DELETION
------------------------------------
A key that fails is code somebody built. Connect it (import it, call the route from the UI or
declare its external caller, add the consumer) in the same change. The baseline never grows: if
the wiring genuinely cannot land with the code, split the code, do not add an entry. When an
entry's code is wired in, delete its line -- ``test_every_baseline_entry_is_still_unconnected``
fails until you do, which is what keeps the file shrinking.
"""

from __future__ import annotations

import functools
import re
from pathlib import Path

import pytest
from repo_tests import _unconnected_code as uc
from repo_tests import _unconnected_frontend as frontend
from repo_tests import _unconnected_modules as modules
from repo_tests import _unconnected_routes as routes
from repo_tests import _unconnected_stores as stores
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import base_text
from repo_tests._reach import declare
from repo_tests._unconnected_common import Tree
from repo_tests._unconnected_gate_fixtures import _ROUTE, _ROUTER, _WIRED, _fired, _state

from tools.lint._comment_syntax import code_lines


def _module_files(root: Path) -> list[str]:
    return modules.candidates(_state(root)[0])


def _route_files(root: Path) -> list[str]:
    tree, audit = _state(root)
    return routes.route_files(tree, audit)


def _store_files(root: Path) -> list[str]:
    return stores.store_files(_state(root)[0])


MODULES_REACH = declare(
    "unconnected-code-modules",
    discover=_module_files,
    what="non-test python modules of autobot-backend, autobot-slm-backend and autobot_shared that could have a caller",
    roots=modules.BACKEND_ROOTS,
    growth=300,
)
ROUTES_REACH = declare(
    "unconnected-code-routes",
    discover=_route_files,
    what="non-test python files of autobot-backend and autobot-slm-backend that declare a route decorator",
    roots=routes.ROUTE_ROOTS,
    growth=40,
)


def _frontend_files(root: Path) -> list[str]:
    return frontend.candidates(_state(root)[0])


FRONTEND_REACH = declare(
    "unconnected-code-frontend",
    discover=_frontend_files,
    what="production .ts, .js and .vue files of autobot-frontend and autobot-slm-frontend that could have an importer",
    roots=frontend.FRONTEND_ROOTS,
    growth=200,
)
STORES_REACH = declare(
    "unconnected-code-stores",
    discover=_store_files,
    what="non-test files of the backends, shared library and infrastructure that push to a Redis queue or define a table",
    roots=stores.STORE_ROOTS,
    growth=15,
)


@functools.lru_cache(maxsize=1)
def _live() -> frozenset[str]:
    root = repo_root()
    for reach in (MODULES_REACH, ROUTES_REACH, STORES_REACH, FRONTEND_REACH):
        reach.examined(root)  # a sweep that reached implausibly little must not read as "nothing unconnected"
    tree, audit = _state(root)
    return frozenset(uc.detected(tree, audit))


def _baseline() -> dict[str, str]:
    return uc.parse_baseline((repo_root() / uc.BASELINE_REL).read_text(encoding="utf-8"))


def _detected_entries() -> dict[str, str]:
    return {k: v for k, v in _baseline().items() if not k.startswith("declared:")}


def _declared_entries() -> list[str]:
    return [k for k in _baseline() if k.startswith("declared:")]


def test_no_new_unconnected_code() -> None:
    new = sorted(_live() - set(_baseline()))
    assert not new, (
        f"#20512: {len(new)} backend module(s), route(s), queue(s) or table(s) have nothing connected to them:\n  "
        + "\n  ".join(new[:40])
        + "\nWire them in in this change: import the module from production code, call the route from the UI "
        "(or add its external caller to EXTERNAL_CALLER_PREFIXES with who calls it), or add the consumer of the "
        "queue or table. Do not delete the code, and do not add a baseline entry: the baseline only shrinks."
    )


def test_every_baseline_entry_is_still_unconnected() -> None:
    stale = sorted(set(_detected_entries()) - _live())
    assert not stale, (
        f"#20512: {len(stale)} baseline entr(ies) are no longer unconnected -- the code was wired in, or "
        "removed. Delete these lines from repo_tests/unconnected_code_baseline.txt (the baseline only "
        "shrinks):\n  " + "\n  ".join(stale[:40])
    )


def test_every_baseline_entry_links_its_wiring_issue() -> None:
    bad = {k: v for k, v in _baseline().items() if not re.fullmatch(r"#[0-9]+", v)}
    unknown = [k for k in _baseline() if k.split(":", 1)[0] not in uc.KINDS]
    assert not bad and not unknown, f"#20512: entries without a '#<issue>' link: {bad}; unknown kinds: {unknown}"


def test_declared_entries_describe_the_live_references() -> None:
    tree = _state(repo_root())[0]
    wrong = {}
    for entry in _declared_entries():
        defining, refs = uc.declared_state(tree, entry)
        if not defining or refs != uc.declared_allowed(entry):
            wrong[entry] = {"defined in": defining, "referenced from": refs}
    assert not wrong, (
        "#20512: a declared entry no longer matches the code. A new reference means the symbol may now be "
        "wired in (delete the entry if so); no definition means it was removed:\n" + repr(wrong)
    )


#: The frozen one-time re-measures, one list per ruling (#20910, #21428, #21651, #21927, #21366, #23090): the ONLY baseline
#: additions ever allowed against a base. Adding a list here is a decision a reviewer sees; every list is also held to
#: "never grows".
REMEASURE_RELS = (
    "repo_tests/unconnected_code_remeasure_20910.txt",
    "repo_tests/unconnected_code_remeasure_21428.txt",
    "repo_tests/unconnected_code_remeasure_21651.txt",
    "repo_tests/unconnected_code_remeasure_21583.txt",
    "repo_tests/unconnected_code_remeasure_21927.txt",
    "repo_tests/unconnected_code_remeasure_21366.txt",
    "repo_tests/unconnected_code_remeasure_transitive_importers.txt",
)


def _remeasure_keys(text: str) -> set[str]:
    """The keys of one frozen one-time re-measure list (#20910, #21428): comment lines dropped."""
    # rstrip: a key ending in a space (a route with an empty path) loses it to the whitespace hook in this file
    return {cl.text.rstrip() for cl in code_lines(text) if cl.text}


def _frozen_text(rel: str) -> str:
    return (repo_root() / rel).read_text(encoding="utf-8")


def _frozen_keys() -> set[str]:
    """Every key named by any frozen re-measure list in the working tree."""
    return set().union(*(_remeasure_keys(_frozen_text(rel)) for rel in REMEASURE_RELS))


def _additions_beyond_the_base(current: dict[str, str], base: str, frozen: set[str]) -> list[str]:
    """Baseline keys absent from *base* that the frozen re-measure does not name. The issue an entry links never matters."""
    old_keys = uc.with_moves(uc.parse_baseline(base), repo_root())
    return sorted(k for k in current if k not in old_keys and k.rstrip() not in frozen)


def test_the_baseline_only_shrinks_against_the_base() -> None:
    base = base_text(repo_root(), uc.BASELINE_REL)
    if base is None:
        return  # this file is new at the base: the baseline is being introduced, not raised
    added = _additions_beyond_the_base(_baseline(), base, _frozen_keys())
    assert not added, f"#20512: baseline entries were added against the base: {added}. Wire the code in instead."


def _frozen_additions(now: str, base: str | None) -> list[str]:
    """Keys a frozen list names now that it did not at the base; a list new at the base is introduced, not grown."""
    if base is None:
        return []  # introduced by the change that makes the re-measure
    return sorted(_remeasure_keys(now) - _remeasure_keys(base))


@pytest.mark.parametrize("rel", REMEASURE_RELS)
def test_the_frozen_remeasure_never_grows_against_the_base(rel: str) -> None:
    grown = _frozen_additions(_frozen_text(rel), base_text(repo_root(), rel))
    assert not grown, f"#20910, #21428: the frozen one-time re-measure {rel} gained entries: {grown}"


def _stale_frozen_keys(frozen: set[str], baseline_keys) -> list[str]:
    """Frozen keys no baseline entry carries any more (the route was wired and its baseline line removed)."""
    present = {k.rstrip() for k in baseline_keys}
    return sorted(k for k in frozen if k not in present)


@pytest.mark.parametrize("rel", REMEASURE_RELS)
def test_every_frozen_remeasure_key_is_still_in_the_baseline(rel: str) -> None:
    """The frozen list shrinks with the baseline: a stale key would let a later re-addition of it pass."""
    stale = _stale_frozen_keys(_remeasure_keys(_frozen_text(rel)), _baseline())
    assert not stale, f"#20910, #21428: frozen keys no longer in the baseline; delete them from {rel}: {stale}"


def test_a_wired_route_cannot_be_re_added_through_a_stale_frozen_key() -> None:
    frozen = {"route:a.py:GET /x", "route:b.py:GET /y"}
    assert _stale_frozen_keys(frozen, {"route:a.py:GET /x": "#20970", "route:b.py:GET /y": "#20970"}) == []
    after_wiring = {"route:a.py:GET /x": "#20970"}  # /y was wired and its baseline line removed
    assert _stale_frozen_keys(frozen, after_wiring) == ["route:b.py:GET /y"]


def test_a_new_entry_linked_to_a_remeasure_issue_is_refused() -> None:
    """Linking a grouped wiring issue (#20970..#20977) does not exempt a new entry: only the frozen list does."""
    base = "route:a.py:GET /x\t#10603\n"
    planted = {"route:a.py:GET /x": "#10603", "route:new.py:GET /y": "#20970"}
    assert _additions_beyond_the_base(planted, base, frozen=set()) == ["route:new.py:GET /y"]
    assert _additions_beyond_the_base(planted, base, frozen={"route:new.py:GET /y"}) == []


def test_an_addition_named_in_no_frozen_list_is_refused_whichever_list_names_the_others() -> None:
    """Two lists excuse their own keys only: a third key, even one linked to a frozen list's issue, is an addition."""
    base = "route:a.py:GET /x\t#10603\n"
    planted = {
        "route:a.py:GET /x": "#10603",
        "route:old.py:GET /y": "#20970",
        "route:newer.py:GET /z": "#21459",
        "route:smuggled.py:GET /w": "#21459",
    }
    frozen = _remeasure_keys("# first list\nroute:old.py:GET /y\n") | _remeasure_keys("route:newer.py:GET /z\n")
    assert _additions_beyond_the_base(planted, base, frozen) == ["route:smuggled.py:GET /w"]
    assert _additions_beyond_the_base(planted, base, set()) == sorted(set(planted) - {"route:a.py:GET /x"})


def test_a_frozen_list_that_gained_a_line_against_its_base_is_refused() -> None:
    base = "# header\nroute:a.py:GET /x\nroute:b.py:GET /y\n"
    assert _frozen_additions("# header\nroute:b.py:GET /y\n", base) == []  # shrinking is fine
    assert _frozen_additions(base + "route:c.py:GET /z\n", base) == ["route:c.py:GET /z"]
    # a list new at the base is introduced, not grown
    assert _frozen_additions(base + "route:c.py:GET /z\n", None) == []


def test_the_baseline_states_what_it_cannot_see() -> None:
    header = (repo_root() / uc.BASELINE_REL).read_text(encoding="utf-8").split("\n\n", 1)[0].lower()
    assert "cannot see" in header and "shrink" in header, "the baseline header must state its boundary (rule 1)"


# ---------------------------------------------------------------------------
# Controls: each detector fires on a planted case, and the connected twin of the same case is
# clean -- so an empty result is a measurement ("looked, found nothing"), not "looked at nothing".
# Everything that is not the subject sits outside the judged backend trees, or it would itself be
# an unconnected module.
# ---------------------------------------------------------------------------


_MODULE = {"autobot-backend/pkg/planted.py": "VALUE = 1\n"}
#: A package's own declaration that its module fills a connection point (#23842).
_DECLARED = {"autobot-backend/pkg/plugin.json": '{"provides": {"planted.point": {"target": "pkg.planted:VALUE"}}}\n'}
_HOOK = {"autobot-backend/api/planted_hook.py": _ROUTER.format(prefix="webhooks", verb="post", path="planted")}
_QUEUE = {"autobot-backend/services/planted_queue.py": 'async def put(r, x):\n    await r.lpush("planted:work", x)\n'}
#: A class that runs one Lua command on the key its method is given.
_LUA_HELPER = """SCRIPT = '''
return redis.call('{command}', KEYS[1], ARGV[1])
'''


class Worker:
    async def _run(self, key):
        return await self.r.eval(SCRIPT, 1, key, "x")

    async def step(self):
        return await self._run("{key}")
"""
_TABLE = {"autobot-backend/database/schemas/planted.sql": "CREATE TABLE IF NOT EXISTS planted_jobs (id INTEGER);\n"}


@pytest.mark.parametrize(
    ("label", "files", "expected"),
    [
        ("module", _MODULE, "module:autobot-backend/pkg/planted.py"),
        ("route", {**_ROUTE, **_WIRED}, "route:autobot-backend/api/planted_route.py:GET /orphan"),
        ("queue", {**_QUEUE, **_WIRED}, "queue:autobot-backend/services/planted_queue.py:planted:work"),
        ("table", _TABLE, "table:planted_jobs"),
    ],
)
def test_a_planted_unconnected_case_fires(tmp_path: Path, label: str, files: dict[str, str], expected: str) -> None:
    assert _fired(tmp_path, files) == {expected}, label


@pytest.mark.parametrize(
    ("label", "files", "caller"),
    [
        ("module imported", _MODULE, {"scripts/use.py": "from pkg import planted\n"}),
        ("module imported relatively", _MODULE, {"autobot-backend/pkg/__init__.py": "from .planted import VALUE\n"}),
        ("module named by dotted string", _MODULE, {"scripts/use.py": 'load("pkg.planted")\n'}),
        (
            "module imported bare by a script in its own dashed directory",
            {"autobot-backend/pkg/dash-tools/planted.py": "VALUE = 1\n"},
            {"autobot-backend/pkg/dash-tools/run.py": 'import planted\n\nif __name__ == "__main__":\n    pass\n'},
        ),
        ("module launched by a unit file", _MODULE, {"deploy/x.service": "ExecStart=python -m pkg.planted\n"}),
        (
            "module declared for a point the code asks for",
            {**_MODULE, **_DECLARED},
            {"scripts/use.py": 'P = "planted.point"\n'},
        ),
        (
            "module is a __main__ script",
            {"autobot-backend/pkg/planted.py": 'if __name__ == "__main__":\n    pass\n'},
            {},
        ),
        (
            "route called by the frontend",
            {**_ROUTE, **_WIRED},
            # `main.ts` is an entry point, so the planted caller is not itself a `frontend:` candidate (#21583).
            {"autobot-frontend/src/main.ts": "get('/api/planted/orphan')\n"},
        ),
        ("route called by a script", {**_ROUTE, **_WIRED}, {"scripts/probe.py": 'URL = "/api/planted/orphan"\n'}),
        ("route under a declared external prefix", {**_HOOK, **_WIRED}, {}),
        ("queue read by a consumer", {**_QUEUE, **_WIRED}, {"scripts/w.py": 'x = await r.brpop("planted:work")\n'}),
        (
            "queue read by a Lua script through a helper",
            {**_QUEUE, **_WIRED},
            {"scripts/w.py": _LUA_HELPER.format(command="LPOP", key="planted:work")},
        ),
        ("table read by production code", _TABLE, {"scripts/j.py": 'q = "SELECT * FROM planted_jobs"\n'}),
    ],
)
def test_the_connected_twin_of_each_planted_case_is_clean(
    tmp_path: Path, label: str, files: dict[str, str], caller: dict[str, str]
) -> None:
    fired = _fired(tmp_path, {**files, **caller})
    # `_WIRED` imports the hook and route files whether or not a given case plants them.
    assert {k for k in fired if not k.startswith("module:")} == set(), label
    assert not {k for k in fired if k.startswith("module:autobot-backend/pkg")}, label


def test_a_role_file_needs_both_its_deploying_task_and_its_importing_template(tmp_path: Path) -> None:
    role = "autobot-slm-backend/ansible/roles/w"
    module = {f"{role}/files/planted.py": "VALUE = 1\n"}
    task = {f"{role}/tasks/main.yml": "- copy:\n    src: planted.py\n"}
    template = {f"{role}/templates/worker.py.j2": "import planted\n"}
    alone = {f"module:{role}/files/planted.py"}
    assert _fired(tmp_path, {**module, **task, **template}) == set()
    assert _fired(tmp_path, {**module, **task}) == alone
    assert _fired(tmp_path, {**module, **template}) == alone


def test_a_deployed_module_needs_its_task_file_and_a_script_beside_it(tmp_path: Path) -> None:
    base = "autobot-slm-backend/ansible/_shared"
    main = 'if __name__ == "__main__":\n    pass\n'
    module = {f"{base}/files/planted.py": "VALUE = 1\n", f"{base}/files/stray.py": "VALUE = 2\n"}
    script = {f"{base}/files/run.py": f"import planted\n{main}"}
    task = {f"{base}/tasks/send.yml": "loop:\n  - planted.py\n  - stray.py\n  - run.py\n"}
    stray, planted = (f"module:{base}/files/{n}.py" for n in ("stray", "planted"))
    assert _fired(tmp_path, {**module, **script, **task}) == {stray}
    assert _fired(tmp_path, {**module, **script}) == {stray, planted}
    assert _fired(tmp_path, {**module, **task}) == {stray, planted}


@pytest.mark.parametrize(
    ("label", "files", "decoy", "kind"),
    [
        (
            "a test importing the module",
            _MODULE,
            {"autobot-backend/pkg/planted_test.py": "from pkg import planted\n"},
            "module:",
        ),
        ("a declaration for a point nothing asks for", _MODULE, _DECLARED, "module:"),
        (
            "a declaration by another package",
            _MODULE,
            {
                "autobot-backend/other/plugin.json": _DECLARED["autobot-backend/pkg/plugin.json"],
                "scripts/use.py": 'P = "planted.point"\n',
            },
            "module:",
        ),
        (
            "a bare import from a directory that is a package, not a script directory",
            {"autobot-backend/pkg/planted.py": "VALUE = 1\n"},
            {"autobot-backend/pkg/__init__.py": "import planted\n"},
            "module:",
        ),
        (
            "a test calling the route",
            {**_ROUTE, **_WIRED},
            {"autobot-frontend/src/api.test.ts": "get('/api/planted/orphan')\n"},
            "route:",
        ),
        (
            "the route's own file naming its path",
            {
                **_WIRED,
                "autobot-backend/api/planted_route.py": _ROUTE["autobot-backend/api/planted_route.py"]
                + 'DOC = "/api/planted/orphan"\n',
            },
            {},
            "route:",
        ),
        (
            "a test reading the queue",
            {**_QUEUE, **_WIRED},
            {"scripts/w_test.py": 'r.brpop("planted:work")\n'},
            "queue:",
        ),
        (
            "a Lua script that only pushes to the queue",
            {**_QUEUE, **_WIRED},
            {"scripts/w.py": _LUA_HELPER.format(command="RPUSH", key="planted:work")},
            "queue:",
        ),
        (
            "a push beside a Lua script that reads another key",
            {**_QUEUE, **_WIRED},
            {
                "scripts/w.py": _LUA_HELPER.format(command="LPOP", key="planted:other")
                + '\n    async def back(self):\n        await self.r.rpush("planted:work", "x")\n'
            },
            "queue:",
        ),
        (
            "the schema's own trigger writing the table",
            _TABLE,
            {"autobot-backend/database/schemas/t.sql": "INSERT INTO planted_jobs VALUES (1);\n"},
            "table:",
        ),
    ],
)
def test_a_caller_that_does_not_count_leaves_the_case_unconnected(
    tmp_path: Path, label: str, files: dict[str, str], decoy: dict[str, str], kind: str
) -> None:
    assert any(k.startswith(kind) for k in _fired(tmp_path, {**files, **decoy})), label


_SYSTEM_ROUTES = (
    'from fastapi import APIRouter\nrouter = APIRouter(prefix="/planted")\n\n\n'
    '@router.get("/system/{i}")\nasync def a(i):\n    return {}\n\n\n'
    '@router.get("/other/{i}")\nasync def b(i):\n    return {}\n'
)


def test_a_declared_external_prefix_counts_and_an_undeclared_sibling_does_not_22212(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {"autobot-backend/api/planted_route.py": _SYSTEM_ROUTES, **_WIRED}
    monkeypatch.setitem(routes.EXTERNAL_CALLER_PREFIXES, "/api/planted/system", "a planted external caller")
    assert _fired(tmp_path, files) == {"route:autobot-backend/api/planted_route.py:GET /other/{i}"}


@pytest.mark.parametrize("served", ["/api/auth/signup", "/api/v2/secrets/system/{id}"])
def test_the_declared_identity_routes_are_external_and_their_siblings_are_not_22212(served: str) -> None:
    declared = tuple(routes.EXTERNAL_CALLER_PREFIXES)
    assert set(declared) >= {"/api/v2/secrets/system", "/api/auth/signup"}
    assert routes.covered_by(served, declared)
    for sibling in (
        "/api/v2/secrets/{id}",
        "/api/v2/secrets/{id}/access",
        "/api/v2/secrets/systemX",
        "/api/auth/signupX",
        "/api/auth/login",
        "/api/auth/logout",
        "/api/auth/refresh",
        "/api/auth/check",
        "/api/auth/jwks",
        "/api/auth/validate",
        "/api/auth/revoke-rs256-token",
    ):
        assert not routes.covered_by(sibling, declared), sibling


def test_the_module_detector_finds_a_real_module_once_its_importers_are_removed() -> None:
    """Known positive on real files: `autobot_shared/paths.py` is connected; alone, it is not."""
    root, name = repo_root(), "autobot_shared.paths"
    tree = _state(root)[0]
    # A live-root importer (not a candidate): a candidate with no caller is dead (#23090), and so is what only it imports.
    candidates = set(modules.candidates(tree))
    importer = next(
        rel
        for rel in tree.select(".py")
        if rel != "autobot_shared/paths.py"
        and rel not in candidates
        and name in modules.import_refs(rel, tree.text(rel))
    )
    real = {rel: tree.text(rel) for rel in ("autobot_shared/paths.py", importer)}
    assert "autobot_shared/paths.py" not in modules.unconnected(Tree.of_files(real))
    alone = {"autobot_shared/paths.py": real["autobot_shared/paths.py"]}
    assert modules.unconnected(Tree.of_files(alone)) == ["autobot_shared/paths.py"]


def test_a_parenthesised_import_with_comments_keeps_every_name_20907() -> None:
    """A comment on the opening line, or on a name line, must not drop the names that follow it."""
    text = (
        "from autobot_shared import (  # noqa: F401\n"
        "    alpha,  # first\n"
        "    beta,\n"
        ")\n"
        "from autobot_shared.gamma import delta  # trailing\n"
    )
    refs = modules.import_refs("autobot-backend/x.py", text)
    assert {"autobot_shared.alpha", "autobot_shared.beta", "autobot_shared.gamma"} <= refs, refs


@pytest.mark.parametrize(
    "line",
    [
        "import os; marker = '#'; import sys, pkg.planted",
        'import os; marker = "; it\'s"; from pkg import planted  # last',
        "import os; from pkg import (  # noqa: F401\n    planted,\n)",
        "from os import (\n    path,\n); import sys, pkg.planted",
    ],
)
def test_a_statement_after_an_import_on_its_line_is_read_too_21146(line: str) -> None:
    assert "pkg.planted" in modules.import_refs("autobot-backend/x.py", line + "\n")


def test_an_import_inside_a_quoted_text_on_such_a_line_is_not_one_21146() -> None:
    line = "import os; script = 'import sys; import pkg.planted'\n"
    assert "pkg.planted" not in modules.import_refs("autobot-backend/x.py", line)


_DEAD_LEAF = "autobot-backend/services/dead_leaf.py"
_DEAD_MID = "autobot-backend/services/dead_mid.py"
_PACKAGE_INIT = "autobot-backend/services/__init__.py"


def _chain(package_init: str) -> list[str]:
    files = {
        _DEAD_LEAF: "VALUE = 1\n",
        _DEAD_MID: "from services import dead_leaf\n",
        _PACKAGE_INIT: package_init,
    }
    return modules.unconnected(Tree.of_files(files))


def test_a_module_imported_only_by_an_unconnected_module_is_unconnected_23090() -> None:
    """leaf <- mid <- nobody: mid is the old one-hop leaf, and leaf (imported only by mid) is now reported too."""
    assert _chain("") == [_DEAD_LEAF, _DEAD_MID]


def test_a_module_imported_by_a_connected_module_stays_connected_23090() -> None:
    """The contrast: a package ``__init__`` is a live root, so what it imports is connected, and so is mid's import."""
    assert _chain("from services import dead_mid\n") == []
