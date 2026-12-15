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

`WIDENED_ALLOWLIST` below is the second ledger, for what the widened detector (#18101 AC2) found that the first
one could not see: a climb in a module-level EXPRESSION statement or an `if`/`for` clause (the `sys.path.insert`
spelling of a bootstrap), and the constants of `tests/` and `testkit/` helper files, which are no longer skipped
(only real test FILENAMES are). It is its own table because `ALLOWLIST` refuses any addition against the base;
it is frozen at `WIDENED_CEILING`, exactly its size, and the same shrink-only rule applies from here on.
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

_BOOT_ROOT = (
    "BOOTSTRAP: the sys.path entry that makes autobot_shared / tools / repo_tests importable for a script run as "
    "`python <path>`; project_root() lives in that package and needs this import first"
)
_BOOT_SIBLING = (
    "BOOTSTRAP-SIBLING: puts tools/lint or pipeline-scripts on sys.path so a shared helper beside this tree can be "
    "imported by name; nothing is importable before it, so the depth is the only anchor"
)
_BOOT_ORDER = (
    "BOOTSTRAP: reorders sys.path so the backend / repo-root directories win over a same-named shim, before any "
    "import that could use project_root(); it imports nothing itself"
)
_LEGACY_INSERT = (
    "DEFERRED (#18101): a module-level sys.path insert of the repo root for autobot_shared imports, left over from "
    "when the module ran as a script; the file is outside the PR (A) file set, so it is ledgered here and deleted "
    "with its removal"
)
_DEFERRED_LINT = (
    "DEFERRED (#18101): redundant (_scan_helpers, imported on the next line, already puts the repo root on "
    "sys.path), but the file is outside the PR (A) file set; delete this entry with the line"
)
_TEST_SUPPORT = (
    "TEST-SUPPORT (#18101): a helper under tests/ or testkit/ that counts a root off its own depth, newly in the "
    "population now that only real test filenames are skipped; the file is outside the PR (A) file set, so it is "
    "ledgered here and converts to project_root() in the follow-up"
)

#: What the widened detector found. Shrink-only, frozen at `WIDENED_CEILING`.
WIDENED_ALLOWLIST: dict[str, str] = {
    "autobot-backend/api/api_benchmarks.py::sys.path.insert": _LEGACY_INSERT,
    "autobot-backend/api/codebase_analytics/indexing_worker.py::for-iter": _BOOT_ORDER,
    "autobot-backend/api/error_monitoring.py::sys.path.insert": _LEGACY_INSERT,
    "autobot-backend/api/log_forwarding.py::sys.path.insert": _LEGACY_INSERT,
    "autobot-backend/knowledge_sync_incremental.py::sys.path.insert": _LEGACY_INSERT,
    "autobot-backend/protocols/agent_communication.py::sys.path.insert": _LEGACY_INSERT,
    "autobot-backend/utils/error_boundary_examples.py::sys.path.insert": _LEGACY_INSERT,
    "autobot-slm-backend/ansible/tests/check_ssh_key_path_defined.py::sys.path.insert": _BOOT_ROOT,
    "autobot-slm-backend/scripts/sync_deletion_planner.py::for-iter": _BOOT_ORDER,
    "pipeline-scripts/audit_issue_lookup.py::sys.path.insert": _BOOT_ROOT,
    "pipeline-scripts/branch_sync.py::sys.path.insert": _BOOT_ROOT,
    "pipeline-scripts/branch_sync_core.py::sys.path.insert": _BOOT_ROOT,
    "pipeline-scripts/check_env_var_registry.py::sys.path.insert": _BOOT_SIBLING,
    "pipeline-scripts/check_hook_exec_bits.py::sys.path.insert": _BOOT_SIBLING,
    "pipeline-scripts/check_requirements_no_conflicting_dupes.py::sys.path.insert": _BOOT_SIBLING,
    "pipeline-scripts/ci_red_cause.py::sys.path.insert": _BOOT_ROOT,
    "pipeline-scripts/github_api.py::sys.path.insert": _BOOT_ROOT,
    "pipeline-scripts/guard_subjects.py::for-iter": _BOOT_ROOT,
    "pipeline-scripts/issue_structure.py::sys.path.insert": _BOOT_ROOT,
    "pipeline-scripts/landing_evidence.py::sys.path.insert": _BOOT_ROOT,
    "pipeline-scripts/landing_notes.py::sys.path.insert": _BOOT_ROOT,
    "pipeline-scripts/marker_suite_report.py::sys.path.insert": _BOOT_ROOT,
    "pipeline-scripts/release_sync_main.py::sys.path.insert": _BOOT_ROOT,
    "pipeline-scripts/security_scan_gate.py::sys.path.insert": _BOOT_ROOT,
    "pipeline-scripts/targeted_imports.py::sys.path.insert": _BOOT_ROOT,
    "pipeline-scripts/targeted_tests.py::sys.path.insert": _BOOT_ROOT,
    "pipeline-scripts/train_content_gate.py::sys.path.insert": _BOOT_ROOT,
    "scripts/backfill_relationships.py::sys.path.insert": _BOOT_SIBLING,
    "scripts/check_ansible_file_references.py::sys.path.insert": _BOOT_ROOT,
    "scripts/check_constraint_drift.py::sys.path.insert": _BOOT_ROOT,
    "scripts/check_frontend_file_size.py::sys.path.insert": _BOOT_ROOT,
    "scripts/check_python_file_size.py::sys.path.insert": _BOOT_ROOT,
    "scripts/check_script_exec_bits.py::sys.path.insert": _BOOT_ROOT,
    "scripts/check_shell_file_size.py::sys.path.insert": _BOOT_ROOT,
    "scripts/compile_changelog.py::sys.path.insert": _BOOT_ROOT,
    "scripts/lift_locale_translations.py::sys.path.insert": _BOOT_ROOT,
    "scripts/list_untranslated.py::sys.path.insert": _BOOT_ROOT,
    "scripts/research/safe_clone.py::sys.path.insert": _BOOT_ROOT,
    "scripts/scope_box_artefact_drift.py::sys.path.insert": _BOOT_ROOT,
    "scripts/umbrella_label_drift.py::sys.path.insert": _BOOT_SIBLING,
    "tools/git-hooks/added_js_deps.py::sys.path.insert": _BOOT_ROOT,
    "tools/lint/_comment_syntax.py::if-test": _BOOT_ROOT,
    "tools/lint/_comment_syntax.py::sys.path.insert": _BOOT_ROOT,
    "tools/lint/_scan_helpers.py::sys.path.insert": _BOOT_ROOT,
    "tools/lint/check_no_shell_placeholder_paths.py::sys.path.insert": _DEFERRED_LINT,
    # constants of tests/ and testkit/ helper files
    "autobot-backend/llc/tests/_commit_before_answer.py::LLC_ROOT": _TEST_SUPPORT,
    "autobot-backend/llc/tests/_commit_before_answer.py::REPO_ROOT": _TEST_SUPPORT,
    "autobot-backend/testkit/data_tree_isolation.py::_BACKEND_ROOT": _TEST_SUPPORT,
    "autobot-backend/testkit/data_tree_isolation.py::_REPO_ROOT": _TEST_SUPPORT,
    "autobot-backend/testkit/real_llm_service.py::_BACKEND": _TEST_SUPPORT,
    "autobot-backend/tests/company_os_e2e/_stack.py::BACKEND_ROOT": _TEST_SUPPORT,
    "autobot-backend/tests/company_os_e2e/_stack.py::REPO_ROOT": _TEST_SUPPORT,
    "autobot-backend/tests/helpers/_fresh_interpreter.py::_BACKEND_DIR": _TEST_SUPPORT,
    "autobot-backend/tests/helpers/_fresh_interpreter.py::_REPO_ROOT": _TEST_SUPPORT,
    "autobot-slm-backend/ansible/tests/check_ansible_core_pinned.py::_REPO_ROOT": _TEST_SUPPORT,
    "autobot-slm-backend/ansible/tests/check_test_inventory_group_vars.py::ANSIBLE_DIR": _TEST_SUPPORT,
    "autobot-slm-backend/testkit/slm_real_models.py::_SLM_ROOT": _TEST_SUPPORT,
    "autobot-slm-backend/tests/_bi_dashboard_loader.py::_SLM_ROOT": _TEST_SUPPORT,
    "autobot-slm-backend/tests/_secrets_route_loader.py::_BACKEND_ROOT": _TEST_SUPPORT,
    "autobot-slm-backend/tests/api/_code_sync_import.py::_BACKEND_ROOT": _TEST_SUPPORT,
    "autobot-slm-backend/tests/api/_health_import.py::_BACKEND_ROOT": _TEST_SUPPORT,
    "autobot-slm-backend/tests/api/_real_audit_actions.py::_PATH": _TEST_SUPPORT,
    "autobot-slm-backend/tests/api/_real_auth_import.py::_BACKEND": _TEST_SUPPORT,
    "autobot-slm-backend/tests/api/_real_orm_import.py::SLM_ROOT": _TEST_SUPPORT,
    "autobot-slm-backend/tests/services/_role_manifest_fixtures.py::REPO_ROOT": _TEST_SUPPORT,
}

#: Frozen size of `WIDENED_ALLOWLIST`, exactly. Lower it when an entry goes; never raise it.
WIDENED_CEILING = 65
