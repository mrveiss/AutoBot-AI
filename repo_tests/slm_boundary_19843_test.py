# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Two web apps, and one way from the main app into the SLM (#19843).

The SLM is a separate server admin panel; ordinary users stay in the main app. Two of the guards that keep it so are
here: no third Vite app appears, and the main app links to the SLM only where it is meant to. The other guards of
#19843 live beside what they check; ``docs/developer/SLM_MAIN_APP_BOUNDARY.md`` lists them all.
"""

from __future__ import annotations

import functools
import json
import posixpath
import re

import pytest
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import base_table, keys_added_over_base
from repo_tests._unconnected_common import Tree
from repo_tests._vue_call_graph import SOURCE, bracket_pairs, without_strings

from tools.lint._comment_syntax import code_text, strip_html_comments

_APPS = ["autobot-frontend", "autobot-slm-frontend"]
_VITE_CONFIG = re.compile(r"(?:^|/)vite(?:\.[\w-]+)?\.config\.[mc]?[jt]s$")
_BUILD_OPTIONS = re.compile(r"\bbuild\s*:\s*(?=\{)")
_RUNS_VITE = re.compile(r"(?:^|[\s&;|])vite(?:\s|$)")

_CONFIG_MODULE = f"{SOURCE}/config/ssot-config.ts"
_GENERATED = f"{SOURCE}/types/generated"
#: A path into the SLM written out: in quotes, after a ``${...}`` or after a host.
_SLM_PATH = re.compile(r"(?:[\"'`}]|https?:/{2}[^/\s\"'`]+)(/slm(?:[/?#][^\s\"'`]*)?)(?=[\s\"'`])")
_SLM_API = re.compile(r"/slm/api(?:[/?#]|$)")
#: The SLM's address as the configuration module hands it out, and the client that is bound to it.
_SLM_ADDRESS = re.compile(
    r"\b(?:getSLMAdminUrl|getSLMUrl|slmAdminUrl|slmUrl|slm_admin|slmadmin|slmClient|SlmClient)\b"
    r"|\bget\w*Url\(\s*['\"]slm['\"]"
)

#: Written-out paths that are not links: old bookmarks that leave for the SLM (#20605).
_OLD_BOOKMARKS = frozenset({"/slm/tools/novnc", "/slm/themes"})
_BOOKMARK_MODULE = f"{SOURCE}/router/slmRedirectRoutes.ts"
#: The admin link, in the navigation.
_ADMIN_LINK = f"{SOURCE}/config/navItems.ts"
#: Other places that send an administrator to the SLM today. Each shows its link to administrators only.
_RECORDED_LINKS = {
    "autobot-frontend/src/components/knowledge/WebResearchStatus.vue": "the SLM page that sets up web research",
    "autobot-frontend/src/components/settings/AdditionalThemesGroup.vue": "the SLM page that installs themes",
    "autobot-frontend/src/router/slmRedirectRoutes.ts": "old main-app addresses of screens that moved to the SLM",
}
#: Places that call the SLM's API from the main app today, with its own token or none.
_RECORDED_API_USERS = {
    "autobot-frontend/src/utils/slmClient.ts": "the one client for the SLM's API",
    "autobot-frontend/src/composables/useHostInventory.ts": "the list of hosts",
    "autobot-frontend/src/composables/useTLSCredentials.ts": "TLS certificates, after signing in to the SLM",
}
#: ``{new path: the recorded path it had}``, for a recorded file that was renamed; the old key leaves its table.
_RENAMED: dict[str, str] = {}


@functools.cache
def _repository() -> Tree:
    return Tree.of_repo(repo_root())


def _builds_a_library(config: str) -> bool:
    masked = without_strings(config)
    ends = {start: end for start, end, _ in bracket_pairs(masked)}
    starts = (match.end() for match in _BUILD_OPTIONS.finditer(masked))
    return any(re.search(r"\blib\s*:", masked[start : ends.get(start, start)]) for start in starts)


def _vite_apps(tree: Tree) -> list[str]:
    """The folder of every Vite app: one entry for each config that builds no library, and one for each package that
    runs Vite with no config at all."""
    configs = [rel for rel in tree.select("ts", "js") if _VITE_CONFIG.search(rel)]
    apps = [posixpath.dirname(rel) for rel in configs if not _builds_a_library(code_text(tree.text(rel), name=rel))]
    configured = {posixpath.dirname(rel) for rel in configs}
    for rel in tree.select("package.json"):
        folder = posixpath.dirname(rel)
        scripts = json.loads(tree.text(rel)).get("scripts", {}).values()
        if folder not in configured and any(_RUNS_VITE.search(script) for script in scripts):
            apps.append(folder)
    return sorted(apps)


def _main_app_code(tree: Tree) -> dict[str, str]:
    """The main app's shipped source without its comments; the generated types are not written by anybody."""
    sources = {}
    for rel in tree.select(".ts", ".vue", ".js", under=(SOURCE,)):
        if not rel.startswith(f"{_GENERATED}/") and "slm" in tree.text(rel).lower():
            text = strip_html_comments(tree.text(rel)) if rel.endswith(".vue") else tree.text(rel)
            sources[rel] = code_text(text, name=rel, strip_trailing=True)
    return sources


def _written_out_paths(tree: Tree) -> set[tuple[str, str]]:
    """``(file, path)`` of every SLM path in the main app's code that is not an API path."""
    return {
        (rel, path)
        for rel, text in _main_app_code(tree).items()
        for path in _SLM_PATH.findall(text)
        if not _SLM_API.match(path)
    }


def _links_through_the_address(tree: Tree) -> set[str]:
    """Files other than the configuration module that ask for the SLM's address."""
    return {rel for rel, text in _main_app_code(tree).items() if rel != _CONFIG_MODULE and _SLM_ADDRESS.search(text)}


# --- exactly two Vite apps ---------------------------------------------------------------------------------------


def test_the_repository_has_exactly_two_vite_apps():
    assert _vite_apps(_repository()) == _APPS, (
        "a new screen belongs in the main app or in the SLM, and shared parts in libs/autobot-ui as a library build "
        "(docs/developer/SLM_MAIN_APP_BOUNDARY.md)"
    )


_APP_CONFIG = "export default defineConfig({ plugins: [vue()], build: { outDir: 'dist' } }) // not a lib: build\n"
_LIBRARY_CONFIG = "export default defineConfig({ build: { lib: { entry: 'src/index.ts' } } })\n"


@pytest.mark.parametrize(
    ("extra", "third"),
    [
        ({"autobot-admin/vite.config.ts": _APP_CONFIG}, ["autobot-admin"]),
        ({"autobot-frontend/vite.admin.config.mjs": _APP_CONFIG}, ["autobot-frontend"]),
        ({"tools-ui/package.json": '{"scripts": {"build": "vue-tsc -b && vite build"}}'}, ["tools-ui"]),
        ({"libs/kit/vite.config.ts": _LIBRARY_CONFIG, "libs/kit/package.json": '{"scripts": {"dev": "vite"}}'}, []),
        ({"autobot-frontend/vitest.config.ts": _APP_CONFIG, "site/package.json": '{"scripts": {"t": "vitest"}}'}, []),
    ],
)
def test_a_third_vite_app_is_seen_and_a_library_is_not(extra, third):
    two = {"autobot-frontend/vite.config.js": _APP_CONFIG, "autobot-slm-frontend/vite.config.ts": _APP_CONFIG}
    assert _vite_apps(Tree.of_files({**two, **extra})) == sorted([*_APPS, *third])


# --- no links into the SLM but the admin link --------------------------------------------------------------------


def test_the_main_app_writes_out_no_path_into_the_slm():
    """Exact both ways: a new path fails, and so does an expected one that is gone, or that the scan cannot see."""
    expected = {(_BOOKMARK_MODULE, path) for path in _OLD_BOOKMARKS} | {(_CONFIG_MODULE, "/slm")}
    assert _written_out_paths(_repository()) == expected


def test_only_the_admin_link_and_the_recorded_places_lead_to_the_slm():
    """Exact both ways, like the one above."""
    assert _links_through_the_address(_repository()) == {_ADMIN_LINK, *_RECORDED_LINKS, *_RECORDED_API_USERS}


@pytest.mark.parametrize(
    ("name", "table"), [("_RECORDED_LINKS", _RECORDED_LINKS), ("_RECORDED_API_USERS", _RECORDED_API_USERS)]
)
def test_the_recorded_places_only_shrink(name, table):
    rel = "repo_tests/slm_boundary_19843_test.py"
    added = keys_added_over_base(repo_root(), rel, name, table)
    before = base_table(repo_root(), (rel,), name) if added else {}
    new = _not_renames(added, _RENAMED, before, table)
    assert not new, f"the main app needs no further way into the SLM than its admin link (a rename: _RENAMED): {new}"


def _not_renames(added: list[str], renamed: dict[str, str], before: dict, now: dict) -> list[str]:
    """The added keys that are not a recorded key under its new path."""
    return [key for key in added if not (renamed.get(key) in before and renamed[key] not in now)]


@pytest.mark.parametrize(
    ("renamed", "now", "left"),
    [
        ({"new.ts": "old.ts"}, {"new.ts": ""}, []),
        ({"new.ts": "old.ts"}, {"new.ts": "", "old.ts": ""}, ["new.ts"]),
        ({"new.ts": "never.ts"}, {"new.ts": ""}, ["new.ts"]),
        ({}, {"new.ts": ""}, ["new.ts"]),
    ],
)
def test_a_recorded_place_may_be_renamed_when_the_old_one_leaves(renamed, now, left):
    assert _not_renames(["new.ts"], renamed, {"old.ts": ""}, now) == left


@pytest.mark.parametrize(
    ("source", "paths"),
    [
        ('<template><a href="/slm/nodes">Nodes</a></template>', {"/slm/nodes"}),
        ("<template><p>it's here</p><RouterLink to='/slm'>don't</RouterLink></template>", {"/slm"}),
        ("<script setup>\nwindow.open(`${origin}/slm/security?tab=1`)\n</script>", {"/slm/security?tab=1"}),
        ("<script setup>\nconst at = 'https://slm.example/slm/nodes'\n</script>", {"/slm/nodes"}),
        ("<script setup>\nfetch('/slm/api/nodes')\n</script>", set()),
        ("<script setup>\n// was '/slm/nodes'\nimport A from '@/views/slm/A.vue'\n</script>", set()),
        ("<template><!-- <a href='/slm/nodes'> --><a href='/slmish'>x</a></template>", set()),
    ],
)
def test_a_path_into_the_slm_is_seen_and_an_api_call_is_not(source, paths):
    tree = Tree.of_files({f"{SOURCE}/views/Sample.vue": source})
    assert {path for _, path in _written_out_paths(tree)} == paths


def test_a_link_through_the_address_is_seen_and_a_comment_is_not():
    tree = Tree.of_files(
        {
            f"{SOURCE}/views/Link.vue": "<script setup>\nconst at = `${getSLMAdminUrl()}/nodes`\n</script>",
            f"{SOURCE}/views/Prose.vue": "<script setup>\n// getSLMAdminUrl() is for navItems\n</script>",
            f"{SOURCE}/views/Link.test.ts": "getSLMAdminUrl()",
        }
    )
    assert _links_through_the_address(tree) == {f"{SOURCE}/views/Link.vue"}


@pytest.mark.parametrize(
    "use",
    [
        "window.open(getSLMUrl() + '/nodes')",
        "const at = config.slmUrl",
        "import { slmClient } from '@/utils/slmClient'",
        "new SlmClient()",
        "getServiceUrl('slm')",
    ],
)
def test_every_way_to_the_slms_address_is_seen(use):
    tree = Tree.of_files({f"{SOURCE}/views/Slm.vue": f"<script setup>\n{use}\n</script>"})
    assert _links_through_the_address(tree) == {f"{SOURCE}/views/Slm.vue"}
