# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22910: a `${{ ... }}` runs-on routes to the self-hosted pool only when it evaluates so.

ci.yml sends trusted shards there only while HEAVY_RUNNER is on, so the watchdog must not
attribute a job-less ci.yml run to the pool by its workflow file; the jobs' labels decide.
"""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _watchdog():
    path = ROOT / "pipeline-scripts" / "ci_dispatch_watchdog.py"
    spec = importlib.util.spec_from_file_location("ci_dispatch_watchdog_route", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_conditional_runs_on_expression_is_not_a_declaration() -> None:
    route = "${{ x == 'true' && fromJSON('[\"self-hosted\",\"autobot-heavy\"]') || 'ubuntu-latest' }}"
    assert _watchdog().declares_self_hosted(f"jobs:\n  shard:\n    runs-on: {route}\n") is False


def test_a_literal_self_hosted_pin_is_still_a_declaration() -> None:
    assert _watchdog().declares_self_hosted("jobs:\n  build:\n    runs-on: [self-hosted, Linux]\n") is True


def test_a_flow_list_mixing_a_pin_and_an_expression_keeps_the_pin() -> None:
    assert _watchdog().declares_self_hosted("jobs:\n  b:\n    runs-on: [self-hosted, ${{ x }}]\n") is True
