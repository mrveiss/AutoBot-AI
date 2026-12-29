# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A staged router or schema change regenerates api.ts before push (#21728).

``scripts/regen-generated-api-types.sh`` runs the generated-types gate's own recipe offline, and two
pre-commit hooks run it when a file that shapes the main or SLM schema is staged. These tests pin the
three things that can drift apart: the hooks exist and call the script, the script runs the same dump
and openapi-typescript commands as the gate, and the hooks' file filters reach real router files while
leaving tests out.
"""

from __future__ import annotations

import re

import pytest
import yaml
from repo_tests._paths import repo_root

_ROOT = repo_root()
_SCRIPT = "scripts/regen-generated-api-types.sh"
_GATE = ".github/workflows/_gate-generated-types.yml"
_AUTOFIX = ".github/actions/generated-types-autofix/action.yml"
_HOOKS = {"regen-generated-api-types-main": "main", "regen-generated-api-types-slm": "slm"}
# Each recipe fragment must appear in both the gate and the script, or the hook and CI disagree.
_RECIPE = (
    "scripts/audit_api_wiring.py --dump-openapi",
    "--dump-slm-openapi autobot-slm-frontend/openapi.json --no-websocket-paths",
    "openapi-typescript",
    "-o src/types/generated/api.ts --additional-properties",
)


def _hooks() -> dict[str, dict]:
    config = yaml.safe_load((_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    return {h["id"]: h for repo in config["repos"] for h in repo["hooks"] if h["id"] in _HOOKS}


def test_both_hooks_run_the_script_for_their_target() -> None:
    hooks = _hooks()
    assert set(hooks) == set(_HOOKS), f"missing pre-commit hooks: {set(_HOOKS) - set(hooks)}"
    for hook_id, target in _HOOKS.items():
        hook = hooks[hook_id]
        assert hook["entry"].split() == [_SCRIPT, target], hook_id
        assert hook["language"] == "script" and hook["pass_filenames"] is True, hook_id
        assert hook["stages"] == ["pre-commit"], f"{hook_id}: pushes skip pre-push, so it must run at commit"


@pytest.mark.parametrize("fragment", _RECIPE)
def test_the_script_runs_the_gates_recipe(fragment: str) -> None:
    gate = (_ROOT / _GATE).read_text(encoding="utf-8")
    script = (_ROOT / _SCRIPT).read_text(encoding="utf-8")
    assert fragment in gate, f"the gate no longer runs {fragment!r}; update {_SCRIPT} to match it"
    assert fragment in script, f"{_SCRIPT} does not run the gate's {fragment!r}"


@pytest.mark.parametrize("path", [_SCRIPT, _GATE, _AUTOFIX])
def test_only_the_dumper_drops_the_websocket_paths(path: str) -> None:
    """#21050: each place used to strip the key itself; every dump now asks the dumper to leave it out."""
    text = (_ROOT / path).read_text(encoding="utf-8")
    assert "pop(" not in text, f"{path} edits the schema after the dump; use --no-websocket-paths"
    dumps = len(re.findall(r"--dump-(?:slm-)?openapi \S+", text))
    assert dumps == len(re.findall(r"--dump-(?:slm-)?openapi \S+ --no-websocket-paths", text)) == 2, path


@pytest.mark.parametrize(
    ("hook_id", "path", "fires"),
    [
        ("regen-generated-api-types-main", "autobot-backend/api/analytics.py", True),
        ("regen-generated-api-types-main", "autobot-backend/llc/api/_common.py", True),
        ("regen-generated-api-types-main", "scripts/audit_api_wiring.py", True),
        ("regen-generated-api-types-main", "autobot-backend/api/analytics_code_test.py", False),
        ("regen-generated-api-types-slm", "autobot-slm-backend/main.py", True),
        ("regen-generated-api-types-slm", "autobot-slm-backend/api/_post_sync_plan.py", True),
        ("regen-generated-api-types-slm", "autobot-backend/api/analytics.py", False),
    ],
)
def test_the_file_filter_passes_backend_files_and_skips_tests(hook_id: str, path: str, fires: bool) -> None:
    assert (_ROOT / path).is_file(), f"fixture path {path} is gone; pick a current one"
    hook = _hooks()[hook_id]
    matched = bool(re.search(hook["files"], path)) and not re.search(hook.get("exclude", "^$"), path)
    assert matched is fires, f"{hook_id} on {path}: expected fires={fires}"


def test_the_schema_shaping_packages_the_script_checks_are_exact_pins() -> None:
    """The script builds a pinned venv when the interpreter differs from the fastapi/pydantic/starlette pins.

    That check compares against ``name==version`` lines; a package losing its exact pin would make every
    regeneration refuse, so the pins and the script's package list are held together here.
    """
    script = (_ROOT / _SCRIPT).read_text(encoding="utf-8")
    checked = re.search(r'(?m)^SCHEMA_PINS="([a-z -]+)"', script)
    assert checked, f"{_SCRIPT} no longer checks the schema-shaping pins"
    assert checked.group(1).split(), "the pinned-package population is empty: the check would pass vacuously"
    constraints = (_ROOT / "constraints/shared.txt").read_text(encoding="utf-8")
    for name in checked.group(1).split():
        assert re.search(rf"(?m)^{re.escape(name)}==\S", constraints), f"{name} is not an exact pin"


# The script's own content filter: the ERE it greps staged files with, read from the script.
_SHAPES = re.compile(r"grep -qE '([^']+)' -- \"\$f\"")


@pytest.mark.parametrize(
    ("path", "shapes"),
    [
        ("autobot-backend/api/analytics.py", True),
        ("autobot-backend/transcriber/routes", True),
        ("autobot-backend/llc/api", True),
        ("autobot_shared/isolated_git.py", False),
    ],
)
def test_the_content_filter_finds_routers_wherever_they_live(path: str, shapes: bool) -> None:
    """Routers live in a dozen directories; the script reads content, so a new one needs no path list."""
    found = _SHAPES.search((_ROOT / _SCRIPT).read_text(encoding="utf-8"))
    assert found, f"{_SCRIPT} no longer greps staged files for schema-shaping code"
    pattern = re.compile(found.group(1))
    target = _ROOT / path
    files = sorted(target.rglob("*.py")) if target.is_dir() else [target]
    assert files, f"fixture {path} is gone; pick a current one"
    hit = any(pattern.search(f.read_text(encoding="utf-8")) for f in files)
    assert hit is shapes, f"{path}: expected shapes={shapes}"


def test_ci_pre_commit_sweep_skips_the_hooks() -> None:
    """CI has neither the pins nor node_modules there; verify-generated-types is CI's gate."""
    gate = (_ROOT / ".github/workflows/_gate-precommit.yml").read_text(encoding="utf-8")
    skip = re.search(r"(?m)^\s*SKIP: (\S+)$", gate)
    assert skip and set(skip.group(1).split(",")) >= set(_HOOKS), "the CI sweep must SKIP both regen hooks"
