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
from repo_tests._admin_gates import ADMIN_GATES, GENERATED_TYPES, _operations
from repo_tests._admin_only_baseline import RECORDED
from repo_tests._admin_only_surfaces import PREFERENCES_ROUTE, VIEWS, AdminOnlySurfaces
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import keys_added_over_base
from repo_tests._reach import declare
from repo_tests._unconnected_common import Tree

_SETTINGS = "views/SettingsView.vue"
#: The tabs of the preferences screen as #17811 sorts them, by the value ``activeTab`` has in the template.
_PER_USER_TABS = ("appearance", "language", "notifications", "privacy", "devices", "presets")
_PLATFORM_TABS = ("apikeys", "connection", "featureflags")
_TAB = re.compile(r"<section v-if=\"activeTab === '(\w+)'[^>]*>(.*?)</section>", re.DOTALL)
#: Operations whose handler the detector may fail to find before its answers stop meaning anything.
_MAX_UNREAD_SHARE = 0.02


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


def test_no_recorded_surface_is_already_gone():
    stale = sorted(set(RECORDED) - set(_live().found))
    assert not stale, f"no longer admin-only, so take them off the list in _admin_only_baseline.py: {stale}"


def test_the_list_of_recorded_surfaces_only_shrinks():
    added = keys_added_over_base(repo_root(), "repo_tests/_admin_only_baseline.py", "RECORDED", RECORDED)
    assert not added, f"put the surface in the SLM instead of on the list: {added}"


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
    assert gates.names_in_use == ADMIN_GATES
    admin_paths = {route: gated for route, gated in gates.verdicts.items() if route[1].startswith("/api/admin/")}
    assert admin_paths
    assert not [route for route, gated in admin_paths.items() if not gated]


def test_nearly_every_backend_route_is_read():
    operations = _operations(Tree.of_repo(repo_root()))
    gates = _live().gates
    unread = [route for route in operations if gates.requires_admin(*route) is None]
    assert operations
    assert len(unread) <= len(operations) * _MAX_UNREAD_SHARE, unread[:20]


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
_ROUTES = {
    "/api/themes": ("get", "themes"),
    "/api/flags": ("post", "set_flags"),
    "/api/prices/{name}": ("get", "price"),
    "/api/mine": ("get", "mine"),
}
_OPEN = "ApiClient.get('/api/themes')"
_SET_FLAGS = "ApiClient.post('/api/flags', body)"
_PRICE = "ApiClient.get(`/api/prices/${name}`)"


def _types() -> str:
    blocks = []
    for path, (verb, function) in _ROUTES.items():
        operation = f"{function}{re.sub(r'[^A-Za-z0-9_]', '_', path)}_{verb}"
        blocks.append(f'    "{path}": {{\n        {verb}: operations["{operation}"];\n    }};\n')
    return "export interface paths {\n" + "".join(blocks) + "}\nexport interface operations {\n}\n"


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
        GENERATED_TYPES: _types(),
        "autobot-backend/api/sample.py": _BACKEND,
        "autobot-frontend/src/router/index.ts": f"export const routes = [\n{routes}\n]\n",
    }
    for name, text in files.items():
        suffix = ".ts" if name.startswith(("composables", "router")) else ".vue"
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


def test_an_empty_tree_has_no_surface_and_no_view():
    assert AdminOnlySurfaces(Tree.of_files({})).found == {}
    assert Tree.of_files({}).select(".vue", under=(VIEWS,)) == []
