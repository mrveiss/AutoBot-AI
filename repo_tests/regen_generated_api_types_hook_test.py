# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A staged router or schema change regenerates api.ts before push (#21728).

``scripts/regen-generated-api-types.sh`` is the one recipe (#22926), and two pre-commit hooks run it
when a file that shapes the main or SLM schema is staged. These tests pin the three things that can drift
apart: the hooks exist and call the script; the gate, its autofix and both ``gen:types`` npm scripts call it
and carry no copy of the recipe; and the hooks' file filters reach real router files while leaving tests out.
"""

from __future__ import annotations

import json
import re

import pytest
import yaml
from repo_tests._paths import repo_root

_ROOT = repo_root()
_SCRIPT = "scripts/regen-generated-api-types.sh"
_GATE = ".github/workflows/_gate-generated-types.yml"
_AUTOFIX = ".github/actions/generated-types-autofix/action.yml"
_HOOKS = {"regen-generated-api-types-main": "main", "regen-generated-api-types-slm": "slm"}
# The recipe's own commands: present in the script, absent from every caller.
_RECIPE = (
    "scripts/audit_api_wiring.py --dump-openapi",
    "--dump-slm-openapi autobot-slm-frontend/openapi.json --no-websocket-paths",
    "openapi-typescript",
    "-o src/types/generated/api.ts --additional-properties",
)
_RUNS = re.compile(r"(?m)^\s*(?:run: )?(?:VIRTUAL_ENV=\S+ )?scripts/regen-generated-api-types\.sh (.+)$")
_FRONTENDS = {"autobot-frontend": "main", "autobot-slm-frontend": "slm"}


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
def test_the_script_holds_the_recipe(fragment: str) -> None:
    assert fragment in (_ROOT / _SCRIPT).read_text(encoding="utf-8"), f"{_SCRIPT} does not run {fragment!r}"


def _run_blocks(path: str) -> str:
    doc = yaml.safe_load((_ROOT / path).read_text(encoding="utf-8"))
    jobs = doc.get("jobs") or {"action": doc.get("runs")}
    return "\n".join(step.get("run", "") for job in jobs.values() for step in job["steps"])


@pytest.mark.parametrize(
    ("path", "calls"),
    [
        (_GATE, ["--no-install --schema-out openapi.json main", "--no-install slm"]),
        (_AUTOFIX, ["--no-install main", "--no-install slm"]),
    ],
)
def test_ci_calls_the_script_and_carries_no_copy(path: str, calls: list[str]) -> None:
    runs = _run_blocks(path)
    assert _RUNS.findall(runs) == calls, path
    for copy in ("audit_api_wiring.py", "npx ", "dump_openapi.py", "-o src/types/generated/api.ts"):
        assert copy not in runs, f"{path} runs its own copy of the recipe: {copy!r}"


@pytest.mark.parametrize(("frontend", "target"), sorted(_FRONTENDS.items()))
def test_both_gen_types_npm_scripts_call_the_script(frontend: str, target: str) -> None:
    scripts = json.loads((_ROOT / frontend / "package.json").read_text(encoding="utf-8"))["scripts"]
    assert scripts["gen:types"] == f"bash ../{_SCRIPT} {target}"
    assert scripts["gen:types:openapi"] == f"bash ../{_SCRIPT} --schema-only {target}"


def test_only_the_dumper_drops_the_websocket_paths() -> None:
    """#21050: each place used to strip the key itself; every dump now asks the dumper to leave it out."""
    text = (_ROOT / _SCRIPT).read_text(encoding="utf-8")
    assert "pop(" not in text, f"{_SCRIPT} edits the schema after the dump; use --no-websocket-paths"
    dumps = len(re.findall(r"--dump-(?:slm-)?openapi \S+", text))
    assert dumps == len(re.findall(r"--dump-(?:slm-)?openapi \S+ --no-websocket-paths", text)) == 2


@pytest.mark.parametrize("filter_key", ["types", "slm_types"])
def test_a_change_of_the_recipe_runs_the_gate(filter_key: str) -> None:
    filters = yaml.safe_load((_ROOT / ".github/filters/gate-paths.yml").read_text(encoding="utf-8"))
    recipe = {_SCRIPT, "scripts/lib/hook-python.sh", "scripts/lib/hook-node.sh", "constraints/shared.txt"}
    assert recipe <= set(filters[filter_key]), f"{filter_key} lacks {recipe - set(filters[filter_key])}"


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
