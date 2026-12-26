# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23479: the co-located smoke reads the WebSocket upgrade status itself, and a control proves it can tell."""

from __future__ import annotations

import re

import yaml
from repo_tests._paths import repo_root

_LIB = repo_root() / ".github" / "smoke" / "lib.sh"
_WF = repo_root() / ".github" / "workflows" / "co-located-smoke.yml"
_STEP = "(a) nginx /slm prefix routing — WebSocket handshake (#9967 class)"


def _ws_step() -> str:
    jobs = yaml.safe_load(_WF.read_text(encoding="utf-8"))["jobs"]
    steps = [s for job in jobs.values() for s in job.get("steps", []) if s.get("name") == _STEP]
    assert len(steps) == 1, "the WS handshake step exists once"
    return steps[0]["run"]


def _helper() -> str:
    text = _LIB.read_text(encoding="utf-8")
    match = re.search(r"^ws_upgrade_status\(\) \{\n(.*?)^\}", text, re.MULTILINE | re.DOTALL)
    assert match, "lib.sh defines ws_upgrade_status"
    return match.group(1)


def test_the_helper_reads_the_status_code_with_curl_bounded_by_the_smoke_timeout():
    body = _helper()
    # wget writes no status line for a 101 (the #23479 failure), curl's %{http_code} does.
    assert "compose_exec autobot-slm curl" in body and "-w '%{http_code}'" in body  # bounded (#23391)
    assert '--max-time "$SMOKE_HTTP_TIMEOUT_S"' in body, "the probe can never hang a job (#23391)"
    assert "wget" not in body and '"http://autobot-frontend$1"' in body


def test_the_step_decides_on_101_and_never_reads_a_first_output_line():
    run = _ws_step()
    assert "fe_http" not in run and "head -n 1" not in run, "the first output line can be a close frame"
    assert "code=$(ws_upgrade_status /slm/api/ws/events)" in run
    assert '[ "$code" != "101" ]' in run


def test_a_control_that_reads_as_an_upgrade_or_as_nothing_fails_the_step():
    run = _ws_step()
    control = run.index("control=$(ws_upgrade_status /__smoke_ws_control__)")
    assert control < run.index("code=$(ws_upgrade_status /slm/api/ws/events)"), "the control runs first"
    for bad in ('[ -z "$control" ]', '[ "$control" = "000" ]', '[ "$control" = "101" ]'):
        assert bad in run, bad


def test_the_probe_dependencies_hold():
    # curl in the SLM runtime image, a catch-all server on :80 in the frontend nginx, the WS location it tests.
    slm = (repo_root() / "docker" / "slm" / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^\s+curl git openssh-client", slm, re.MULTILINE), "the SLM runtime stage installs curl"
    nginx = (repo_root() / "docker" / "nginx" / "nginx.conf").read_text(encoding="utf-8")
    assert re.search(r"listen 80;\s*\n\s*server_name _;", nginx)
    locations = (repo_root() / "docker" / "nginx" / "nginx-slm-locations.conf").read_text(encoding="utf-8")
    assert "location /slm/api/ws/ {" in locations
