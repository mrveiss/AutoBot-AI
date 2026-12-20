# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Hand-rolled git spawns still outside `run_git` / `start_git`, per file (#16218).

Frozen from `_hand_rolled_git_detect.count_git_spawns` over tracked non-test `.py` files on 2026-12-14
(33 files, 47 spawns after the 2026-12-17 re-measure; `autobot_shared/git_probe.py` is the canonical home
and is not counted). The table may only SHRINK: `hand_rolled_git_call_16218_test.py` fails on a file over
its count, on a file not listed, and on an entry that no longer matches (migrate the call, then delete or
lower the line).
Boundary: production Python only -- test files are the `check_git_write_env_scrubbed` gate's job (#15246).
"""

from __future__ import annotations

BASELINE: dict[str, int] = {
    "autobot-backend/agents/ac_criteria.py": 2,
    "autobot-backend/api/codebase_analytics/endpoints/sources.py": 3,
    "autobot-backend/api/sandbox_files.py": 1,
    "autobot-backend/code_analysis/src/ownership_analyzer.py": 1,
    "autobot-backend/llc/services/workspace_disposal.py": 1,
    "autobot-backend/skills/external_importer.py": 2,
    "autobot-backend/skills/sync/git_sync.py": 1,
    "autobot-backend/testkit/data_tree_isolation.py": 1,
    "autobot-infrastructure/shared/scripts/deployment_rollback.py": 3,
    "autobot-infrastructure/shared/scripts/optimize_agents.py": 1,
    "autobot-slm-backend/ansible/tests/check_ssh_key_path_defined.py": 1,
    "autobot_shared/claude_config.py": 1,
    "autobot_shared/isolated_git.py": 1,
    "autobot_shared/paths.py": 2,
    "autobot_shared/symbol_forks.py": 1,
    "pipeline-scripts/guard_subjects_report.py": 1,
    "pipeline-scripts/targeted_tests.py": 1,
    "repo_tests/_guard_import.py": 1,
    "repo_tests/_ratchet_base.py": 3,
    "repo_tests/_reach_base.py": 1,
    "repo_tests/fixture_fixed_path_teardown_guard.py": 1,
    "repo_tests/unprefixed_placeholder_scan.py": 1,
    "scripts/ci/build_wiki.py": 2,
    "scripts/migrate_tests.py": 2,
    "scripts/repin_reach_floors.py": 2,
    "scripts/scope_box_artefact_drift.py": 1,
    "tools/git-hooks/added_js_deps.py": 1,
    "tools/lint/_file_size_guard.py": 1,
    "tools/lint/_scan_helpers.py": 2,
    "tools/lint/check_ci_system_package_provisioning.py": 1,
    "tools/lint/check_network_refusal.py": 1,
    "tools/lint/check_role_facts_single_source.py": 1,
    "tools/remote_test_node/run.py": 2,
}
