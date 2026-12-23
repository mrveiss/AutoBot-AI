# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No new npm dependency override; the existing ones only go away (#14789, AC step 6).

An ``overrides`` entry forces a transitive version instead of fixing the direct dependency
that pulls the bad one. #14789 targets zero entries repo-wide. Until then this guard stops
the count from growing and makes every removal visible.

BOUNDARY (declared here, where the number is read): the population is every git-tracked file
whose basename is exactly ``package.json`` -- the only name npm reads -- found with
``git ls-files``. Three blocks are read: ``overrides``, ``resolutions`` and ``pnpm.overrides``.
A nested block (``{"pkg": {"child": "x"}}``) is flattened to ``pkg > child``. Lockfiles,
``browser-package.json`` and untracked files are NOT read.

THE LIST ONLY SHRINKS. ``EXCEPTIONS`` is frozen at the entries on main when the guard landed.
An override not listed fails (new); a listed entry no longer in its manifest fails (stale), so
the PR that removes an override must delete its exception in the same commit. The guard needs
no re-pinned count: an empty detector makes every exception stale, so the positive control
is the tree itself.

ONE RECORDED WIDENING (#23619): six entries were added for open advisories that no direct
dependency release resolves (owner decision 2026-12-23: every alert is fixed, none dismissed).
Each reason names the pinning parent; the entry goes when that parent accepts the fixed version.

Package manifests and lockfiles are not edited here: removals need an ``npm install``
re-resolve, which is the follow-up work of #14789 steps 1-5.
"""

from __future__ import annotations

import json
import posixpath
from pathlib import Path

from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.isolated_git import git, make_repo
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_REPO_ROOT = repo_root()
_MANIFEST = "package.json"
_FE = "autobot-frontend/package.json"
_SLM = "autobot-slm-frontend/package.json"
_UI = "libs/autobot-ui/package.json"
_MCP = ".mcp/package.json"
_TRACKER = "autobot-infrastructure/shared/mcp/tools/mcp-autobot-tracker/package.json"
_THINKING = "autobot-infrastructure/shared/mcp/tools/mcp-structured-thinking/package.json"

_S1 = "step 1"
_S2 = "step 2"
_S3 = "step 3"
_S4 = "step 4"
_S5 = "step 5"
_TS = "forces tooling onto the root typescript; re-evaluate once #14788 unifies it"
_REDOCLY = "masks the exact minimatch pin in @redocly/openapi-core; fix by upgrading openapi-typescript"
_UNMEASURED = "no per-override finding yet; re-resolve and diff the tree when removing"
_DOMUTILS = "#23619: htmlparser2 9 (via postcss-html) pins domutils ^3, all of it vulnerable"
_GLOB = "#23619: js-beautify 2.0.3 (latest, via @vue/test-utils) pins glob ^13, all >=13.0.5 vulnerable"

#: (manifest, "<block>:<key path>") -> (the #14789 step that removes it, reason). SHRINKS ONLY.
EXCEPTIONS: dict[tuple[str, str], tuple[str, str]] = {
    (_FE, "overrides:js-yaml"): (_S3, "parents @redocly/openapi-core and cosmiconfig; upgrade those"),
    (_FE, "overrides:axios"): (_S4, _UNMEASURED),
    (_FE, "overrides:brace-expansion"): (_S4, "redundant once minimatch 10 resolves it unaided"),
    (_FE, "overrides:undici"): (_S4, _UNMEASURED),
    (_FE, "overrides:minimatch"): (_S4, _REDOCLY),
    (_FE, "overrides:uuid"): (_S1, "dead: uuid is not in the resolved tree"),
    (_FE, "overrides:qs"): (_S3, "sole parent is @cypress/request; upgrade cypress"),
    (_FE, "overrides:systeminformation"): (_S4, _UNMEASURED),
    (_FE, "overrides:shell-quote"): (_S3, "sole direct dependent is npm-run-all2; upgrade it"),
    (_FE, "overrides:openapi-typescript > typescript"): (_S5, _TS),
    (_FE, "overrides:@typescript-eslint/utils > typescript"): (_S5, _TS),
    (_FE, "overrides:@vue/eslint-config-typescript > typescript"): (_S5, _TS),
    (_SLM, "overrides:js-yaml"): (_S3, "parents @redocly/openapi-core and cosmiconfig; upgrade those"),
    (_SLM, "overrides:brace-expansion@5"): (_S4, _REDOCLY),
    (_SLM, "overrides:undici"): (_S4, _UNMEASURED),
    (_SLM, "overrides:openapi-typescript > typescript"): (_S5, _TS),
    (_FE, "overrides:domutils"): (_S4, _DOMUTILS),
    (_SLM, "overrides:domutils"): (_S4, _DOMUTILS),
    (_FE, "overrides:glob"): (_S4, _GLOB),
    (_SLM, "overrides:glob"): (_S4, _GLOB),
    (_FE, "overrides:postcss-selector-parser@6"): (_S4, "#23619: @tailwindcss/typography 0.5.20 (latest) pins 6.0.10"),
    (_SLM, "overrides:minimatch@10"): (_S4, "#23619: glob ^10.2.2 and editorconfig ~10.2.4 take only vulnerable 10.x"),
    (_UI, "overrides:brace-expansion"): (_S4, _UNMEASURED),
    (_UI, "overrides:glob"): (_S4, _UNMEASURED),
    (_UI, "overrides:minimatch"): (_S4, _UNMEASURED),
    (_MCP, "overrides:qs"): (_S3, _UNMEASURED),
    (_TRACKER, "overrides:uuid"): (_S3, _UNMEASURED),
    (_TRACKER, "overrides:qs"): (_S3, _UNMEASURED),
    (_THINKING, "overrides:qs"): (_S3, _UNMEASURED),
    (_THINKING, "overrides:@babel/core"): (_S3, _UNMEASURED),
}


def _manifests(root: Path) -> list[str]:
    """Every tracked file named exactly ``package.json``."""
    try:
        tracked = tracked_paths(root)
    except EmptyEnumeration:
        return []
    return sorted(p for p in tracked if posixpath.basename(p) == _MANIFEST)


REACH = declare(
    "npm-override-manifests",
    discover=_manifests,
    what="tracked package.json manifests",
)


def _flatten(prefix: str, block: object) -> list[str]:
    """Key paths of an override block, nested ``{"a": {"b": v}}`` becoming ``a > b``."""
    if not isinstance(block, dict):
        return []
    found = []
    for key, value in block.items():
        if isinstance(value, dict):
            found += [f"{key} > {sub}" for sub in _flatten("", value)]
        else:
            found.append(str(key))
    return [f"{prefix}{name}" for name in found]


def _entries(data: object) -> list[str]:
    """``<block>:<key path>`` for every override a parsed manifest declares."""
    if not isinstance(data, dict):
        return []
    pnpm = data.get("pnpm")
    blocks = {
        "overrides": data.get("overrides"),
        "resolutions": data.get("resolutions"),
        "pnpm.overrides": pnpm.get("overrides") if isinstance(pnpm, dict) else None,
    }
    return [e for name, block in blocks.items() for e in _flatten(f"{name}:", block)]


def declared_overrides(root: Path) -> set[tuple[str, str]]:
    """Every ``(manifest, entry)`` override declared by a tracked manifest under *root*."""
    found = set()
    for rel in _manifests(root):
        data = json.loads((root / rel).read_text(encoding="utf-8"))
        found.update((rel, entry) for entry in _entries(data))
    return found


def violations(root: Path, exceptions: dict[tuple[str, str], tuple[str, str]]) -> tuple[list, list]:
    """``(new, stale)``: overrides with no exception, and exceptions with no override."""
    declared = declared_overrides(root)
    return sorted(declared - set(exceptions)), sorted(set(exceptions) - declared)


def _repo_with(tmp_path: Path, manifest: dict) -> Path:
    repo = make_repo(tmp_path / "repo")
    (repo / "app").mkdir()
    (repo / "app" / _MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    git(repo, "add", "-A")
    return repo


def test_no_override_outside_the_exceptions_list():
    new, _ = violations(_REPO_ROOT, EXCEPTIONS)
    assert not new, f"new dependency override(s), forbidden by #14789 -- fix the direct dependency instead: {new}"


def test_every_exception_is_still_an_override():
    _, stale = violations(_REPO_ROOT, EXCEPTIONS)
    assert not stale, f"exception(s) with no override left -- delete them from EXCEPTIONS (list only shrinks): {stale}"


def test_every_exception_names_its_step_and_reason():
    for key, (step, reason) in EXCEPTIONS.items():
        assert step.startswith("step ") and reason.strip(), key


def test_a_new_key_fails(tmp_path):
    repo = _repo_with(tmp_path, {"overrides": {"left-pad": "1.0.0"}})
    assert violations(repo, {}) == ([("app/package.json", "overrides:left-pad")], [])


def test_a_stale_exception_fails(tmp_path):
    repo = _repo_with(tmp_path, {"name": "clean"})
    gone = {("app/package.json", "overrides:left-pad"): ("step 4", "x")}
    assert violations(repo, gone) == ([], [("app/package.json", "overrides:left-pad")])


def test_a_listed_override_passes(tmp_path):
    repo = _repo_with(tmp_path, {"overrides": {"left-pad": "1.0.0"}})
    ok = {("app/package.json", "overrides:left-pad"): ("step 4", "x")}
    assert violations(repo, ok) == ([], [])


def test_all_three_blocks_and_nesting_are_read(tmp_path):
    manifest = {"overrides": {"a": {"b": "1"}}, "resolutions": {"c": "2"}, "pnpm": {"overrides": {"d": "3"}}}
    repo = _repo_with(tmp_path, manifest)
    new, _ = violations(repo, {})
    assert [e for _, e in new] == ["overrides:a > b", "pnpm.overrides:d", "resolutions:c"]


def test_only_a_file_named_exactly_package_json_is_read(tmp_path):
    repo = make_repo(tmp_path / "repo")
    (repo / "browser-package.json").write_text(json.dumps({"overrides": {"x": "1"}}), encoding="utf-8")
    git(repo, "add", "-A")
    assert declared_overrides(repo) == set()
