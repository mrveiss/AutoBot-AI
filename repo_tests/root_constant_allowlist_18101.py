# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Frozen allow-list of module-level constants that still count a root off their file depth (#18101 AC2).

Each key is `<repo path>::<constant name>`; the value is why `autobot_shared.paths.project_root()` cannot
replace it there. The list may only SHRINK: a new match fails `root_constant_single_source_18101_test`, an
entry that stops matching fails it until the line is deleted, and a base-compare refuses growth.

What was converted instead (no longer here): data_storage, mcp_bridge_scan, documentation_watcher,
reembed_consumer, template_loader, hot_reload_manager, main, logging_standardizer, list_untranslated,
migrate_tests, pki/cli, rag_benchmarks, the three code_analysis analyzers, code_graph/identity, and
plugin_paths (#18101). What remains is a script that has to know a root BEFORE autobot_shared can be
imported, or a file that runs where it cannot be.
"""

from __future__ import annotations

_BOOTSTRAP = (
    "BOOTSTRAP: this constant is the path its own sys.path setup inserts so autobot_shared becomes importable; "
    "project_root() needs that import first"
)
_BARE = (
    "BARE-SCRIPT: standalone script run as `python <path>` that never imports autobot_shared; sys.path[0] is its own "
    "directory, so the file's own depth is its only anchor (#11761)"
)

ALLOWLIST: dict[str, str] = {
    "autobot-backend/api/codebase_analytics/indexing_worker.py::_BACKEND_ROOT": _BOOTSTRAP,
    "autobot-backend/api/codebase_analytics/indexing_worker.py::_SHARED_ROOT": _BOOTSTRAP,
    "autobot-backend/benchmarks/benchmark_belief_state.py::_repo_root": _BOOTSTRAP,
    "autobot-backend/code_analysis/auto-tools/_bootstrap.py::BACKEND_ROOT": _BOOTSTRAP,
    "autobot-backend/code_analysis/auto-tools/_bootstrap.py::REPO_ROOT": _BOOTSTRAP,
    "autobot-backend/constants/network_constants.py::_root": (
        "CIRCULAR-IMPORT: loads autobot_shared.network_constants straight from its file to bypass "
        "autobot_shared/__init__ and its circular import chain, so project_root() is not importable here"
    ),
    "autobot-backend/intelligence/demos/run_intelligent_agent.py::_BACKEND": _BOOTSTRAP,
    "autobot-backend/intelligence/demos/run_intelligent_agent.py::_REPO_ROOT": _BOOTSTRAP,
    "autobot-backend/intelligence/demos/run_streaming_executor.py::_BACKEND": _BOOTSTRAP,
    "autobot-backend/intelligence/demos/run_streaming_executor.py::_REPO_ROOT": _BOOTSTRAP,
    "autobot-slm-backend/ansible/inventory/dynamic/generate_inventory.py::_ROOT": (
        "ANSIBLE-INTERPRETER: runs under Ansible's own interpreter without autobot_shared (#1086)"
    ),
    "autobot-slm-backend/scripts/dump_openapi.py::_BACKEND_ROOT": _BOOTSTRAP,
    "autobot-slm-backend/scripts/dump_openapi.py::_REPO_ROOT": _BOOTSTRAP,
    "autobot_shared/python_floor.py::_REPO_ROOT": (
        "FLOOR-CHECK: runs first from autobot_shared/__init__ and must work on an interpreter too old to "
        "import autobot_shared.paths (#20903)"
    ),
    "pipeline-scripts/audit_unwired_trackers.py::REPO_ROOT": _BOOTSTRAP,
    "pipeline-scripts/check_env_var_registry.py::REPO_ROOT": _BOOTSTRAP,
    "pipeline-scripts/check_gating_precommit_hooks.py::_REPO_ROOT": _BARE,
    "pipeline-scripts/check_i18n_plural_third_arg.py::_REPO_ROOT": _BARE,
    "pipeline-scripts/generate_env_docs.py::REPO_ROOT": _BOOTSTRAP,
    "pipeline-scripts/issue_api.py::UPSERT_PATH": _BARE,
    "pipeline-scripts/pytest_root_collection_floor.py::REPO_ROOT": _BARE,
    "pipeline-scripts/scheduled_failure_report.py::REPO_ROOT": _BOOTSTRAP,
    "scripts/audit_api_wiring.py::REPO_ROOT": _BOOTSTRAP,
    "scripts/benchmark_decision_backends.py::_REPO_ROOT": _BARE,
    "scripts/check_nosec_format.py::REPO_ROOT": _BOOTSTRAP,
    "scripts/check_openapi_absolute_defaults.py::REPO_ROOT": _BARE,
    "scripts/check_script_exec_bits.py::REPO_ROOT": _BOOTSTRAP,
    "scripts/check_token_contrast.py::REPO_ROOT": _BARE,
    "scripts/ci/build_wiki.py::ROOT": _BOOTSTRAP,
    "scripts/ci/install_oneliner.py::ROOT": _BARE,
    "scripts/compile_changelog.py::REPO_ROOT": _BOOTSTRAP,
    "scripts/finalize_changelog.py::REPO_ROOT": _BARE,
    "scripts/migrate_ceo_chat_to_sessions.py::_BACKEND": _BOOTSTRAP,
    "scripts/migrate_connector_credentials.py::_BACKEND": _BOOTSTRAP,
    "scripts/migrate_tests.py::_REPO_ROOT": _BOOTSTRAP,
    "scripts/prune_locale_english_copies.py::LOCALES": _BARE,
    "scripts/repair_kb_vector_index.py::REPO_ROOT": _BOOTSTRAP,
    "scripts/repin_reach_floors.py::_ROOT": _BOOTSTRAP,
    "scripts/translate_locales.py::LOCALES_DIR": _BARE,
    "scripts/validate_workflow_plans.py::REPO_ROOT": _BARE,
    "tools/index_documentation.py::REPO_ROOT": _BOOTSTRAP,
    "tools/lint/canonical_check.py::_REPO_ROOT": _BOOTSTRAP,
    "tools/lint/canonical_check_infra.py::_REPO_ROOT": _BOOTSTRAP,
    "tools/lint/check_canonical_role_names.py::REPO_ROOT": _BARE,
    "tools/lint/check_ci_system_package_provisioning.py::_TESTFILE_NAMES_PATH": _BARE,
    "tools/lint/check_git_safe_directory.py::REPO_ROOT": _BARE,
    "tools/lint/check_group_vars_no_shadow.py::REPO": _BARE,
    "tools/lint/check_mcp_tool_permission_coverage.py::_REPO_ROOT": _BOOTSTRAP,
    "tools/lint/check_network_refusal.py::ROOT": _BOOTSTRAP,
    "tools/lint/check_no_deprecated_ansible_facts.py::REPO_ROOT": _BARE,
    "tools/lint/check_role_facts_single_source.py::REPO": _BOOTSTRAP,
    "tools/lint/check_route_deadlines.py::_REPO_ROOT": _BOOTSTRAP,
    "tools/lint/check_runner_watchdog_schedule.py::_REPO_ROOT": _BARE,
    "tools/lint/check_spdx_header.py::REPO_ROOT": _BARE,
    "tools/lint/check_symbol_forks.py::_REPO_ROOT": _BOOTSTRAP,
    "tools/lint/check_test_inventory_is_generated.py::_ANSIBLE": _BARE,
    "tools/remote_test_node/run.py::REPO_ROOT": _BOOTSTRAP,
    "tools/schema-split/schema_rules.py::REPO_ROOT": _BARE,
}
