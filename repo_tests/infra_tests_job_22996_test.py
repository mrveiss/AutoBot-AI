# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The infra-tests job: infrastructure-dependent tests run for real on the trusted self-hosted run (#22996, #22997).

Pins the wiring (services on ephemeral ports from the mirrored images, the groups that run, the always-reporting gate)
and the one script that turns a skip into a failure. The inventory of the live-backend files is checked against the
tree, so a new importer of the helpers cannot be left out of docs/developer/LIVE_BACKEND_TESTS.md.
"""

from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
from pathlib import Path

import yaml
from repo_tests._gate_if import gate_always_runs
from repo_tests._paths import repo_root

_ROOT = repo_root()
_CI = yaml.safe_load((_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
_JOBS = _CI["jobs"]
_MIRROR = (_ROOT / ".github/workflows/ci-image-mirror.yml").read_text(encoding="utf-8")
_SCRIPT = _ROOT / "scripts/ci/pytest_no_skips.sh"
_DOC = _ROOT / "docs/developer/LIVE_BACKEND_TESTS.md"
_BASH = shutil.which("bash")


def _needs(job: dict) -> list[str]:
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else needs


def _run_commands() -> str:
    return "\n".join(str(s.get("run", "")) for s in _JOBS["run-infra-tests"]["steps"])


def test_the_job_exists_only_on_the_trusted_self_hosted_run() -> None:
    job = _JOBS["run-infra-tests"]
    assert job["runs-on"] == "${{ fromJSON(needs.changes.outputs.runner) }}"
    assert "needs.changes.outputs.heavy_runner == 'true'" in job["if"]
    assert "needs.changes.outputs.trusted == 'true'" in job["if"]
    assert {"changes", "short-check"} <= set(_needs(job))
    route = next(s for s in _JOBS["changes"]["steps"] if s.get("id") == "route")
    assert 'echo "heavy_runner=true"' in route["run"] and 'echo "heavy_runner=false"' in route["run"]
    assert _JOBS["changes"]["outputs"]["heavy_runner"] == "${{ steps.route.outputs.heavy_runner }}"


def test_every_service_is_a_mirrored_image_on_an_ephemeral_port_with_no_volume() -> None:
    services = _JOBS["run-infra-tests"]["services"]
    assert set(services) == {"postgres", "redis", "redisstack"}
    for name, service in services.items():
        assert service["image"].startswith("ghcr.io/mrveiss/ci-"), name
        assert (
            f"dst: {service['image']}" in _MIRROR
        ), f"{name}: {service['image']} is not mirrored by ci-image-mirror.yml"
        assert all(":" not in str(p) for p in service["ports"]), f"{name}: a fixed host port collides between jobs"
        assert "volumes" not in service, name
        assert "--health-cmd" in service["options"], name


def test_the_endpoints_are_read_from_the_jobs_own_mapped_ports() -> None:
    step = next(s for s in _JOBS["run-infra-tests"]["steps"] if "service containers" in str(s.get("name", "")))
    assert set(step["env"]) == {"PG_PORT", "REDIS_PORT", "STACK_PORT"}
    assert all("job.services." in v and ".ports[" in v for v in step["env"].values())
    for name in (
        "AUTOBOT_MIGRATION_TEST_ADMIN_URL",
        "AUTOBOT_MIGRATION_TEST_REQUIRE_DB=1",
        "AUTOBOT_COMPANY_OS_E2E_PG_HOST",
        "AUTOBOT_COMPANY_OS_E2E_REDIS_PORT",
        "AUTOBOT_REDIS_STACK_TEST_ENDPOINT",
    ):
        assert name in step["run"], name


_LIVE_FILES = (
    "api/file_upload_comprehensive_test.py",
    "services/settings_debug_test.py",
    "utils/monitoring_alerts_test.py",
    "metrics/metrics_system_e2e_test.py",
    "workflow_scheduler_e2e_test.py",
    "workflow_templates/workflow_templates_e2e_test.py",
)


def test_each_group_runs_through_the_skip_is_failure_script() -> None:
    commands = _run_commands()
    groups = re.findall(r'pytest_no_skips\.sh "([^"]+)"', commands)
    assert groups == ["migration tests", "company os e2e", "redis stack", "entity extractor", "live backend"]
    for target in (
        "autobot-backend/tests/migrations/",
        "tests/company_os_e2e",
        "test_get_or_create_entity_real_redis_18417.py",
        "entity_extractor_test.py",
        *_LIVE_FILES,
    ):
        assert target in commands, target
    assert "python -m pytest" not in commands, "a group that does not go through the script could skip silently"
    assert "AUTOBOT_LIVE_TESTS=1" in commands and "AUTOBOT_TEST_BACKEND_URL" in commands


def test_the_gate_always_reports_and_fails_closed() -> None:
    gate = _JOBS["infra-tests"]
    assert gate_always_runs(gate["if"]) and gate["runs-on"] == "${{ fromJSON(needs.changes.outputs.gate_runner) }}"
    assert {"changes", "short-check", "run-infra-tests"} <= set(_needs(gate))
    cancel = next(s for s in gate["steps"] if "cancel-run-on-cancelled-upstream" in str(s.get("uses", "")))
    assert "needs.run-infra-tests.result" in cancel["with"]["results"]
    verdict = next(s for s in gate["steps"] if s.get("name") == "Verdict for infra-tests")
    body = verdict["run"]
    assert 'CHANGES_RESULT" != success' in body and 'WORK_OK" != true' in body and "exit 1" in body
    assert "not applicable" in body, "a hosted run reports, it does not skip"


def _run_script(tmp_path: Path, output: str, exit_code: int) -> subprocess.CompletedProcess:
    shim = tmp_path / "bin"
    shim.mkdir()
    (tmp_path / "out.txt").write_text(output, encoding="utf-8")
    python = shim / "python"
    python.write_text(f'#!{_BASH}\ncat "{tmp_path}/out.txt"\nexit {exit_code}\n', encoding="utf-8")
    python.chmod(0o755)
    env = {**os.environ, "PATH": f"{shim}:{os.environ['PATH']}"}
    return subprocess.run(
        [_BASH, str(_SCRIPT), "group", "x_test.py"], capture_output=True, text=True, env=env, check=False
    )


def test_a_clean_pass_is_accepted(tmp_path: Path) -> None:
    assert _run_script(tmp_path, "3 passed in 1.0s\n", 0).returncode == 0


def test_a_skip_fails_the_group(tmp_path: Path) -> None:
    done = _run_script(tmp_path, "SKIPPED [1] x_test.py:3: needs postgres\n2 passed, 1 skipped in 1s\n", 0)
    assert done.returncode == 1 and "a test was skipped" in done.stderr


def test_a_group_that_collects_nothing_fails(tmp_path: Path) -> None:
    done = _run_script(tmp_path, "no tests ran in 0.1s\n", 5)
    assert done.returncode == 5 and "pytest exited 5" in done.stderr


def test_a_zero_exit_with_nothing_passing_fails(tmp_path: Path) -> None:
    done = _run_script(tmp_path, "1 deselected in 0.1s\n", 0)
    assert done.returncode == 1 and "no test passed" in done.stderr


def test_a_failing_test_keeps_its_exit_status(tmp_path: Path) -> None:
    assert _run_script(tmp_path, "1 failed, 2 passed\n", 1).returncode == 1


def test_every_importer_of_the_live_backend_helpers_is_in_the_inventory() -> None:
    importers = set()
    for path in (_ROOT / "autobot-backend").rglob("*.py"):
        if path.name == "test_helpers.py":
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if re.search(r"from tests\.test_helpers import[^\n]*(live_backend_url|get_test_backend_url)", text):
            importers.add(str(path.relative_to(_ROOT / "autobot-backend")))
    assert len(importers) == 18, f"the population (importers) changed: {sorted(importers)}"
    doc = _DOC.read_text(encoding="utf-8")
    assert [rel for rel in sorted(importers) if f"`{rel}`" not in doc] == []


def test_the_inventory_names_the_job_for_exactly_the_files_it_runs() -> None:
    """A row marked **runs** is in the live-backend command, and no file in the command is marked otherwise (#23563)."""
    doc = _DOC.read_text(encoding="utf-8")
    marked = {
        match.group(1)
        for line in doc.splitlines()
        if "**runs**" in line
        for match in [re.match(r"\| `([^`]+)`", line)]
        if match
    }
    assert marked == set(_LIVE_FILES)
    command = _run_commands()
    assert [rel for rel in marked if rel not in command] == []


def test_no_live_backend_test_is_left_unable_to_fail() -> None:
    """No importer returns a value from a test, prints a verdict instead of asserting, or skips on a refused connection."""
    for path in (_ROOT / "autobot-backend").rglob("*_test.py"):
        text = path.read_text(encoding="utf-8", errors="replace")
        if not re.search(r"from tests\.test_helpers import[^\n]*live_backend_url", text):
            continue
        assert 'skipTest(f"Backend not accessible' not in text, f"{path.name} skips on a refused connection"
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                returns = [n for n in ast.walk(node) if isinstance(n, ast.Return) and n.value is not None]
                assert not returns, f"{path.name}:{node.name} returns a value pytest discards"
