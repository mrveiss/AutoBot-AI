# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The prometheus scrape route must not require authentication (#14339).

Prometheus reported the `slm` job `down` with `server returned HTTP status 401
Unauthorized`. The route sat on the performance router, which `main.py` mounts
with `dependencies=_SM`, and a scraper cannot authenticate — so the job had
never yielded a single sample and anything built on SLM performance metrics had
never had data to show. The only visible symptom was an empty panel, which looks
exactly like a quiet system.

The fix puts the scrape route on its own router mounted without that dependency,
matching what the backend already does for the same reason (#1288). The path is
unchanged, so a deployed scrape config needs no rewrite.

Both directions are asserted. Checking only that the metrics route is reachable
would stay green if someone dropped the dependency from the whole performance
router, which would expose every service-management endpoint on this service.

Two further bypasses of the registry this file enforces were found after the
above shipped, and are closed here rather than in a second, parallel check:

* A route added with `@app.get(...)`, `@app.post(...)`, or
  `app.add_api_route(...)` never passed through the `include_router` matcher,
  so it was neither gated nor declared — reachable and invisible at once
  (#14363). `_decorator_calls` and `_add_api_route_calls` extend the same
  matcher to these idioms.
* Binding another name to the app object before mounting through it —
  `application = app; application.include_router(...)` — read as a receiver
  that is not literally named `app` and was skipped as if it were an
  unrelated object (#14366). `_app_aliases` resolves simple, module-level
  aliases before any receiver is classified, for all three idioms.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from api import performance  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _main_route_surface import (  # noqa: E402
    _add_api_route_calls,
    _all_bypass_calls,
    _app_aliases,
    _app_mounts,
    _bypass_calls,
    _decorator_calls,
    _is_declared,
    _is_gated,
    _is_plain_name_arg,
    _main_source,
    _main_tree,
    _mount_calls,
    _receiver_kind,
)

_SCRAPE_PATH = "/performance/metrics/prometheus"
_MOUNTED_AT = "/api/performance/metrics/prometheus"


def _paths(router) -> set[str]:
    return {route.path for route in router.routes}


def test_the_scrape_route_lives_on_the_unauthenticated_router():
    assert _SCRAPE_PATH in _paths(performance.metrics_router)


def test_the_scrape_route_is_not_also_on_the_authenticated_router():
    """Registered twice, the authenticated copy could win and restore the 401."""
    assert _SCRAPE_PATH not in _paths(performance.router)


def test_the_authenticated_router_still_serves_everything_else():
    """The split must move one route, not empty the router.

    If the fix had moved more than the scrape surface, those endpoints would
    silently lose their auth — a far worse outcome than the bug being fixed.
    """
    remaining = _paths(performance.router)
    assert len(remaining) > 5, f"the authenticated performance router has only {remaining}"


def test_the_two_routers_share_a_prefix_so_the_path_is_unchanged():
    """The deployed scrape config points at the existing path.

    Changing it would mean the fix only takes effect after the monitoring role
    is also redeployed — two coupled deployments instead of one.
    """
    assert performance.metrics_router.prefix == performance.router.prefix


_REGISTRY_OPENS = "# Routers intentionally left open"
_REGISTRY_CLOSES = "# Service-management gate"


def _registry_block() -> str:
    """The text between the registry's two markers.

    Both markers are required. Review found the first version took
    ``split(closing, 1)[0]``, and ``str.split`` on a separator it cannot find
    returns a single element — so a reworded closing comment silently made the
    block *the rest of the file*, which contains every router's own name in its
    own mount call. Every router then read as declared and the check passed over
    all of them.

    That is the same shape as the bug being guarded: something stops matching,
    and the result is indistinguishable from having nothing to report. So a
    missing marker is an error here, never an empty block.
    """
    source = _main_source()
    assert source.count(_REGISTRY_OPENS) == 1, f"expected exactly one {_REGISTRY_OPENS!r} marker in main.py"
    assert source.count(_REGISTRY_CLOSES) == 1, (
        f"the registry's closing marker {_REGISTRY_CLOSES!r} is missing from main.py. "
        "Without it this check cannot tell where the declarations end, and would "
        "treat the rest of the file as declarations (#14339)."
    )
    return source.split(_REGISTRY_OPENS, 1)[1].split(_REGISTRY_CLOSES, 1)[0]


def test_the_app_mounts_the_scrape_router_without_auth_and_the_rest_with_it():
    """The mount is where the defect lived — the route was always fine, the
    router-level dependency it inherited was not."""
    calls = _mount_calls()
    assert "performance_metrics_router" in calls, "the scrape router is never mounted on the app"
    assert "performance_router" in calls, "the authenticated performance router is not mounted"

    assert not _is_gated(calls["performance_metrics_router"]), (
        "the scrape router is mounted with a router-level dependency; prometheus "
        "cannot authenticate and every scrape will 401 again (#14339)"
    )
    assert _is_gated(
        calls["performance_router"]
    ), "the authenticated performance router lost its service-management dependency"


def test_the_scrape_router_is_mounted_under_the_same_prefix(tmp_path):
    """A different mount prefix moves the endpoint out from under the deployed
    scrape config, and every other assertion here would still pass."""
    calls = _mount_calls()

    def prefix_of(name: str) -> str | None:
        for kw in calls[name].keywords:
            if kw.arg == "prefix" and isinstance(kw.value, ast.Constant):
                return kw.value.value
        return None

    assert prefix_of("performance_metrics_router") == prefix_of("performance_router") == "/api"


def test_the_mounted_path_is_the_one_prometheus_scrapes():
    """Guard the guard: the route path already carries the router's own prefix,
    so only the app-level mount prefix is added to reach the scraped URL."""
    assert f"/api{_SCRAPE_PATH}" == _MOUNTED_AT


def test_every_ungated_router_is_named_in_the_registry():
    """`main.py` keeps a list of surfaces deliberately mounted without the gate.

    Nothing enforced it, and it had already gone stale before this change — a
    public surface that is not in the one inventory the file maintains is a
    public surface nobody reviewing auth will see. So the list is checked here
    rather than trusted: mount a router without `dependencies`, or add a route
    with `@app.get(...)`/`app.add_api_route(...)` (directly or through an
    alias of `app`) without `dependencies`, and this fails until it is
    declared, which makes adding public surface a visible act regardless of
    which of the three idioms did it (#14363, #14366).

    Deliberately keyed on the mount/route, not on the comment. A name can be
    removed from the list and the test still fails, because the call is what
    decides who can reach the route.
    """
    declared = _registry_block()

    ungated = {name for name, call in _bypass_calls().items() if not _is_gated(call)}
    undeclared = sorted(name for name in ungated if not _is_declared(name, declared))
    assert not undeclared, (
        f"reachable without the service-management gate but not declared in the registry: "
        f"{undeclared}. Add each with the reason it must be reachable unauthenticated, "
        f"or mount/decorate it with `dependencies=_SM` (#14339, #14363, #14366)."
    )


def _code_lines(block: str) -> str:
    """*block* with comment-only lines removed, leaving only executable code.

    A comment line is allowed to *name* `include_router` in prose — the
    explanatory text in this very block does exactly that, describing what
    the check used to miss — without tripping the "has this block swallowed
    real code" guard below. Only a line that is not a comment can contain an
    actual mount call, so stripping comments first measures code, not prose.
    The registry block is legitimately all comments, so on the real file this
    reduces to the empty string; an over-run block would still carry real
    `app.include_router(...)` statements, which are not comment lines and
    survive the strip.
    """
    return "\n".join(line for line in block.splitlines() if not line.strip().startswith("#"))


def test_the_registry_block_is_bounded_at_both_ends():
    """The block must not run past its closing marker.

    Review demonstrated the fail-open: with the closing marker reworded, the
    block became the rest of the file, every router matched its own mount line,
    and an undeclared ungated router passed unnoticed. Sized rather than merely
    non-empty, because "the rest of the file" is also non-empty.

    The substring check below is deliberately run against comment-stripped
    text, not the raw block. A prior version matched the raw block, which
    means an explanatory comment that *names* `include_router` while
    describing what it guards against would trip the guard it is standing
    next to — reworded here after review demonstrated exactly that (#14363).
    """
    block = _registry_block()
    source = _main_source()
    assert block.strip(), "the registry block is empty"
    assert len(block) < len(source) / 4, (
        f"the registry block is {len(block)} chars of a {len(source)}-char file — "
        "it has run past its closing marker and would declare everything (#14339)"
    )
    assert "include_router" not in _code_lines(block), (
        "the registry block contains mount calls, so it has swallowed code rather "
        "than stopping at the comment that ends it"
    )


def test_a_name_is_declared_only_as_a_whole_word():
    """A router must not be declared by a longer neighbour containing its name.

    Asserted against synthetic text, not the live registry. An earlier version
    used the real block and was decorative: `auth_router` is declared there on
    its own line *as well as* being a substring of `sso_auth_router`, so it
    matched under both the buggy and the fixed logic. Review proved it by
    reinstating the substring bug and watching this test stay green.

    So the input here contains the name ONLY as a substring — the one condition
    under which the two behaviours differ. Seven such collisions exist among the
    real router names in this file (`services_router` inside
    `fleet_services_router`, `agents_router` inside `external_agents_router`,
    and five more), so it is the shape a future router would hit.
    """
    declared = "#   sso_auth_router - OAuth callback; must complete before a token exists"

    assert "auth_router" in declared, "the substring collision this guards against is real"
    assert not _is_declared(
        "auth_router", declared
    ), "a name present only inside a longer neighbour must not count as declared"
    assert _is_declared("sso_auth_router", declared), "the neighbour itself is still declared"


def test_an_unreadable_mount_is_a_failure_not_a_skip():
    """The parser must not treat "I cannot read this" as "there is nothing here".

    Review demonstrated two working exploits against the earlier version, both
    ordinary FastAPI idioms: `app.include_router(*routers)` and
    `app.include_router(module.router)`. Neither has a bare name as its first
    argument, so both were skipped in silence, leaving a genuinely ungated,
    undeclared router reachable with every test green.
    """
    calls, unparseable = _app_mounts()
    assert not unparseable, f"main.py has mounts this check cannot read: {unparseable}"
    assert calls, "no app-level mounts found at all - the matcher is broken"

    for source in ("app.include_router(*routers, prefix='/api')", "app.include_router(module.router, prefix='/x')"):
        node = ast.parse(source).body[0].value
        assert not _is_plain_name_arg(
            node
        ), f"{source!r} would be read as a plain named mount instead of flagged as unreadable"


def test_only_app_level_mounts_are_checked():
    """A router included on another router is a different question.

    The registry answers which surfaces are reachable from outside, and that is
    decided by the `app` mounts. Matching every receiver made an inner include
    look ungated even when the outer app mount gated it.
    """
    empty_aliases: frozenset[str] = frozenset()
    sub_router = ast.parse("sub_router.include_router(x)").body[0].value.func.value
    assert _receiver_kind(sub_router, empty_aliases, frozenset({"sub_router"})) == "skip"
    assert _receiver_kind(ast.parse("app.include_router(x)").body[0].value.func.value, empty_aliases) == "app"
    # `app.router.include_router(...)` reaches the app just as directly, and is
    # NOT a plain `app` receiver — so it must be reported, never skipped.
    assert (
        _receiver_kind(ast.parse("app.router.include_router(x)").body[0].value.func.value, empty_aliases)
        == "unparseable"
    )


def test_the_registry_check_actually_sees_the_ungated_mounts():
    """An empty `ungated` set would make the assertion above vacuous.

    If the mount matcher stopped matching — a rename, a different idiom — every
    router would look gated and the registry check would pass over all of them.
    """
    ungated = {name for name, call in _bypass_calls().items() if not _is_gated(call)}
    assert "performance_metrics_router" in ungated
    assert "root" in ungated, "the @app.get('/') banner route is not seen as an ungated bypass"
    assert "prometheus_registry_metrics" in ungated, "the @app.get('/metrics') route is not seen as an ungated bypass"
    assert len(ungated) >= 5, f"only {len(ungated)} ungated mounts found — the matcher is broken"


def test_a_bare_app_get_route_is_caught_as_an_ungated_bypass():
    """The concrete exploit demonstrated in #14363.

    Inserting this into `main.py` used to leave all 13 registry tests green
    while the route was reachable with no authentication::

        @app.get("/api/services/sneaky-list")
        async def sneaky_list():
            return {"leaked": "everything"}

    It must now be found by the same matcher an `include_router` mount goes
    through, and land in the ungated set because it carries no `dependencies`.
    """
    tree = ast.parse(
        "@app.get('/api/services/sneaky-list')\n" "async def sneaky_list():\n" "    return {'leaked': 'everything'}\n"
    )
    calls, unparseable = _decorator_calls(tree, frozenset())
    assert not unparseable
    assert "sneaky_list" in calls, "a bare @app.get(...) route was not caught by the decorator matcher"
    assert not _is_gated(calls["sneaky_list"])


def test_a_gated_app_get_route_is_still_found_but_not_flagged_ungated():
    """A route added this way with an explicit `dependencies=` is a legitimate
    use of the idiom and must not be forced into the registry text — only the
    ungated case should demand a declaration."""
    tree = ast.parse("@app.get('/api/services/reports', dependencies=_SM)\n" "async def reports():\n" "    return {}\n")
    calls, unparseable = _decorator_calls(tree, frozenset())
    assert not unparseable
    assert "reports" in calls
    assert _is_gated(calls["reports"])


def test_an_add_api_route_call_is_caught_as_an_ungated_bypass():
    """`app.add_api_route(...)` is the third idiom named in #14363 — a call
    rather than a decorator, but reaching the app exactly as directly."""
    tree = ast.parse("def sneaky():\n" "    return {}\n" "\n" "app.add_api_route('/api/services/sneaky2', sneaky)\n")
    calls, unparseable = _add_api_route_calls(tree, frozenset())
    assert not unparseable
    assert "sneaky" in calls, "app.add_api_route(...) was not caught"
    assert not _is_gated(calls["sneaky"])


def test_the_two_declared_app_get_routes_in_main_are_found_by_the_combined_matcher():
    """Guard the guard: `main.py` really does carry `root` and
    `prometheus_registry_metrics` as `@app.get(...)` routes, so the registry
    test above is exercising the real file, not a matcher that has stopped
    matching anything.
    """
    calls = _bypass_calls()
    assert "root" in calls
    assert "prometheus_registry_metrics" in calls


def test_the_registry_check_sees_the_root_and_metrics_routes_as_app_get_calls():
    """Pin the shape: both are decorator-based, not `add_api_route` or
    `include_router` — if the idiom in `main.py` ever changes, this documents
    what changed."""
    tree = _main_tree()
    aliases = _app_aliases(tree)
    decorator_calls, unparseable = _decorator_calls(tree, aliases)
    assert not unparseable
    assert "root" in decorator_calls
    assert "prometheus_registry_metrics" in decorator_calls


def test_a_repeat_registration_cannot_hide_an_ungated_one():
    """Two registrations of one name must fail, not collapse to the last.

    The collectors keyed by name and the merge did `dict.update`, so an ungated
    registration was masked whenever the same name was also registered with the
    gate elsewhere. FastAPI resolves first-match-wins, so the masked one is the
    registration that actually serves — the check reported clean about a route
    it was not looking at.

    Asserted against synthetic source: the real `main.py` registers no name
    twice, so a test built on it could only ever prove the happy path.
    """
    tree = ast.parse(
        "app = FastAPI()\n"
        'app.include_router(widgets_router, prefix="/evil")\n'
        'app.include_router(widgets_router, prefix="/api", dependencies=_SM)\n'
    )
    calls, unparseable = _all_bypass_calls(tree)
    assert unparseable, "a name registered twice was collapsed instead of reported"
    assert any("widgets_router" in item for item in unparseable)


def test_the_repeat_check_does_not_fire_on_distinct_names():
    """Guard the guard: if it flagged every registration, the suite would be
    red for the real file and the assertion above would prove nothing."""
    tree = ast.parse(
        "app = FastAPI()\n"
        'app.include_router(alpha_router, prefix="/a", dependencies=_SM)\n'
        'app.include_router(beta_router, prefix="/b", dependencies=_SM)\n'
    )
    calls, unparseable = _all_bypass_calls(tree)
    assert not unparseable, f"distinct names were reported as repeats: {unparseable}"
    assert set(calls) == {"alpha_router", "beta_router"}


def test_a_name_registered_by_two_idioms_is_reported():
    """An endpoint function named after a router borrows the router's entry.

    The registry declares names, and a name is not a unique identity for a
    route surface. `performance_metrics_router` is legitimately on the open
    list as a router; an `@app.get` endpoint function of the same name is a
    different surface that inherits the declaration.

    Both registrations here are ungated, so a rule comparing only gating lets
    this through — which is exactly how it survived the first fix.
    """
    tree = ast.parse(
        "app = FastAPI()\n"
        'app.include_router(performance_metrics_router, prefix="/api")\n'
        '@app.get("/api/services/admin-dump")\n'
        "async def performance_metrics_router():\n"
        "    return {}\n"
    )
    _, unparseable = _all_bypass_calls(tree)
    assert unparseable, "a name registered by two different idioms was collapsed"
    assert any("performance_metrics_router" in item for item in unparseable)


def test_one_router_under_two_prefixes_with_equal_gating_is_allowed():
    """A legitimate FastAPI pattern must not be forbidden to close the hole.

    An earlier revision failed on any repeat at all, which would have rejected
    this with no way to declare an exception. The registrations agree on both
    idiom and gating, so they are the same declaration seen twice.
    """
    tree = ast.parse(
        "app = FastAPI()\n"
        'app.include_router(widgets_router, prefix="/v1", dependencies=_SM)\n'
        'app.include_router(widgets_router, prefix="/v2", dependencies=_SM)\n'
    )
    calls, unparseable = _all_bypass_calls(tree)
    assert not unparseable, f"a legitimate two-prefix mount was reported: {unparseable}"
    assert "widgets_router" in calls


def test_an_empty_dependency_list_is_not_a_gate():
    """`dependencies=[]` is present and enforces nothing.

    Deciding by keyword presence read it as gated, so a route could be
    registered wide open while every check in this file called it protected.
    """
    gated = ast.parse("app.include_router(r, dependencies=_SM)").body[0].value
    empty = ast.parse("app.include_router(r, dependencies=[])").body[0].value
    bare = ast.parse('app.include_router(r, prefix="/x")').body[0].value
    assert _is_gated(gated)
    assert not _is_gated(empty), "an empty dependency list gates nothing"
    assert not _is_gated(bare)


def test_an_empty_dependency_list_cannot_hide_a_second_mount():
    """The interaction that made the latent gap dangerous.

    Comparing presence, this pair looked like one declaration seen twice, so
    the ungated `/v2` mount was dropped from the map rather than reported —
    it is a second, independent, live registration.
    """
    tree = ast.parse(
        "app = FastAPI()\n"
        'app.include_router(evil_router, prefix="/v1", dependencies=_SM)\n'
        'app.include_router(evil_router, prefix="/v2", dependencies=[])\n'
    )
    calls, unparseable = _all_bypass_calls(tree)
    assert unparseable, "an ungated repeat with dependencies=[] was swallowed"
    assert any("evil_router" in item for item in unparseable)


def test_no_constant_is_a_gate():
    """`dependencies=None` is FastAPI's default and gates nothing.

    Ruled by kind rather than by listing forms: no constant is a sequence of
    dependencies, so every one of these is ungated. Three rounds of this were
    patched a form at a time — `[]`, then `None` — each keeping a permissive
    catch-all that the next unlisted form fell through.
    """
    for literal in ("None", "False", "0", '""'):
        call = ast.parse(f"app.include_router(r, dependencies={literal})").body[0].value
        assert not _is_gated(call), f"dependencies={literal} was treated as a gate"


def test_every_empty_collection_literal_is_ungated():
    for literal in ("[]", "()", "set()"):
        call = ast.parse(f"app.include_router(r, dependencies={literal})").body[0].value
        assert not _is_gated(call), f"dependencies={literal} was treated as a gate"


def test_a_real_dependency_list_is_still_a_gate():
    """Guard the guard: if the rules above swallowed everything, the whole
    suite would report the real `main.py` as entirely ungated."""
    for expr in ("_SM", "[Depends(require_service_management)]", "get_deps()"):
        call = ast.parse(f"app.include_router(r, dependencies={expr})").body[0].value
        assert _is_gated(call), f"dependencies={expr} was not treated as a gate"


def test_a_none_dependency_cannot_hide_a_second_mount():
    """The masking case, through `None` rather than `[]`."""
    tree = ast.parse(
        "app = FastAPI()\n"
        'app.include_router(widgets_router, prefix="/v1", dependencies=_SM)\n'
        'app.include_router(widgets_router, prefix="/v2", dependencies=None)\n'
    )
    calls, unparseable = _all_bypass_calls(tree)
    assert unparseable, "an ungated repeat with dependencies=None was swallowed"
    assert any("widgets_router" in item for item in unparseable)


def test_an_empty_dict_is_not_a_gate():
    """`{}` and `dict()` are the dict spellings of the empty collection.

    FastAPI stores `list(dependencies or [])`, so an empty dict is falsy and
    enforces exactly nothing — the same runtime outcome as `[]`, `()`, `set()`
    and `None`, all of which were already handled. Reaching for "the empty
    version of a collection" and typing the dict spelling is an ordinary slip,
    which is why this belongs in the rule rather than in the residual.
    """
    for literal in ("{}", "dict()"):
        call = ast.parse(f"app.include_router(r, dependencies={literal})").body[0].value
        assert not _is_gated(call), f"dependencies={literal} was treated as a gate"


def test_an_empty_dict_cannot_hide_a_second_mount():
    """The masking case, through `{}`."""
    tree = ast.parse(
        "app = FastAPI()\n"
        'app.include_router(widgets_router, prefix="/v1", dependencies=_SM)\n'
        'app.include_router(widgets_router, prefix="/v2", dependencies={})\n'
    )
    _, unparseable = _all_bypass_calls(tree)
    assert unparseable, "an ungated repeat with dependencies={} was swallowed"
    assert any("widgets_router" in item for item in unparseable)
