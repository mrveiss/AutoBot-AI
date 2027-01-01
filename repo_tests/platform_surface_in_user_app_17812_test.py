# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The main app gets no new admin-only surface (#17812, and the fifth guard of #19843).

The detector and its three rules are in ``_admin_only_surfaces``; the list of what exists today is in
``_admin_only_baseline`` and only shrinks. The planted trees below carry the proof that the detector sees what it
should and leaves the rest alone, so the proof does not weaken as the real list empties.
"""

from __future__ import annotations

import functools
import re
from pathlib import Path

import pytest
from repo_tests._admin_gates import ADMIN_GATES, GENERATED_TYPES, INDIRECT_GATES, AdminGates
from repo_tests._admin_only_baseline import FREEZE_ONCE, RECORDED, UNKNOWN_ROUTES
from repo_tests._admin_only_surfaces import PREFERENCES_ROUTE, VIEWS, AdminOnlySurfaces
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import keys_added_over_base
from repo_tests._reach import declare
from repo_tests._unconnected_common import Tree
from repo_tests._unconnected_routes import Audit

_SETTINGS = "views/SettingsView.vue"
#: The tabs of the preferences screen as #17811 sorts them, by the value ``activeTab`` has in the template.
_PER_USER_TABS = ("appearance", "language", "notifications", "privacy", "devices", "presets")
_PLATFORM_TABS = ("apikeys", "connection", "featureflags")
_TAB = re.compile(r"<section v-if=\"activeTab === '(\w+)'[^>]*>(.*?)</section>", re.DOTALL)
_BASELINE = "repo_tests/_admin_only_baseline.py"


def _view_files(root: Path) -> list[str]:
    return Tree.of_repo(root).select(".vue", under=(VIEWS,))


REACH = declare(
    "admin-only-surfaces-17812",
    discover=_view_files,
    what="main-app view components",
    roots=("autobot-frontend/src/views",),
    growth=20,
    floor=80,  # mid-window: population 90, window [70, 90]; pinned until it lands (#19676)
)


@functools.cache
def _live() -> AdminOnlySurfaces:
    return AdminOnlySurfaces(Tree.of_repo(repo_root()))


def _panels_of(tab: str) -> set[str]:
    """The components one tab of the live preferences screen renders, with everything below them."""
    surfaces = _live()
    screen = f"autobot-frontend/src/{_SETTINGS}"
    template = dict(_TAB.findall(surfaces.graph.text(screen))).get(tab, "")
    shown = {file for file, names in surfaces.graph.imports(screen) if any(f"<{name}" in template for name in names)}
    return {part for top in shown for part in surfaces.graph.rendered_by(top)}


def _flagged(parts: set[str]) -> set[str]:
    return {part for part in parts if f"{_SETTINGS}#{part.removeprefix('autobot-frontend/src/')}" in _live().found}


# --- the live tree -----------------------------------------------------------------------------------------------


def test_the_main_app_has_no_new_admin_only_surface():
    examined = set(REACH.examined(repo_root()))
    surfaces = _live()
    assert examined <= set(surfaces.screens())
    new = {surface: rule for surface, rule in surfaces.found.items() if surface not in RECORDED}
    unread = {surface: surfaces.unread([f"autobot-frontend/src/{surface.rpartition('#')[2]}"]) for surface in new}
    assert not new, (
        f"only an administrator can use these: {new}. Settings of the whole installation belong in the SLM, and the "
        "main app is for what each user does (docs/developer/SLM_MAIN_APP_BOUNDARY.md). Calls that match no known "
        f"backend route: {unread}"
    )


def test_every_route_record_is_read_and_there_is_something_to_read():
    """Empty or unreadable input must not pass as a clean main app."""
    surfaces = _live()
    assert surfaces.records
    assert surfaces.panels()
    assert not surfaces.unread_records, f"write these records so that they can be read: {surfaces.unread_records}"


def test_no_recorded_surface_is_already_gone():
    stale = sorted(set(RECORDED) - set(_live().found))
    assert not stale, f"no longer admin-only, so take them off the list in _admin_only_baseline.py: {stale}"


def test_no_screen_is_offered_to_everybody_and_refused_to_them():
    """#24383: a screen whose every call needs an administrator says so in its route record."""
    offered = sorted(surface for surface, rule in _live().found.items() if rule == "backend")
    assert not offered, f"give these routes meta.admin, or an answer for ordinary users: {offered}"


def _unexplained(added: list[str], frozen: dict[str, str]) -> list[str]:
    """The added keys that no ``FREEZE_ONCE`` line with an issue number explains."""
    return [key for key in added if not re.search(r"#\d+", frozen.get(key, ""))]


@pytest.mark.parametrize(("name", "table"), [("RECORDED", RECORDED), ("UNKNOWN_ROUTES", UNKNOWN_ROUTES)])
def test_the_tables_only_shrink(name, table):
    added = keys_added_over_base(repo_root(), _BASELINE, name, table)
    new = _unexplained(added, FREEZE_ONCE)
    assert not new, (
        f"put the surface in the SLM, or the route in a form that can be read, instead of on {name}: {new}. "
        f"A rename, a split, a screen the server now refuses to others or a wider detector takes a FREEZE_ONCE line."
    )


def test_a_freeze_line_belongs_to_a_listed_key():
    assert not sorted(set(FREEZE_ONCE) - set(RECORDED) - set(UNKNOWN_ROUTES)), "remove the FREEZE_ONCE line too"


@pytest.mark.parametrize(
    ("frozen", "left"),
    [({}, ["views/New.vue"]), ({"views/New.vue": "renamed"}, ["views/New.vue"]), ({"views/New.vue": "#1: moved"}, [])],
)
def test_an_added_key_needs_a_freeze_line_that_names_an_issue(frozen, left):
    assert _unexplained(["views/New.vue"], frozen) == left


@pytest.mark.parametrize("tab", _PER_USER_TABS)
def test_a_per_user_section_of_the_preferences_is_left_alone(tab):
    parts = _panels_of(tab)
    assert parts, f"the preferences screen has no {tab} tab any more; this check must name the tabs it has"
    assert not _flagged(parts)


@pytest.mark.parametrize("tab", _PLATFORM_TABS)
def test_a_platform_section_of_the_preferences_is_flagged_while_it_is_there(tab):
    parts = _panels_of(tab)
    assert not parts or _flagged(parts)  # no parts: the section has moved to the SLM


def test_the_gates_are_still_the_backends():
    """Every listed gate guards a route, and every ``/api/admin`` route is read as gated: a renamed gate shows here."""
    gates = _live().gates
    assert gates.names_in_use == ADMIN_GATES - INDIRECT_GATES
    assert not gates.unlisted, f"say in _admin_gates.py whether these refuse a non-administrator: {gates.unlisted}"
    admin_paths = {route: gated for route, gated in gates.verdicts.items() if route[1].startswith("/api/admin/")}
    assert admin_paths
    assert not [route for route, gated in admin_paths.items() if not gated]


def test_the_routes_without_an_answer_are_exactly_the_listed_ones():
    """Exact both ways: a route nobody can answer for fails here, and so does a listed one that is read again."""
    tree = Tree.of_repo(repo_root())
    assert tree.text(GENERATED_TYPES)
    assert _live().gates.unknown_routes(tree) == set(UNKNOWN_ROUTES)


def test_the_mounts_are_the_shared_resolvers():
    """Every place the canonical prefix resolver serves a file's router, the detector serves it too."""
    mounts = _live().gates.routes.mounts
    shared = Audit(repo_root()).registry_prefixes("autobot-backend")
    assert shared
    missing = {
        (rel, prefix)
        for rel, prefixes in shared.items()
        for prefix in prefixes
        if f"/api{prefix}" not in mounts.get((rel, "router"), set())
    }
    assert not missing


# --- planted trees -----------------------------------------------------------------------------------------------

_BACKEND = """
_ADMIN = [Depends(check_admin_permission)]
router = APIRouter()
locked = APIRouter(dependencies=[Depends(check_admin_permission)])

@router.get("/themes")
async def themes(): ...

@router.post("/flags", dependencies=_ADMIN)
async def set_flags(): ...

@locked.get("/prices/{name}")
async def price(name: str): ...

@router.get("/mine")
async def mine(admin: bool = Depends(provider_caller_is_admin)): ...
"""
_REGISTRY = "autobot-backend/initialization/router_registry/core_routers.py"
_ENTRIES = 'ENTRIES = [\n    ("api.sample", "", ["sample"], "sample"),\n]\n'
_OPEN = "ApiClient.get('/api/themes')"
_SET_FLAGS = "ApiClient.post('/api/flags', body)"
_PRICE = "ApiClient.get(`/api/prices/${name}`)"


def _component(script: str = "", template: str = "") -> str:
    return f'<template>{template}</template>\n<script setup lang="ts">\n{script}\n</script>\n'


def _record(component: str, meta: str = "", name: str = "thing") -> str:
    return (
        f"{{ path: '/{name}', name: '{name}', component: () => import('@/{component}'), "
        f"meta: {{ requiresAuth: true {meta} }} }}"
    )


def _found(routes: str = "", **files: str) -> dict[str, str]:
    """What the detector finds in a small main app; *files* by path under ``src``, ``__`` for a slash."""
    tree = {
        _REGISTRY: _ENTRIES,
        "autobot-backend/api/sample.py": _BACKEND,
        "autobot-frontend/src/router/index.ts": f"export const routes = [\n{routes}\n]\n",
    }
    for name, text in files.items():
        suffix = ".ts" if name.startswith(("composables", "router", "utils")) else ".vue"
        tree[f"autobot-frontend/src/{name.replace('__', '/')}{suffix}"] = text
    return AdminOnlySurfaces(Tree.of_files(tree)).found


def test_an_admin_route_is_flagged_whatever_the_file_is_called():
    record = _record("views/Prices.vue", ", admin: true")
    assert _found(record, views__Prices=_component()) == {"views/Prices.vue": "route"}


def test_an_admin_file_name_alone_is_not_flagged():
    assert _found(_record("views/AdminThemes.vue"), views__AdminThemes=_component(_OPEN)) == {}


def test_a_view_the_router_opens_to_all_is_flagged_by_what_the_backend_refuses():
    flags = {"views__Flags": _component(f"{_SET_FLAGS}\n{_PRICE}")}
    assert _found(_record("views/Flags.vue"), **flags) == {"views/Flags.vue": "backend"}
    assert _found("", **flags) == {"views/Flags.vue": "backend"}, "a view no route shows yet"


@pytest.mark.parametrize("own", [f"{_OPEN}\n{_PRICE}", "ApiClient.get('/api/mine')", "const size = 3", "// " + _PRICE])
def test_a_view_with_something_for_everybody_is_left_alone(own):
    """Reading one platform value beside an open call, a gate that only asks, no calls at all, a call in a comment."""
    assert _found(_record("views/Mine.vue"), views__Mine=_component(own)) == {}


def test_a_call_to_an_unknown_route_does_not_clear_a_view():
    script = f"{_SET_FLAGS}\nApiClient.get('/api/nowhere')"
    assert _found(_record("views/Flags.vue"), views__Flags=_component(script)) == {"views/Flags.vue": "backend"}


def test_a_frame_is_judged_with_the_screens_shown_inside_it():
    frame = "{{ path: '/f', component: () => import('@/views/Frame.vue'), children: [{}] }}"
    files = {"views__Frame": _component(_SET_FLAGS), "views__Inner": _component(_OPEN)}
    assert _found(frame.format(_record("views/Inner.vue")), **files) == {}
    assert _found(frame.format(""), **files) == {"views/Frame.vue": "backend"}


def test_a_child_of_an_admin_section_is_flagged_through_a_named_list():
    index = "{ path: '/admin', component: Layout, meta: { admin: true }, children: sectionChildren }"
    section = f"export const sectionChildren = [\n{_record('views/Inner.vue')}\n]\n"
    found = _found(index, router__section=section, views__Inner=_component(_OPEN))
    assert found == {"views/Inner.vue": "route"}


def test_a_helper_that_builds_admin_meta_is_followed():
    section = (
        "const adminMeta = (title: string) => ({\n  title,\n  admin: true,\n})\n"
        "const openMeta = (title: string) => ({\n  title,\n})\n"
        "export const section = [\n"
        "  { path: 'a', component: () => import('@/views/A.vue'), meta: adminMeta('a') },\n"
        "  { path: 'b', component: () => import('@/views/B.vue'), meta: openMeta('b') },\n]\n"
    )
    found = _found("", router__section=section, views__A=_component(), views__B=_component())
    assert found == {"views/A.vue": "route"}


def _preferences(**panels: str) -> dict[str, str]:
    imports = "\n".join(f"import {name} from '@/components/{name}.vue'" for name in panels)
    screen = _component(imports, "".join(f"<{name} />" for name in panels))
    files = {f"components__{name}": _component(script) for name, script in panels.items()}
    return _found(_record(_SETTINGS, name=PREFERENCES_ROUTE), views__SettingsView=screen, **files)


def test_the_contrast_pair_inside_one_preferences_screen():
    """The per-user and platform halves of the same screen, told apart by who the backend answers."""
    found = _preferences(ThemePicker=_OPEN, LanguagePanel="", FeatureFlags=_SET_FLAGS, MixedPanel=f"{_OPEN}\n{_PRICE}")
    assert found == {f"{_SETTINGS}#components/FeatureFlags.vue": "panel"}


_COMPOSABLE = f"""
export function useBoth() {{
  async function save(): Promise<{{ ok: boolean }}> {{
    await {_SET_FLAGS}
  }}
  const load = async (): Promise<void> => {{
    await {_OPEN}
  }}
  START
  return {{ save, reload: load }}
}}
"""


@pytest.mark.parametrize(
    ("used", "start", "flagged"),
    [("save", "", True), ("save, reload", "", False), ("reload", "", False), ("save", "onMounted(load)", False)],
)
def test_a_component_answers_for_the_functions_it_uses_and_no_others(used, start, flagged):
    """What a composable offers is not a call; what the component names is, and so is what the composable starts."""
    script = f"import {{ useBoth }} from '@/composables/useBoth'\nconst {{ {used} }} = useBoth()"
    found = _found(
        _record("views/Panel.vue"),
        views__Panel=_component(script),
        composables__useBoth=_COMPOSABLE.replace("START", start),
    )
    assert found == ({"views/Panel.vue": "backend"} if flagged else {})


def test_a_path_handed_to_a_helper_still_counts():
    script = f"{_SET_FLAGS}\nApiClient.get(withSource('/api/themes'))"
    assert _found(_record("views/Flags.vue"), views__Flags=_component(script)) == {}


# --- the routes: whole paths, and no answer is never "open" -------------------------------------------------------

_ADMIN_STATUS = """
router = APIRouter(dependencies=[Depends(check_admin_permission)])

@router.get("/status")
async def get_status(): ...
"""
_OPEN_STATUS = _ADMIN_STATUS.replace("(dependencies=[Depends(check_admin_permission)])", "()")


def _gates_of(entries: dict[str, str], **modules: str) -> AdminGates:
    listed = "".join(f'    ("api.{name}", "{prefix}", [], "{name}"),\n' for name, prefix in entries.items())
    files = {f"autobot-backend/api/{name}.py": source for name, source in modules.items()}
    return AdminGates(Tree.of_files({_REGISTRY: f"ENTRIES = [\n{listed}]\n", **files}))


def test_two_handlers_with_one_name_and_suffix_are_told_apart_by_their_mounts():
    """A name and a path suffix match both; only the mount says which of them serves a path."""
    gates = _gates_of({"locked": "/precommit", "free": "/persona"}, locked=_ADMIN_STATUS, free=_OPEN_STATUS)
    assert gates.requires_admin("GET", "/api/precommit/status") is True
    assert gates.requires_admin("GET", "/api/persona/status") is False


def test_handlers_that_disagree_on_one_path_give_no_answer():
    gates = _gates_of({"locked": "/x", "free": "/x"}, locked=_ADMIN_STATUS, free=_OPEN_STATUS)
    assert gates.requires_admin("GET", "/api/x/status") is None
    assert "GET /api/x/status" in gates.unknown_routes(Tree.of_files({}))


def test_a_call_that_fits_an_admin_and_an_open_route_gives_no_answer():
    gates = _gates_of({"locked": "/a", "free": "/b"}, locked=_ADMIN_STATUS, free=_OPEN_STATUS)
    assert gates.requires_admin("GET", "/api/${kind}/status") is None


def test_a_module_router_takes_the_prefixes_and_gates_of_the_routers_around_it():
    outer = (
        "from api import inner\n"
        'router = APIRouter(prefix="/outer", dependencies=[Depends(check_admin_permission)])\n'
        'router.include_router(inner.router, prefix="/in")\n'
    )
    gates = _gates_of({"outer": "/a"}, outer=outer, inner=_OPEN_STATUS)
    assert gates.requires_admin("GET", "/api/a/outer/in/status") is True
    assert gates.requires_admin("GET", "/api/a/status") is None


def test_a_router_of_another_name_is_followed_from_registry_and_include():
    source = _OPEN_STATUS.replace("router", "side_router")
    registry = 'from api.sample import side_router\nENTRIES = [(side_router, "/side", [], "side")]\n'
    files = {_REGISTRY: registry, "autobot-backend/api/sample.py": source}
    assert AdminGates(Tree.of_files(files)).requires_admin("GET", "/api/side/status") is False


def test_a_call_that_fits_an_admin_route_and_a_disputed_one_gives_no_answer():
    entries = {"locked": "/a", "one": "/b", "two": "/b"}
    gates = _gates_of(entries, locked=_ADMIN_STATUS, one=_ADMIN_STATUS, two=_OPEN_STATUS)
    assert gates.requires_admin("GET", "/api/${kind}/status") is None
    assert gates.requires_admin("*", "/api/${kind}/status") is None


_ONE_ROUTE = 'router = APIRouter()\n\n@router.get("/x")\nasync def x(a=Depends(GATE)): ...\n'
#: A route behind a module-level list of gates: the list's name says "admin" and is not itself a gate.
_LISTED_ADMINS = "_ADMIN = [Depends(check_admin_permission)]\n" + _ONE_ROUTE.replace(
    "APIRouter()", "APIRouter(dependencies=_ADMIN)"
).replace("GATE", "get_current_user")


@pytest.mark.parametrize(
    ("source", "reported"),
    [
        (_ONE_ROUTE.replace("GATE", "require_role('admin')"), {"require_role('admin')"}),
        ('require_tenant_admin = require_role("admin")\n' + _ONE_ROUTE.replace("GATE", "require_tenant_admin"), None),
        (_ONE_ROUTE.replace("GATE", "require_permission(Permission.ADMIN_USERS)"), None),
        (_LISTED_ADMINS, set()),
        (_ONE_ROUTE.replace("GATE", "require_role('analyst')"), set()),
    ],
)
def test_a_gate_built_for_administrators_is_never_silently_open(source, reported):
    """``None``: reported under some name; a list of gates that was followed is not a gate of its own."""
    unlisted = _gates_of({"s": ""}, s=source).unlisted
    assert unlisted if reported is None else unlisted == reported


def test_an_unlisted_admin_dependency_is_reported_and_a_listed_open_one_is_not():
    route = 'router = APIRouter()\n\n@router.get("/x")\nasync def x(a=Depends(NAME)): ...\n'
    assert _gates_of({"s": ""}, s=route.replace("NAME", "require_owner_admin")).unlisted == {"require_owner_admin"}
    assert _gates_of({"s": ""}, s=route.replace("NAME", "require_self_or_admin")).unlisted == set()


# --- the screens: what can be read, and what cannot ---------------------------------------------------------------


@pytest.mark.parametrize(
    "barrel",
    ["export { flags } from './flags'", "export * from './flags'", "export { flags as flags } from './flags'"],
)
def test_a_call_behind_a_barrel_is_seen(barrel):
    files = {
        "composables__index": barrel,
        "composables__flags": f"export const flags = {{ save: async () => {_SET_FLAGS} }}",
        "views__Flags": _component("import { flags } from '@/composables'\nflags.save()"),
    }
    assert _found(_record("views/Flags.vue"), **files) == {"views/Flags.vue": "backend"}


def test_a_named_method_of_the_client_is_a_call():
    client = "export class ApiClient {\n  async saveFlags(body) {\n    return this.post('/api/flags', body)\n  }\n}"
    use = "import apiClient from '@/utils/ApiClient'\napiClient.saveFlags({})"
    screen = {"views__Flags": _component(use)}
    assert _found(_record("views/Flags.vue"), **screen, utils__ApiClient=client) == {"views/Flags.vue": "backend"}
    assert _found(_record("views/Flags.vue"), **screen, utils__ApiClient="") == {}


@pytest.mark.parametrize(
    "component",
    [
        "async () => await import('@/views/Inner.vue')",
        "defineAsyncComponent(() => import('@/views/Inner.vue'))",
    ],
)
def test_the_forms_of_a_lazy_component_are_read(component):
    route = f"{{ path: '/x', component: {component}, meta: {{ admin: true }} }}"
    assert _found(route, views__Inner=_component(_OPEN)) == {"views/Inner.vue": "route"}


def _unread(routes: str, **files: str) -> set[str]:
    tree = {"autobot-frontend/src/router/index.ts": f"export const routes = [\n{routes}\n]\n"}
    tree |= {f"autobot-frontend/src/{name.replace('__', '/')}.ts": text for name, text in files.items()}
    return AdminOnlySurfaces(Tree.of_files(tree)).unread_records


@pytest.mark.parametrize(
    "route",
    [
        "{ path: '/x', component: Unknown }",
        "{ path: '/x', components: { default: Unknown } }",
        "{ path: '/x', component }",
        "{ path: '/x', children: buildChildren() }",
        "{ path: '/x', children: [...missing] }",
        "{ path: '/x', meta: sharedMeta }",
        "...makeRoutes('x')",
    ],
)
def test_a_record_that_cannot_be_read_is_reported(route):
    assert _unread(route)


def test_a_record_that_can_be_read_is_not_reported():
    inline = "{ path: '/x', component: { render: () => null }, meta: { admin: true } }"
    assert _unread(inline) == set()


def test_an_admin_helper_from_another_file_is_followed():
    helper = "export const adminMeta = (title: string) => ({\n  title,\n  admin: true,\n})\n"
    section = (
        "import { adminMeta } from './meta'\nexport const section = [\n"
        "  { path: 'a', component: () => import('@/views/A.vue'), meta: adminMeta('a') },\n]\n"
    )
    found = _found("", router__meta=helper, router__section=section, views__A=_component())
    assert found == {"views/A.vue": "route"}


def test_an_empty_tree_has_no_surface_and_no_view():
    assert AdminOnlySurfaces(Tree.of_files({})).found == {}
    assert Tree.of_files({}).select(".vue", under=(VIEWS,)) == []
