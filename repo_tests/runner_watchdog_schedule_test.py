# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#15309 — exercises the exact functions ``code-quality`` calls
(``tools/lint/check_runner_watchdog_schedule.py --audit``) rather than
paraphrasing the rule. See that module's docstring for what it checks and why.
"""

from __future__ import annotations

import datetime
import importlib.util
import textwrap

import pytest
from repo_tests._paths import repo_root

REPO_ROOT = repo_root()
_CHECKER = REPO_ROOT / "tools" / "lint" / "check_runner_watchdog_schedule.py"


def _load_checker():
    spec = importlib.util.spec_from_file_location("check_runner_watchdog_schedule", _CHECKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


checker = _load_checker()


# --------------------------------------------------------------------------
# The real, tracked inventory + templates must pass today
# --------------------------------------------------------------------------


def test_real_inventory_and_templates_pass_clean():
    reached, problems = checker.audit()
    assert problems == []
    assert reached >= checker.INVENTORY_FLOOR


def test_real_inventory_lists_the_live_runners_not_retired_ones():
    data = checker.load_inventory()
    names = {entry["name"] for entry in data["runners"]}
    # Names come from `gh api .../actions/runners --jq '.runners[].name'` (#23075); the
    # runner-watchdog.sh divergence check keeps the file honest on the hosts. The retired
    # Little-Slave runners must not be pinned here again.
    assert {"pavadonis-1", "sidepiece-1"} <= names
    assert not {"Little-Slave", "Second-Little-Slave"} & names


# --------------------------------------------------------------------------
# Reach floor: an emptied inventory must fail, not pass having asserted nothing
# --------------------------------------------------------------------------


def test_empty_runner_list_fails_the_reach_floor(tmp_path):
    inventory = tmp_path / "inv.yaml"
    inventory.write_text("runners: []\nmax_verified_age_days: 120\n", encoding="utf-8")

    reached, problems = checker.audit(inventory_path=inventory)

    assert reached == 0
    assert any("floor" in p for p in problems)


def test_missing_inventory_file_fails_rather_than_reads_as_zero_runners(tmp_path):
    missing = tmp_path / "does-not-exist.yaml"

    reached, problems = checker.audit(inventory_path=missing)

    assert reached == 0
    assert problems  # a missing SSOT is a failure, not "nothing to check"


def test_missing_systemd_templates_fail(tmp_path):
    reached, problems = checker.audit(
        service_template=tmp_path / "missing.service",
        timer_template=tmp_path / "missing.timer",
    )
    joined = "\n".join(problems)
    assert "missing.service" in joined
    assert "missing.timer" in joined


# --------------------------------------------------------------------------
# Service-name / runner-name drift (#15309 fault #2's exact shape)
# --------------------------------------------------------------------------


def test_service_name_naming_a_different_runner_than_the_entry_fails(tmp_path):
    inventory = tmp_path / "inv.yaml"
    inventory.write_text(
        textwrap.dedent("""
            max_verified_age_days: 120
            runners:
              - name: Little-Slave
                service: actions.runner.mrveiss-AutoBot-AI.MV-Stealth-VM.service
                verified: "2026-08-29"
            """),
        encoding="utf-8",
    )

    reached, problems = checker.audit(inventory_path=inventory, today=datetime.date(2026, 8, 30))

    assert reached == 1
    assert any("MV-Stealth-VM" in p and "Little-Slave" in p for p in problems)


def test_service_name_not_matching_the_installer_convention_fails(tmp_path):
    inventory = tmp_path / "inv.yaml"
    inventory.write_text(
        textwrap.dedent("""
            max_verified_age_days: 120
            runners:
              - name: Little-Slave
                service: not-a-systemd-unit-name
                verified: "2026-08-29"
            """),
        encoding="utf-8",
    )

    reached, problems = checker.audit(inventory_path=inventory, today=datetime.date(2026, 8, 30))

    assert any("does not match" in p for p in problems)


# --------------------------------------------------------------------------
# Staleness floor: an unrenewed verification date must fail
# --------------------------------------------------------------------------


def test_stale_verified_date_fails(tmp_path):
    inventory = tmp_path / "inv.yaml"
    inventory.write_text(
        textwrap.dedent("""
            max_verified_age_days: 30
            runners:
              - name: Little-Slave
                service: actions.runner.mrveiss-AutoBot-AI.Little-Slave.service
                verified: "2020-01-01"
            """),
        encoding="utf-8",
    )

    reached, problems = checker.audit(inventory_path=inventory, today=datetime.date(2026, 8, 30))

    assert any("days old" in p for p in problems)


def test_verified_date_within_the_floor_passes(tmp_path):
    inventory = tmp_path / "inv.yaml"
    inventory.write_text(
        textwrap.dedent("""
            max_verified_age_days: 30
            runners:
              - name: Little-Slave
                service: actions.runner.mrveiss-AutoBot-AI.Little-Slave.service
                verified: "2026-08-15"
            """),
        encoding="utf-8",
    )

    reached, problems = checker.audit(inventory_path=inventory, today=datetime.date(2026, 8, 30))

    assert problems == []
    assert reached == 1


def test_duplicate_runner_names_fail(tmp_path):
    inventory = tmp_path / "inv.yaml"
    inventory.write_text(
        textwrap.dedent("""
            max_verified_age_days: 120
            runners:
              - name: Little-Slave
                service: actions.runner.mrveiss-AutoBot-AI.Little-Slave.service
                verified: "2026-08-29"
              - name: Little-Slave
                service: actions.runner.mrveiss-AutoBot-AI.Little-Slave.service
                verified: "2026-08-29"
            """),
        encoding="utf-8",
    )
    reached, problems = checker.audit(inventory_path=inventory, today=datetime.date(2026, 8, 30))
    assert any("duplicate" in p for p in problems)


# --------------------------------------------------------------------------
# Routed labels (#23650): a route to a label no inventory runner declares is red
# --------------------------------------------------------------------------


def _github_tree(tmp_path, workflow: str, action: str = ""):
    (tmp_path / "workflows").mkdir()
    (tmp_path / "workflows" / "w.yml").write_text(textwrap.dedent(workflow), encoding="utf-8")
    if action:
        (tmp_path / "actions" / "a").mkdir(parents=True)
        (tmp_path / "actions" / "a" / "action.yml").write_text(textwrap.dedent(action), encoding="utf-8")
    inventory = tmp_path / "inv.yaml"
    inventory.write_text("runners:\n  - name: r\n    labels: [self-hosted, autobot-heavy]\n", encoding="utf-8")
    return inventory


def test_the_real_routes_name_only_declared_labels():
    labels, problems = checker.audit_routes()
    assert problems == []
    assert labels >= 3  # self-hosted, autobot-heavy, autobot-light: the scan reached the real routes


@pytest.mark.parametrize(
    "job",
    [
        "runs-on: [self-hosted, autobot-gone]",
        "runs-on: autobot-gone",
        "runs-on: {labels: [autobot-gone]}",
        """runs-on: ${{ fromJSON('["self-hosted","autobot-gone"]') }}""",
        """steps: [{run: 'route="\\"runner\\":[\\"self-hosted\\",\\"autobot-gone\\"]"'}]""",
        # An expression, a matrix value and a runner input, none naming self-hosted (#23650 review).
        """runs-on: ${{ github.x && 'autobot-gone' || 'ubuntu-latest' }}""",
        """runs-on: ${{ fromJSON('"autobot-gone"') }}""",
        "strategy: {matrix: {runner: [autobot-gone]}}\n    runs-on: ${{ matrix.runner }}",
        "strategy: {matrix: {include: [{runner: autobot-gone}]}}\n    runs-on: ${{ matrix.runner || 'ubuntu-latest' }}",
        # A nested matrix reference, from a key's list, from an include row, by index, and as a runs-on object.
        "strategy: {matrix: {target: [{runner: autobot-gone}]}}\n    runs-on: ${{ matrix.target.runner }}",
        "strategy: {matrix: {include: [{target: {runner: autobot-gone}}]}}\n    runs-on: ${{ matrix.target.runner }}",
        "strategy: {matrix: {target: [{runner: autobot-gone}]}}\n    runs-on: ${{ matrix['target']['runner'] }}",
        "strategy: {matrix: {target: [{labels: [autobot-gone]}]}}\n    runs-on: ${{ matrix.target }}",
        # GitHub reads context and property names case-insensitively.
        "strategy: {matrix: {target: [{runner: autobot-gone}]}}\n    runs-on: ${{ matrix.Target.runner }}",
        "strategy: {matrix: {Target: [{runner: autobot-gone}]}}\n    runs-on: ${{ Matrix['target'].Runner }}",
        # A key that an expression builds, met before the end of the reference.
        """strategy: {matrix: {target: ["${{ fromJSON(github.x && '{\\"runner\\":\\"autobot-gone\\"}' || '{}') }}"]}}
    runs-on: ${{ matrix.target.runner }}""",
        """uses: ./.github/workflows/w.yml\n    with: {runner: '"autobot-gone"'}""",
        "steps: [{uses: ./.github/actions/a, with: {gate_runner: autobot-gone}}]",
    ],
)
def test_a_route_to_an_undeclared_label_goes_red(tmp_path, job):
    inventory = _github_tree(tmp_path, f"jobs:\n  j:\n    {job}\n")

    _, problems = checker.audit_routes(inventory, tmp_path)

    assert len(problems) == 1 and "'autobot-gone'" in problems[0]


@pytest.mark.parametrize(
    "reference",
    [
        "matrix.target[0].runner",
        "matrix[format('{0}', 'target')].runner",
        "matrix.target.*.runner",
        # The bare context, passed to a function or compared whole.
        "fromJSON(toJSON(matrix)).runner",
        "fromJSON(Matrix)",
        "matrix == 'x' && 'a' || 'b'",
    ],
)
def test_a_matrix_reference_the_scan_cannot_resolve_goes_red_naming_the_job(tmp_path, reference):
    job = f"strategy: {{matrix: {{target: [[{{runner: autobot-gone}}]]}}}}\n    runs-on: ${{{{ {reference} }}}}"
    inventory = _github_tree(tmp_path, f"jobs:\n  j:\n    {job}\n")

    _, problems = checker.audit_routes(inventory, tmp_path)

    assert "w.yml: job 'j'" in problems[0]


@pytest.mark.parametrize(
    "expression",
    [
        "'my-host'",
        "github.x && 'my-host' || 'ubuntu-latest'",
        "vars.X || 'my-host'",
        "(github.x == 'push' && 'my-host') || 'ubuntu-latest'",
        "!(github.x) && 'my-host' || 'ubuntu-latest'",
    ],
)
def test_an_unprefixed_label_in_an_expression_value_position_goes_red(tmp_path, expression):
    inventory = _github_tree(tmp_path, f'jobs:\n  j:\n    runs-on: "${{{{ {expression} }}}}"\n')

    _, problems = checker.audit_routes(inventory, tmp_path)

    assert len(problems) == 1 and "'my-host'" in problems[0]


def test_comparison_operands_and_function_arguments_are_not_read_as_labels(tmp_path):
    expression = (
        "(github.event_name == 'push' || 'release' != github.ref) && contains(github.ref, 'stack') "
        "&& startsWith(format('{0}', 'main'), 'ma') && github.event['number'] "
        # Parenthesised comparison operands, on either side and nested.
        "&& github.ref_name == ('main') && (github.x && 'foo') == 'bar' && ((github.x || 'baz')) != github.y "
        "&& github.x != ((github.y && 'qux')) && 'autobot-heavy' || 'ubuntu-latest'"
    )
    inventory = _github_tree(tmp_path, f'jobs:\n  j:\n    runs-on: "${{{{ {expression} }}}}"\n')

    labels, problems = checker.audit_routes(inventory, tmp_path)

    assert problems == [] and labels == 1  # autobot-heavy alone


def test_a_runner_input_default_or_option_naming_an_undeclared_label_goes_red(tmp_path):
    workflow = """\
        on:
          workflow_call:
            inputs:
              runner: {type: string, default: '"autobot-gone"'}
          workflow_dispatch:
            inputs:
              gate_runner: {type: choice, options: [ubuntu-latest, autobot-also-gone]}
        jobs:
          j:
            runs-on: ${{ fromJSON(inputs.runner) }}
        """
    inventory = _github_tree(tmp_path, workflow)

    _, problems = checker.audit_routes(inventory, tmp_path)

    assert [problem.split("'")[1] for problem in problems] == ["autobot-also-gone", "autobot-gone"]


def test_autobot_names_outside_a_route_are_not_read_as_labels(tmp_path):
    # A component matrix key runs-on does not read, a path input, a quoted name in a script and an expression
    # item of a runs-on list are not labels; only the matrix key runs-on reads and the runner input are.
    workflow = """\
        jobs:
          j:
            strategy: {matrix: {component: [autobot-backend], runner: [autobot-heavy]}}
            runs-on: [self-hosted, "${{ matrix.runner }}"]
            steps:
              - uses: ./.github/actions/a
                with: {path: autobot-backend, runner: '["self-hosted","autobot-heavy"]'}
              - run: cd "autobot-backend" && echo "${{ github.event_name == 'push' }}"
        """
    inventory = _github_tree(tmp_path, workflow)

    labels, problems = checker.audit_routes(inventory, tmp_path)

    assert problems == [] and labels == 2  # self-hosted and autobot-heavy


#: Labels GitHub's runner applies to every self-hosted runner: not this repo's naming.
_GITHUB_DEFAULT_LABELS = {"self-hosted", "Linux", "Windows", "macOS", "X64", "ARM", "ARM64"}


def test_every_custom_inventory_label_carries_the_prefix_the_route_scan_reads():
    # Outside a literal runs-on the scan knows a label only by CUSTOM_LABEL_PREFIX, so a custom label without it
    # would be unread there: declaring one must move that boundary on purpose (RATCHET_BASELINES.md rule 2).
    labels = {label for entry in checker.load_inventory()["runners"] for label in entry.get("labels") or []}
    custom = labels - _GITHUB_DEFAULT_LABELS

    assert custom, "no custom label in the inventory: the prefix check asserted nothing"
    assert all(label.startswith(checker.CUSTOM_LABEL_PREFIX) for label in custom), sorted(custom)


def test_a_composite_action_route_is_read_and_hosted_labels_are_ignored(tmp_path):
    action = """\
        runs:
          steps:
            - run: echo 'runner=["self-hosted","autobot-gone"]'
        """
    inventory = _github_tree(tmp_path, "jobs:\n  j:\n    runs-on: ubuntu-24.04\n", action)

    labels, problems = checker.audit_routes(inventory, tmp_path)

    assert labels == 2 and len(problems) == 1 and "action.yml" in problems[0]


def test_a_scan_that_finds_no_route_fails(tmp_path):
    inventory = _github_tree(tmp_path, "jobs:\n  j:\n    runs-on: ubuntu-latest\n")

    _, problems = checker.audit_routes(inventory, tmp_path)

    assert any("asserted nothing" in p for p in problems)
