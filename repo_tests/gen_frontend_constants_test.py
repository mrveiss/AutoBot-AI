# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Python -> TypeScript constant mirrors are generated, current, and equal to the live Python objects (#22750).

``gen_frontend_constants.py`` replaced hand-copied constants (ports, permission vocabularies, default
categories, dashboard bounds, approval categories, the default SSH port) that parity tests held
equal. The drift gate (``gen_frontend_types.py --check``, run by the required generated-types gate)
catches a Python change that is not regenerated; the tests here are what is left of those parity
tests: they check the emitters read the right values (against the imported objects, not the AST the
emitter used) and that the gate really fails on a changed value.
"""

from __future__ import annotations

import importlib.util
import re
import shutil
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

from autobot_shared.category_defaults import CategoryDefaults
from autobot_shared.ssot_config import PermissionAction, PermissionMode, PortConfig
from autobot_shared.ssot_ssh import DEFAULT_SSH_PORT
from autobot_shared.ssot_tls import TLSConfig
from autobot_shared.tool_catalogue import ApprovalCategory
from services.permission_matcher import MatchResult

# What this guard reads, declared for scoping (#22586): the generated frontend trees and the backend sources the
# generator reads (#22805; `services/permission_matcher.py` for MATCH_RESULTS, #22750). A change to the shared
# Python sources or the generator is outside every subject root, so it selects every subject and this module runs.
SUBJECTS = ("backend", "frontend")

_ROOT = repo_root()
_FRONTEND = "autobot-frontend/src/types/_generated/ssotConstants.ts"
_SLM = "autobot-slm-frontend/src/types/_generated/ssotConstants.ts"
_SSH = "libs/autobot-ui/src/utils/sshPort.ts"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_SCRIPTS = _ROOT / "autobot-infrastructure" / "shared" / "scripts"
_GEN = _load("gen_frontend_constants", _SCRIPTS / "gen_frontend_constants.py")


def _object(text: str, name: str) -> dict[str, str]:
    body = re.search(rf"export const {name} = \{{\n(.*?)\n\}} as const", text, re.S)
    assert body, f"{name} not emitted"
    return dict(re.findall(r"^  (\w+): '?([^',]*)'?,$", body.group(1), re.M))


def _tuple(text: str, name: str) -> list[str]:
    body = re.search(rf"export const {name} = \[\n(.*?)\n\] as const", text, re.S)
    assert body, f"{name} not emitted"
    return re.findall(r"^  '([^']*)',$", body.group(1), re.M)


def test_every_committed_output_is_what_the_generator_emits():
    rendered = _GEN.render_outputs(_ROOT)
    assert set(rendered) == {_FRONTEND, _SLM, _SSH}
    for rel, text in rendered.items():
        assert (_ROOT / rel).read_text(encoding="utf-8") == text, f"{rel} is stale: run gen_frontend_types.py"


def test_the_gate_control_a_changed_python_value_changes_the_output(tmp_path):
    """Control: the same render over a copy whose Python value changed differs from the committed file."""
    sources = (
        _GEN.SSOT_CONFIG,
        _GEN.SSOT_TLS,
        _GEN.TOOL_CATALOGUE,
        _GEN.CATEGORY_DEFAULTS_SRC,
        _GEN.SSOT_SSH,
        _GEN.DASHBOARD_SCHEMA,
        _GEN.LLC_BUDGET,
        _GEN.PERMISSION_MATCHER,
    )
    for rel in sources:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(_ROOT / rel, tmp_path / rel)
    assert _GEN.render_outputs(tmp_path) == _GEN.render_outputs(_ROOT), "an unchanged copy must render identically"
    ssot = tmp_path / _GEN.SSOT_CONFIG
    ssot.write_text(ssot.read_text(encoding="utf-8").replace("default=8001,", "default=8002,", 1), encoding="utf-8")
    changed = _GEN.render_outputs(tmp_path)
    assert "backend: 8002," in changed[_FRONTEND]
    assert changed[_FRONTEND] != (_ROOT / _FRONTEND).read_text(encoding="utf-8")


def test_the_port_tables_equal_the_live_port_config():
    rendered = _GEN.render_outputs(_ROOT)
    for rel, names in ((_FRONTEND, _GEN.MIRRORED_PORTS), (_SLM, _GEN.SLM_PORTS)):
        ports = _object(rendered[rel], "SSOT_PORT_DEFAULTS")
        assert ports == {n: str(PortConfig.model_fields[n].default) for n in names}


def test_the_tls_port_table_equals_the_live_tls_config():
    ports = _object(_GEN.render_outputs(_ROOT)[_SLM], "SSOT_TLS_PORT_DEFAULTS")
    assert ports == {n: str(TLSConfig.model_fields[n].default) for n in _GEN.TLS_PORTS}


def test_the_vocabularies_equal_the_live_enums():
    front, slm = _GEN.render_outputs(_ROOT)[_FRONTEND], _GEN.render_outputs(_ROOT)[_SLM]
    assert _tuple(front, "PERMISSION_MODES") == [m.value for m in PermissionMode]
    assert _tuple(front, "PERMISSION_ACTIONS") == [a.value for a in PermissionAction]
    assert _tuple(front, "MATCH_RESULTS") == [m.value for m in MatchResult]
    assert _tuple(slm, "APPROVAL_CATEGORIES") == [c.value for c in ApprovalCategory]


def test_the_ui_default_category_is_the_backend_default_in_display_case():
    front = _GEN.render_outputs(_ROOT)[_FRONTEND]
    assert _object(front, "CATEGORY_DEFAULTS") == {
        "GENERAL": CategoryDefaults.GENERAL,
        "SEARCH_MODE_HYBRID": CategoryDefaults.SEARCH_MODE_HYBRID,
    }
    declared = re.search(r"^export const DEFAULT_FACT_CATEGORY = '([^']+)'$", front, re.M)
    assert declared and declared.group(1) == CategoryDefaults.GENERAL.capitalize()


def test_the_dashboard_limits_equal_the_schema_json():
    schema = _load("dashboard_schema", _ROOT / _GEN.DASHBOARD_SCHEMA).DashboardLayout.model_json_schema()
    defs = schema["$defs"]
    widget, board = defs["DashboardWidget"]["properties"], defs["Dashboard"]["properties"]
    expected = {
        "MAX_TEXT": board["name"]["maxLength"],
        "MAX_DASHBOARDS": schema["properties"]["dashboards"]["maxItems"],
        "MAX_WIDGETS": board["widgets"]["maxItems"],
        "REFRESH_INTERVAL_MAX": widget["refreshInterval"]["anyOf"][0]["maximum"],
        "HEIGHT_MIN": widget["height"]["minimum"],
        "HEIGHT_MAX": widget["height"]["maximum"],
    }
    assert widget["title"]["maxLength"] == expected["MAX_TEXT"]
    emitted = _object(_GEN.render_outputs(_ROOT)[_FRONTEND], "DASHBOARD_LIMITS")
    assert emitted == {k: str(v) for k, v in expected.items()}


def test_the_ssh_port_equals_the_python_default():
    assert f"export const DEFAULT_SSH_PORT = {DEFAULT_SSH_PORT}\n" in _GEN.render_outputs(_ROOT)[_SSH]


def test_an_emitter_refuses_what_it_cannot_read(tmp_path):
    (tmp_path / "autobot_shared").mkdir()
    (tmp_path / _GEN.SSOT_CONFIG).write_text("class PortConfig:\n    backend: int = 1\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        _GEN.emit_ports(tmp_path)


@pytest.mark.parametrize(
    "matcher",
    [
        "class MatchResult(Enum):\n    NOPE = PermissionAction.NOPE.value\n",  # an action the enum lacks
        "class SomethingElse:\n    pass\n",  # no MatchResult at all
    ],
)
def test_the_match_result_emitter_refuses_what_it_cannot_read(tmp_path, matcher):
    actions = 'class PermissionAction(str, Enum):\n    ALLOW = "allow"\n'
    for rel, text in ((_GEN.SSOT_CONFIG, actions), (_GEN.PERMISSION_MATCHER, matcher)):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    with pytest.raises(SystemExit):
        _GEN.emit_match_results(tmp_path)
