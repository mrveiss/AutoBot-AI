# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Storybook loads the app's global stylesheets from the same list the app does (#18687).

`autobot-frontend/.storybook/preview.ts` imported `../src/assets/main.css` on its
own. When #17613 folded that file away, Storybook could no longer build, and the
visual-regression job -- the safety net for GUI convergence -- compared nothing
from 2026-10-11 until this was found. The app's list (`src/main.ts`) and
Storybook's had drifted because there were two.

Now both import `src/assets/global-styles.ts`. This keeps it that way:

* both entries import the shared module;
* `main.ts` imports no stylesheet directly, so a new global sheet cannot be
  added to the app alone;
* every relative import in `preview.ts` names a file that exists.
"""

from __future__ import annotations

import posixpath
import re
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

# What this guard reads, declared for scoping (#22586): only the frontend trees.
SUBJECTS = ("frontend",)

_FRONTEND = Path("autobot-frontend")
_MAIN = _FRONTEND / "src" / "main.ts"
_PREVIEW = _FRONTEND / ".storybook" / "preview.ts"
_MODULE = _FRONTEND / "src" / "assets" / "global-styles.ts"
_SLM_MAIN = Path("autobot-slm-frontend") / "src" / "main.ts"
_SLM_PREVIEW = Path("autobot-slm-frontend") / ".storybook" / "preview.ts"
_IMPORT = re.compile(r"^\s*import\s+(?:[^'\"]*?\sfrom\s+)?['\"]([^'\"]+)['\"]", re.M)
_SUFFIXES = ("", ".ts", ".js", ".mjs", ".vue", ".css", "/index.ts")


def _read(path: Path) -> str:
    return (repo_root() / path).read_text(encoding="utf-8")


def _imports(path: Path) -> list[str]:
    return _IMPORT.findall(_read(path))


def _resolves(importer: Path, spec: str) -> bool:
    """A relative import resolves when some file the bundler would try exists."""
    base = (repo_root() / importer).parent / spec
    return any(Path(f"{base}{suffix}").is_file() for suffix in _SUFFIXES)


def test_the_shared_module_exists_and_lists_stylesheets() -> None:
    specs = _imports(_MODULE)
    assert any(s.endswith(".css") for s in specs), f"{_MODULE} imports no stylesheet"


def test_the_app_loads_its_global_styles_from_the_shared_module() -> None:
    assert "./assets/global-styles" in _imports(_MAIN)


def test_storybook_loads_the_same_shared_module() -> None:
    assert "../src/assets/global-styles" in _imports(_PREVIEW)


def test_main_ts_imports_no_stylesheet_directly() -> None:
    direct = [s for s in _imports(_MAIN) if s.endswith(".css") or s.startswith("@autobot/ui/")]
    assert (
        not direct
    ), f"#18687: {direct} are imported by main.ts alone; add them to {_MODULE.name} so Storybook loads them too"


def _stylesheets(entry: Path, source: str) -> list[str]:
    """The stylesheets *source* imports, in order: a file as its path in the repository, seen from *entry*."""
    sheets = [
        s for s in _IMPORT.findall(source) if s.endswith(".css") or s in ("@autobot/ui/tokens", "@autobot/ui/adapter")
    ]
    return [posixpath.normpath(f"{entry.parent.as_posix()}/{s}") if s.startswith(".") else s for s in sheets]


def test_the_slm_storybook_loads_what_the_slm_app_loads() -> None:
    """The SLM's own Storybook showed kit stories without any --aui-* value (#14778)."""
    app = _stylesheets(_SLM_MAIN, _read(_SLM_MAIN))
    assert "@autobot/ui/adapter" in app, f"{_SLM_MAIN} no longer loads the kit's tokens here; read its new place"
    assert _stylesheets(_SLM_PREVIEW, _read(_SLM_PREVIEW)) == app
    assert "dataset.app = 'slm'" in _read(_SLM_PREVIEW)


@pytest.mark.parametrize(
    ("preview", "same"),
    [
        ("import '../src/a/main.css'\nimport '@autobot/ui/tokens'\nimport '@autobot/ui/adapter'\n", True),
        ("import '@autobot/ui/tokens'\nimport '@autobot/ui/adapter'\n", False),
        ("import '../src/a/main.css'\nimport '@autobot/ui/adapter'\n", False),
        ("import '@autobot/ui/tokens'\nimport '@autobot/ui/adapter'\nimport '../src/a/main.css'\n", False),
        ("import '../src/main.css'\nimport '@autobot/ui/tokens'\nimport '@autobot/ui/adapter'\n", False),
    ],
    ids=["the same", "main.css missing", "tokens missing", "another order", "another folder"],
)
def test_a_preview_that_loads_other_stylesheets_is_told_apart(preview: str, same: bool) -> None:
    """The control: an omitted or moved stylesheet must not compare equal to the app's list."""
    app = "import './a/main.css'\nimport '@autobot/ui/tokens'\nimport '@autobot/ui/adapter'\n"
    assert (_stylesheets(_SLM_PREVIEW, preview) == _stylesheets(_SLM_MAIN, app)) is same


@pytest.mark.parametrize("preview", [_PREVIEW, _SLM_PREVIEW], ids=["main app", "SLM"])
def test_every_relative_import_in_the_storybook_preview_resolves(preview: Path) -> None:
    missing = [s for s in _imports(preview) if s.startswith(".") and not _resolves(preview, s)]
    assert not missing, f"#18687: {preview} imports files that do not exist: {missing}"


@pytest.mark.parametrize(
    ("spec", "expected"),
    [("../src/assets/global-styles", True), ("../src/assets/main.css", False), ("../src/assets/base.css", True)],
)
def test_the_resolver_tells_a_present_file_from_a_missing_one(spec: str, expected: bool) -> None:
    """The control: main.css (the file that broke Storybook) must read as missing."""
    assert _resolves(_PREVIEW, spec) is expected
