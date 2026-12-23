# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The RECORD of guard inputs the python-suite filter does not reach (#15713).

`python_filter_covers_its_guards_test.py` asks a fixed question: does
`.github/filters/python-paths.yml` run the Python suite for every non-Python
file a `repo_tests` guard reads? Where it does not, a change confined to that
file computes ``python != 'true'``, the required-context shim reports
``python-suite`` green, and the guard written to catch that change never runs.

The entries below are the measured status quo, not an approval of it. Each one
is a guard that can be bypassed by editing only its subject.

Draining an entry means widening the filter to cover it -- and that has a real
cost, which is why this is a record rather than a fix: covering the remaining
trees wholesale would run twelve shards on almost every pull request. The
trade is worth making per tree, deliberately, not in one sweep.

Editing rules:

* ``MAX_UNCOVERED_READS`` must EQUAL the measured count, and only ever goes
  DOWN. Equality rather than a bound: spare capacity under a ceiling is room
  for a new bypass to appear without anything failing
* an entry is removed when the filter covers it, never to silence a failure
"""

#: Measured on the sweep that added this guard: 178 guards parsed, 27 of their
#: inputs uncovered. The ansible tree is NOT here -- #15713 covered it in the
#: same change, because it had already broken `main` once (#15704) and
#: eighteen guards read it, which is the largest concentration in the repo.
UNCOVERED_READS: frozenset[str] = frozenset(
    {
        ".bandit",
        ".claude/hooks/block-dangerous-commands_test.sh",
        ".dockerignore",
        ".flake8",
        ".github/actions/setup-python-ci/action.yml",
        ".github/filters/code-quality-paths.yml",
        ".github/workflows/marker-tests.yml",
        ".github/workflows/ssot-coverage.yml",
        # #19548: replaces the parked-branch workflow's entry one-for-one (its
        # reader moved with it). Covering it means adding a filter line, and
        # python-paths.yml is held by open PRs #19432/#19456 (one file, one PR).
        ".github/workflows/sync-branches-with-main.yml",
        ".mcp/autobot-mcp-server.js",
        ".pre-commit-config.yaml",
        # #17329: hardcoded_values_scope_agreement_test.py passes these three as
        # PARAMETERS to hv_path_in_scan_dirs, a pure string predicate -- it never
        # opens them, and its verdict cannot change when their content does.
        # Covering them would run twelve shards on every frontend config or
        # component edit, which is the trade the CLAUDE.md entry below refuses.
        "autobot-frontend/vitest.config.ts",
        "autobot-slm-frontend/vitest.config.ts",
        # #17129: doc_index_worktree_contamination_16934_test.py's "CLAUDE.md" is a
        # literal it writes inside a synthetic tmp_path repo fixture, never a read of
        # the real root-level file -- covering the real path in the filter would run
        # twelve shards on every CLAUDE.md edit for a guard that does not depend on
        # its content. Recorded, not covered, per this file's own trade-off rule.
        "CLAUDE.md",
        # #18653: uninstall_covers_role_components_18653_test.py composes `Path(tmp) / "autobot"`
        # -- a synthetic /opt/autobot inside a tmp dir, never a read of a repo tree.
        "autobot",
        "docs/audit/python_314_consistency.md",
        "docs/developer/CLAUDE_GIT.md",
        "docs/developer/THREAT_MODEL.md",
        "docs/developer/WSL2_NETWORKING.md",
        "docs/development/MCP_DEBUG_SCENARIOS.md",
        "docs/runbooks/ROTATE_SSH_KEYS.md",
        # #17133: "README.md" is a literal pre_push_no_open_pr_cap_19397_test.py
        # writes inside its own synthetic tmp_path repo fixture (_seed_repo),
        # never a read of the real root-level file -- same shape as the
        # CLAUDE.md entry above (#17129).
        "README.md",
        # #17133: secrets_baseline_reasons.py's SPECIFIC_REASONS dict carries
        # this path as a (filename, type, hash) key, never opens the file --
        # the guard works off the baseline's stored hash, not this doc's
        # live content, so covering it would run twelve shards on every
        # unrelated edit to this doc for a guard that does not depend on it.
        "docs/developer/GITHUB_FILING_CREDENTIAL_ROTATION.md",
    }
)

#: RAISED 27 -> 39 by #15900, and that is a denominator correction, not a
#: licence. 27 was measured by a detector that could not see composed reads
#: unless the module named its root `_REPO_ROOT` -- 87 of 133 guards name it
#: something else. The bypasses below were always there; nothing about the tree
#: changed. Distinguish the two cases whenever this number moves up: correcting
#: an instrument that was under-counting is not the same act as accepting a new
#: bypass, and only the second is what "only ever goes DOWN" forbids.
#:
#: LOWERED 39 -> 38 by #16237: the filter now covers the ratchet base guard's
#: workflow, because `workflow_rc_capture_test.py` runs its audit step on a
#: planted failing path and has to run whenever that step changes.
#:
#: RAISED 38 -> 39 by #17129: `CLAUDE.md` above is a new bypass (a guard's
#: tmp_path fixture literal, not a real-file dependency), not a denominator
#: correction -- the same run's other new find,
#: `.github/workflows/auto-fix-generated-types.yml`, was covered in the filter
#: instead and so is not counted here.
#:
#: RAISED 39 -> 41 by #17133: `README.md` (a synthetic tmp_path fixture
#: literal, same shape as the CLAUDE.md entry) and
#: `docs/developer/GITHUB_FILING_CREDENTIAL_ROTATION.md` (a baseline-reasons
#: dict key, never opened) above are both new bypasses, not a denominator
#: correction.
#:
#: RAISED 42 -> 45 by #17329: the three frontend paths above are new bypasses,
#: not a denominator correction. hardcoded_values_scope_agreement_test.py names
#: them as PARAMETERS to a string predicate, never opening them, so covering
#: them in the filter would run twelve shards on every frontend config edit for
#: a guard that cannot depend on their content. The same run's fourth find,
#: `.github/filters/frontend-paths.yml`, IS a real read -- the mirror guard
#: parses it -- so it was covered in the filter instead and is not counted here.
#:
#: RAISED 41 -> 42 by #17020: `autobot-frontend/src/components/terminal/
#: SSHTerminal.vue` above is a new bypass -- frontend_ws_client_route_pin_17020_test.py
#: reads it by concrete literal path to pin its WebSocket URL against the real
#: backend route, and `autobot-frontend/src/components/` is outside the python
#: filter's trees. A new bypass, not a denominator correction.
#: RE-DERIVED at 45 by #17798, unchanged on purpose and measured, not assumed:
#: the sweep now also reads the python-gated ci.yml jobs. That population found
#: 3 uncovered reads -- `pytest.ini` and `requirements-ci.txt` (already recorded
#: above via guards) and `requirements-ci-test.txt` (new) -- and would also have
#: found `.test_durations_slm`, which the guard-source detectors could not see
#: (bare name, no slash; #17632). The same change covers the last two in the
#: filter, so the count is 45 both before and after. Dropping either filter line
#: makes it 46 and fails the equality.
# 45 -> 39: #17885 added 'autobot-frontend/src/**' and
# 'autobot-slm-frontend/src/**' to the filter for the frontend ratchet's 184
# literal reads, which covered six entries recorded here as uncovered.
#: RAISED 39 -> 40 by #18653: `autobot` above is a tmp_path fixture segment of the
#: uninstall guard (a fake /opt/autobot tree), a new bypass and not a real read.
#: LOWERED 40 -> 39 by the train-81 CodeRabbit round: the filter now covers
#: `docker/generate-secrets.sh`, which two guards really read (#17500, #18729).
#: LOWERED 34 -> 32 by #21325 (the filter now covers the setup-python-suite action and hardened-smoke-test.yml).
#: LOWERED 39 -> 38 by #19523: the filter now covers `.github/dependabot.yml`, which the
#: dependabot coverage guards read; deleting a block's directory touches no .py file.
#: LOWERED 32 -> 31 by #21359: the filter now covers `pytest.ini`, which guards read.
#: LOWERED 31 -> 30 by #18060: the filter now covers `constraints/shared.txt`, which several guards read.
#: LOWERED 30 -> 27 by #18208: the three workflows `code-quality-required-context.yml`, `code-quality.yml` and
#: `frontend-test.yml` no longer exist (their gates are `_gate-*.yml` bodies the filter now names), so no guard
#: reads them.
#: LOWERED 27 -> 26 by #22745: the SLM `openapi.json` is no longer committed (gitignored) and no guard reads it.
#: LOWERED 26 -> 24 by #19368: the filter now covers `docker/**/*.sh`, so `docker/secrets-init.sh` and
#: `docker/with-secrets.sh` are covered rather than recorded.
#: LOWERED 24 -> 23 by #23520: `autobot-frontend/scripts/check-ts-delta.sh` is retired (vue-tsc has one gate at 0), and
#: with it the only guard that read it.
MAX_UNCOVERED_READS = 23

#: A deliberate raise of ``MAX_UNCOVERED_READS`` is recorded here, as
#: ``(value, "#issue")``. #17650's criterion is that raising is **justified**, not
#: that it is forbidden: the direction check in
#: ``python_filter_covers_its_guards_test.py`` permits MAX to exceed the base only
#: when this names exactly the current value and cites an issue. So a raise costs one
#: line of reviewable diff plus a filed reason, and can never be silence.
#:
#: It is checked in both directions, like every other baseline on this page: a record
#: that no longer matches MAX fails as stale, so lowering MAX later cannot leave a
#: standing permission behind it.
ACKNOWLEDGED_RAISE: tuple[int, str] | None = None
