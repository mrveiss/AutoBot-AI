# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The pip-audit gate step runs an OSV pass and hands it to the gate (#23596)."""

from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "_gate-security.yml"


def _step() -> str:
    text = WORKFLOW.read_text(encoding="utf-8")
    start = text.index("- name: Python Dependency Audit")
    return text[start : text.index("\n    - name:", start + 1)]


def test_osv_pass_runs_against_the_project_interpreter():
    step = _step()
    assert "-s osv --format=json --output=python-audit-osv.json" in step
    osv_line = step.index("python-audit-osv.json ")
    assert "PIPAPI_PYTHON_LOCATION" in step[osv_line - 200 : osv_line]


def test_gate_receives_the_osv_report():
    assert "--osv-report python-audit-osv.json" in _step()


def test_installed_versions_are_written_by_the_project_interpreter_and_passed_to_the_gate():
    step = _step()
    assert 'PYTHONPATH=. "$PROJECT_PYTHON" pipeline-scripts/pip_audit_osv.py python-installed-versions.json' in step
    assert "--installed-versions python-installed-versions.json" in step
