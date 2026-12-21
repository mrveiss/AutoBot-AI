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
spelling of a bootstrap), and constants of `tests/` and `testkit/` helpers, which are no longer skipped (only real
test FILENAMES are). Its test helpers were converted, so what is left is genuine bootstraps.
It is its own table because `ALLOWLIST` refuses any addition against the base;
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
    "BOOTSTRAP-SIBLING: puts a tree beside the root (tools/lint, pipeline-scripts, scripts/lib) on sys.path so a "
    "shared helper there can be imported by name; nothing is importable before it, so the depth is the only anchor"
)
_BOOT_ORDER = (
    "BOOTSTRAP: reorders sys.path so the backend / repo-root directories win over a same-named shim, before any "
    "import that could use project_root(); it imports nothing itself"
)

#: What the widened detector found. Shrink-only, frozen at `WIDENED_CEILING`.
WIDENED_ALLOWLIST: dict[str, str] = {
    "autobot-backend/api/codebase_analytics/indexing_worker.py::for-iter#1": _BOOT_ORDER,
    "autobot-backend/code_analysis/setup.py::_SSOT_CONSTRAINTS": (
        "BARE-SCRIPT: setup.py runs during a pip build, where autobot_shared is not importable (the package is "
        "built from this directory alone); its own depth is the only anchor to constraints/shared.txt"
    ),
    "autobot-slm-backend/ansible/tests/check_ssh_key_path_defined.py::sys.path.insert#1": _BOOT_ROOT,
    "autobot-slm-backend/scripts/sync_deletion_planner.py::for-iter#1": _BOOT_ORDER,
    "pipeline-scripts/audit_issue_lookup.py::sys.path.insert#1": _BOOT_SIBLING,
    "pipeline-scripts/branch_sync.py::sys.path.insert#1": _BOOT_ROOT,
    "pipeline-scripts/branch_sync_core.py::sys.path.insert#1": _BOOT_ROOT,
    "pipeline-scripts/check_env_var_registry.py::sys.path.insert#1": _BOOT_SIBLING,
    "pipeline-scripts/check_hook_exec_bits.py::sys.path.insert#1": _BOOT_SIBLING,
    "pipeline-scripts/check_requirements_no_conflicting_dupes.py::sys.path.insert#1": _BOOT_SIBLING,
    "pipeline-scripts/ci_red_cause.py::sys.path.insert#1": _BOOT_SIBLING,
    "pipeline-scripts/github_api.py::sys.path.insert#1": _BOOT_ROOT,
    "pipeline-scripts/guard_subjects.py::for-iter#1": _BOOT_ROOT,
    "pipeline-scripts/issue_structure.py::sys.path.insert#1": _BOOT_ROOT,
    "pipeline-scripts/landing_evidence.py::sys.path.insert#1": _BOOT_ROOT,
    "pipeline-scripts/landing_notes.py::sys.path.insert#1": _BOOT_ROOT,
    "pipeline-scripts/marker_suite_report.py::sys.path.insert#1": _BOOT_ROOT,
    "pipeline-scripts/release_sync_main.py::sys.path.insert#1": _BOOT_ROOT,
    "pipeline-scripts/security_scan_gate.py::sys.path.insert#1": _BOOT_ROOT,
    "pipeline-scripts/targeted_imports.py::sys.path.insert#1": _BOOT_ROOT,
    "pipeline-scripts/targeted_tests.py::sys.path.insert#1": _BOOT_ROOT,
    "pipeline-scripts/train_content_gate.py::sys.path.insert#1": _BOOT_ROOT,
    "scripts/backfill_relationships.py::sys.path.insert#1": _BOOT_SIBLING,
    "scripts/check_ansible_file_references.py::sys.path.insert#1": _BOOT_ROOT,
    "scripts/check_constraint_drift.py::sys.path.insert#1": _BOOT_ROOT,
    "scripts/check_frontend_file_size.py::sys.path.insert#1": _BOOT_ROOT,
    "scripts/check_python_file_size.py::sys.path.insert#1": _BOOT_ROOT,
    "scripts/check_script_exec_bits.py::sys.path.insert#1": _BOOT_ROOT,
    "scripts/check_shell_file_size.py::sys.path.insert#1": _BOOT_ROOT,
    "scripts/compile_changelog.py::sys.path.insert#1": _BOOT_ROOT,
    "scripts/lift_locale_translations.py::sys.path.insert#1": _BOOT_ROOT,
    "scripts/list_untranslated.py::sys.path.insert#1": _BOOT_ROOT,
    "scripts/research/safe_clone.py::sys.path.insert#1": _BOOT_ROOT,
    "scripts/scope_box_artefact_drift.py::sys.path.insert#1": _BOOT_SIBLING,
    "scripts/scope_box_artefact_drift.py::sys.path.insert#2": _BOOT_ROOT,
    "scripts/umbrella_label_drift.py::sys.path.insert#1": _BOOT_SIBLING,
    "tools/git-hooks/added_js_deps.py::sys.path.insert#1": _BOOT_ROOT,
    "tools/lint/_comment_syntax.py::if-test#1": _BOOT_ROOT,
    "tools/lint/_comment_syntax.py::sys.path.insert#1": _BOOT_ROOT,
    "tools/lint/_scan_helpers.py::sys.path.insert#1": _BOOT_ROOT,
}

#: Frozen size of `WIDENED_ALLOWLIST`, exactly. Lower it when an entry goes; never raise it.
WIDENED_CEILING = 40

#: The third table: what the same detectors found once `.github/`, `autobot-infrastructure/` and `debug/` joined
#: their `_ROOTS` (#18101 part B). Every entry is a bare script that must place a root before `autobot_shared`
#: can be imported (the reasons above say which kind); a script that could import first was converted instead.
#: It is its own table so that `WIDENED_ALLOWLIST` keeps its frozen size and base-compare; this one is frozen
#: at `ROOTS_CEILING`, exactly its size, and the same shrink-only rule applies from here on.
ROOTS_ALLOWLIST: dict[str, str] = {
    ".github/actions/upsert-pr-comment/upsert_pr_comment.py::sys.path.insert#1": _BOOT_SIBLING,
    "autobot-infrastructure/autobot-backend/scripts/migrations/"
    "backfill_activity_user_ids.py::sys.path.insert#1": _BOOT_ROOT,
    "autobot-infrastructure/autobot-backend/scripts/migrations/"
    "backfill_activity_user_ids.py::sys.path.insert#2": _BOOT_ROOT,
    "autobot-infrastructure/autobot-backend/scripts/migrations/"
    "cleanup_orphaned_sessions.py::sys.path.insert#1": _BOOT_ROOT,
    "autobot-infrastructure/autobot-backend/scripts/migrations/"
    "cleanup_orphaned_sessions.py::sys.path.insert#2": _BOOT_ROOT,
    "autobot-infrastructure/autobot-backend/scripts/migrations/migrate_secrets_ownership.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/autobot-backend/scripts/migrations/"
    "migrate_sessions_user_attribution.py::sys.path.insert#1": _BOOT_ROOT,
    "autobot-infrastructure/autobot-backend/scripts/migrations/"
    "migrate_sessions_user_attribution.py::sys.path.insert#2": _BOOT_ROOT,
    "autobot-infrastructure/autobot-backend/scripts/migrations/" "validate_migration.py::sys.path.insert#1": _BOOT_ROOT,
    "autobot-infrastructure/autobot-backend/scripts/migrations/" "validate_migration.py::sys.path.insert#2": _BOOT_ROOT,
    "autobot-infrastructure/shared/mcp/servers/prometheus-mcp/server.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/ai-ml/model_reference_validator.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/analysis/analyze_redis_db0.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/analysis/check_all_redis_dbs.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/analysis/check_redis_db.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/analysis/debug_circuit_breaker.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/analysis/demo_secure_web_research.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/analysis/main.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/analysis/npu_performance_measurement.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/apply_memory_optimizations.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/automated_testing_procedure.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/comprehensive_log_aggregator.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/debug/frontend_analysis_lib.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/demo/demo_codebase_indexing.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/deployment_registry.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/deployment_rollback.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/diagnose_backend.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/export_service_keys.py::_BACKEND_DIR": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/gen_frontend_types.py::_BOOTSTRAP_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/generate-env-files.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/generate_service_keys.py::PROJECT_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/hooks/function_length_checker.py::sys.path.insert#1": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/identity_config_utility.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/kb_dimension_utility.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/kb_wipe_cli.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/logging/log_forwarder.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/migrate_redis_databases.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/migrations/migrate_category_indexes.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/migrations/migrate_config_users.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/migrations/migrate_sessions_608.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/monitor_services.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/monitoring/monitoring_backends.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/monitoring/start_monitoring.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/monitoring_system.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/performance_dashboard.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/post_install_self_check.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/profile_api_endpoints.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/profile_backend.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/profile_startup.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/secrets_manager.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/security/backfill_session_ownership.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/security/mtls-migrate.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/security/seed_enforcement_mode.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/seq_log_forwarder.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/setup/knowledge/fresh_kb_setup.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/startup_coordinator.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/startup_timing_analysis.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/trace_backend.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/demo_workflow_system.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/diagnose_backend_timeout.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/generate-password-hashes.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/index_all_man_pages.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/index_documentation.py::_ENTRY_POINT": _BARE,
    "autobot-infrastructure/shared/scripts/utilities/ingest_man_pages.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/init_memory_graph_redis.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/integrate_system_knowledge.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/manage_classification.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/manage_system_knowledge.py::_BACKEND_DIR": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/migrate_codebase_to_chromadb.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/migrate_config_imports.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/migrate_encryption.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/migrate_redis_to_chromadb.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/optimize_gpu_usage.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/quick_test_os_context.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/settings_diagnostic_utility.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/test-authentication-security.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/validate-security-config.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/validate_chat_knowledge.py::_BOOTSTRAP_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/vectorize_existing_docs.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/verify_backend_config.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/utilities/verify_ssh_manager.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/validate-env-files.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/validate_configuration.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/validate_timeout_config.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/validation_dashboard_generator.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/verify-service-auth.py::PROJECT_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/scripts/verify_knowledge_consistency.py::_REPO_ROOT": _BOOT_ROOT,
    "autobot-infrastructure/shared/tests/fixtures/mocks.py::_BACKEND": _BOOT_ROOT,
    "autobot-infrastructure/shared/tools/index_documentation.py::_ENTRY_POINT": _BARE,
    "debug/capture_output.py::sys.path.insert#1": _BOOT_ROOT,
}

#: Frozen size of `ROOTS_ALLOWLIST`, exactly. Lower it when an entry goes; never raise it.
ROOTS_CEILING = 90
