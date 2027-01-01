# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One Storybook base for the kit and both apps, a story per kit component, and CI builds them (#14783).

The kit has no Storybook installation of its own: its configuration is `autobot-frontend/.storybook-kit`.
"""

from __future__ import annotations

import re

import pytest
import yaml
from repo_tests._paths import repo_root

_BASE = "libs/autobot-ui/storybook/base.mjs"
_PREVIEW_BASE = "libs/autobot-ui/storybook/preview.mjs"
_CONFIGS = (
    "autobot-frontend/.storybook",
    "autobot-frontend/.storybook-kit",
    "autobot-slm-frontend/.storybook",
)
_KIT_PREVIEW = "autobot-frontend/.storybook-kit/preview.ts"
_EXPORT = re.compile(r"export \{ default as (\w+) \} from '\./src/components/\1\.vue'")
_BUILDS = (
    ("_gate-frontend-test.yml", "unit-tests", "npm run build-storybook -- --quiet"),
    ("_gate-frontend-test.yml", "unit-tests", "npm run build-storybook:kit -- --quiet"),
    ("_gate-slm-frontend.yml", "slm-frontend-check", "npm run build-storybook -- --quiet"),
)


def _read(path: str) -> str:
    return (repo_root() / path).read_text(encoding="utf-8")


def _without_story(index: str) -> list[str]:
    """The components *index* exports that have no stories file beside them."""
    components = repo_root() / "libs/autobot-ui/src/components"
    return [name for name in _EXPORT.findall(index) if not (components / f"{name}.stories.ts").is_file()]


def test_every_component_the_kit_exports_has_a_story() -> None:
    index = _read("libs/autobot-ui/index.ts")
    assert len(_EXPORT.findall(index)) >= 35, "the export pattern no longer reads the kit's index"
    assert not _without_story(index)


def test_a_component_without_a_story_is_reported() -> None:
    """The control: a name with no stories file is not passed over."""
    assert _without_story("export { default as Absent } from './src/components/Absent.vue'") == ["Absent"]


@pytest.mark.parametrize("config", _CONFIGS)
def test_each_config_takes_the_shared_base(config: str) -> None:
    main = _read(f"{config}/main.js")
    assert "...sharedMain" in main and "libs/autobot-ui/storybook/base.mjs" in main
    assert "framework:" not in main and "addons:" not in main, f"{config} restates what {_BASE} holds"
    preview = _read(f"{config}/preview.ts")
    assert "parameters: sharedParameters" in preview and "libs/autobot-ui/storybook/preview.mjs" in preview


@pytest.mark.parametrize("path", [_BASE, _PREVIEW_BASE])
def test_the_base_imports_nothing(path: str) -> None:
    """The kit directory has no Storybook installed, so a bare import there would not resolve."""
    assert not re.findall(r"^\s*import\s", _read(path), re.M)


def test_the_kit_preview_switches_between_both_apps_tokens() -> None:
    preview = _read(_KIT_PREVIEW)
    sheets = re.findall(r"^import \w+ from '([^']+\.css)\?inline';", preview, re.M)
    assert {sheet.split("/src/")[0] for sheet in sheets} == {"..", "../../autobot-slm-frontend"}
    folder = (repo_root() / _KIT_PREVIEW).parent
    assert not [sheet for sheet in sheets if not (folder / sheet).is_file()]
    assert "globalTypes" in preview and "value: 'slm'" in preview and "value: 'main'" in preview


@pytest.mark.parametrize(("workflow", "job", "command"), _BUILDS)
def test_ci_builds_the_storybook(workflow: str, job: str, command: str) -> None:
    steps = yaml.safe_load(_read(f".github/workflows/{workflow}"))["jobs"][job]["steps"]
    found = [step for step in steps if step.get("run", "").strip() == command]
    assert len(found) == 1 and not found[0].get("continue-on-error")
