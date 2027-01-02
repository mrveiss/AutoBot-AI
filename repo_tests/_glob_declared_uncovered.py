# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The record of glob declarations the python path filter does not cover (#15900).

Split out of ``glob_declared_reads_15900_test.py`` when that file reached the
600-line ceiling (#5060). The seam is data from assertions: this module holds
the record and nothing else, and the guard that enforces it imports from here.

The split is the fix rather than a larger ceiling, and it also removes a
recurring conflict: this is a registry every branch appends to, so appends now
land in a small data file instead of colliding inside a long test.

The shrink-only rule travels with the data and is restated below, because a
reader who lands here from an append will not have seen the guard's docstring.

TWO RECORDS, AND THEY MEAN OPPOSITE THINGS (#17930). One glob may be in both: each guard that
declares it is in exactly one (#19353).

``GLOB_DECLARED_UNCOVERED`` is DEBT: the guard does not run when its tree
changes, and that is accepted for now. It only ever shrinks.

``GLOB_RUN_BY_A_DEDICATED_WORKFLOW`` is COVERAGE by the other route this file's
own rule names -- "when a cheaper route runs that guard on its own trigger".
It is not an exemption and cannot be used as one: every entry is VERIFIED, not
asserted. ``glob_declared_dedicated_workflow_19353_test`` requires the named workflow to
exist, to carry a ``pull_request`` ``paths:`` list that actually fires on that
tree, and to invoke each named guard from a ``run:`` step -- parsed from the
YAML, so a comment quoting the path satisfies none of it. An entry whose
workflow stops firing on the tree, or stops running the guard, fails; it does
not quietly degrade into the first record.

Adding an entry here instead of fixing coverage is therefore not possible
without also shipping the workflow that provides it.
"""

from __future__ import annotations

from autobot_shared.system_knowledge_paths import SYSTEM_KNOWLEDGE_RUNTIME_REL

#: The runtime directory is spelled in its own module only (#19310).
_RUNTIME_KNOWLEDGE = SYSTEM_KNOWLEDGE_RUNTIME_REL.as_posix() + "/*"

#: Glob declarations whose tree the python filter does NOT cover, with the guard
#: that declares each and why it is accepted for now.
#:
#: THIS ONLY SHRINKS. An entry leaves when the filter covers its tree, or when a
#: cheaper route runs that guard on its own trigger. Never add one to make a new
#: uncovered dependency pass — that is the decision this record exists to keep
#: visible rather than to rubber-stamp.
GLOB_DECLARED_UNCOVERED: dict[str, tuple[set[str], str]] = {
    "*.conf": (
        {"repo_tests/slm_frontend_atomic_publish_15610_test.py"},
        "root-relative `*.conf` sweep; the matching files live outside the python filter's trees",
    ),
    "*.json": (
        {
            "repo_tests/i18n_untranslated_ratchet_test.py",
            "repo_tests/user_mode_values_19437_test.py",
        },
        "root-relative `*.json` sweep; the matching files live outside the python filter's trees",
    ),
    "*.md": (
        {
            "repo_tests/agent_model_tiers_19332_test.py",
            "repo_tests/deployment_profile_one_source_19315_test.py",
            "repo_tests/operational_docs_name_real_playbooks_19611_test.py",
            "repo_tests/doc_sync_hook_resolves_indexer_15845_test.py",
            "repo_tests/documented_playbook_invocations_test.py",
            "repo_tests/redis_config_path_is_canonical_17434_test.py",
            "repo_tests/sdk_docs_paths_test.py",
            "repo_tests/tls_cert_dir_one_home_19317_test.py",
            "repo_tests/user_docs_stay_consistent_19178_test.py",
            "repo_tests/user_mode_values_19437_test.py",
        },
        "root-relative `*.md` sweep; the matching files live outside the python filter's trees",
    ),
    "*.ps1": (
        {"repo_tests/windows_install_constraints_resolve_19681_test.py"},
        "the Windows installer scripts; they live outside the python filter's paths",
    ),
    "*.service": (
        {
            "repo_tests/browser_port_single_home_19324_test.py",
            "repo_tests/chromadb_bind_not_hardcoded_15317_test.py",
        },
        "root-relative `*.service` sweep; the matching files live outside the python filter's trees",
    ),
    "*.sh": (
        {
            "repo_tests/ansible_inventory_path_exists_test.py",
            "repo_tests/browser_port_single_home_19324_test.py",
            "repo_tests/chromadb_bind_not_hardcoded_15317_test.py",
            "repo_tests/deployment_script_scan.py",
            "repo_tests/embedded_python_dependency_declared_test.py",
            "repo_tests/git_merge_rejects_pull_only_flags_15938_test.py",
            "repo_tests/git_repo_root_calls_are_guarded_17418_test.py",
            "repo_tests/hook_decision_exit_codes_15956_test.py",
            "repo_tests/hooks_path_override_15961_test.py",
            "repo_tests/install_and_code_sync_modes_19503_test.py",
            "repo_tests/one_git_enumeration_15926_test.py",
            "repo_tests/operational_docs_name_real_playbooks_19611_test.py",
            "repo_tests/python_filter_covers_tested_shell_wrappers_test.py",
            "repo_tests/redis_password_literal_guard_test.py",
            "repo_tests/shell_lib_test.py",
            "repo_tests/slm_admin_password_one_home_19318_test.py",
            "repo_tests/slm_frontend_publish_contract_test.py",
            "repo_tests/slm_frontend_shell_publish_test.py",
            "repo_tests/user_mode_values_19437_test.py",
        },
        "root-relative `*.sh` sweep; the matching files live outside the python filter's trees",
    ),
    "*.ts": (
        {
            "repo_tests/browser_port_single_home_19324_test.py",
            "repo_tests/duplicate_names_ratchet_14908_test.py",
            "repo_tests/kit_export_shadow_ratchet_14908_test.py",
            "repo_tests/slm_frontend_calls_reach_served_routes_test.py",
            "repo_tests/v_html_sanitiser_guard_19118_test.py",
        },
        "root-relative `*.ts` sweep; the matching files live outside the python filter's trees",
    ),
    "*.css": (
        {"repo_tests/primary_fill_label_reads_text_on_primary_20425_test.py"},
        "root-relative `*.css` sweep; the matching files live outside the python filter's trees (#20425).",
    ),
    "*.yaml": (
        {
            "repo_tests/browser_port_single_home_19324_test.py",
            "repo_tests/git_merge_rejects_pull_only_flags_15938_test.py",
            "repo_tests/hook_suites_run_in_ci_test.py",
            "repo_tests/hooks_path_override_15961_test.py",
            "repo_tests/infra_libs_test_wiring_guard_15051_test.py",
            "repo_tests/install_and_code_sync_modes_19503_test.py",
            "repo_tests/one_static_data_copy_18556_test.py",
            "repo_tests/slm_admin_password_one_home_19318_test.py",
            "repo_tests/slm_frontend_publish_contract_test.py",
            "repo_tests/user_mode_values_19437_test.py",
        },
        "root-relative `*.yaml` sweep; the matching files live outside the python filter's trees",
    ),
    "*.yml": (
        {
            "repo_tests/workflow_jobs_use_python_floor_20903_test.py",
            "repo_tests/access_control_enforcement_provisioning_test.py",
            "repo_tests/ansible_code_source_delegation_17243_test.py",
            "repo_tests/ansible_generated_manifest_paths_17331_test.py",
            "repo_tests/ansible_inventory_mapping_renders_anywhere_test.py",
            "repo_tests/ansible_manifest_resolution.py",
            "repo_tests/ansible_pip_isolation_test.py",
            "repo_tests/ansible_pip_venv_creation_test.py",
            "repo_tests/ansible_python_interpreter_binary_scope_16750_test.py",
            "repo_tests/ansible_regex_backslash_scalar_17897_test.py",
            "repo_tests/ansible_shared_tasks_code_source_dir_default_16750_test.py",
            "repo_tests/backend_env_leaves_no_secret_copies_20517_test.py",
            "repo_tests/browser_port_single_home_19324_test.py",
            "repo_tests/documented_playbook_invocations_test.py",
            "repo_tests/draft_gate_reaches_aggregators_17957_test.py",
            "repo_tests/frontend_duplicate_typecheck_compile_guard_test.py",
            "repo_tests/git_merge_rejects_pull_only_flags_15938_test.py",
            "repo_tests/infra_residue_one_home_18558_test.py",
            "repo_tests/hook_suites_run_in_ci_test.py",
            "repo_tests/hooks_path_override_15961_test.py",
            "repo_tests/infra_libs_test_wiring_guard_15051_test.py",
            "repo_tests/install_and_code_sync_modes_19503_test.py",
            "repo_tests/job_name_names_what_it_runs_test.py",
            "repo_tests/nginx_sites_enabled_link_enforced_16979_test.py",
            "repo_tests/no_private_copy_of_a_shared_helper_test.py",
            "repo_tests/one_static_data_copy_18556_test.py",
            "repo_tests/pip_relative_editable_needs_chdir_test.py",
            "repo_tests/postgres_listen_not_wildcard_19239_test.py",
            "repo_tests/pull_request_workflows_cannot_push_15362_test.py",
            "repo_tests/python_interpreter_role_rename_test.py",
            "repo_tests/redis_config_path_is_canonical_17434_test.py",
            "repo_tests/required_context_complements_test.py",
            "repo_tests/slm_admin_password_one_home_19318_test.py",
            "repo_tests/slm_frontend_publish_contract_test.py",
            "repo_tests/sync_deletions_ansible_wiring_16310_test.py",
            "repo_tests/test_agent_venv_isolation_14278.py",
            "repo_tests/test_ci_import_smoke_paths_14252.py",
            "repo_tests/test_deploy_constraint_rewrite_14272.py",
            "repo_tests/user_mode_values_19437_test.py",
            "repo_tests/workflow_action_version_regression_test.py",
            "repo_tests/workflow_closed_reference_guard_test.py",
            "repo_tests/workflow_concurrency_guard_test.py",
            "repo_tests/workflow_names_say_company_os_19546_test.py",
        },
        "root-relative `*.yml` sweep; the matching files live outside the python filter's trees",
    ),
    "*_test.sh": (
        {"repo_tests/shell_lib_test.py"},
        "root-relative `*_test.sh` sweep; the matching files live outside the python filter's trees",
    ),
    "*package.json": (
        {
            "repo_tests/npm_audit_covers_its_workspaces_test.py",
            "repo_tests/npm_test_scripts_run_in_ci_test.py",
            "repo_tests/prepush_frontend_projects_17574_test.py",
        },
        "root-relative `*package.json` sweep; the matching files live outside the python filter's trees. "
        "The #17574 guard reads them to answer whether the pre-push hook's FRONTEND_PROJECTS list still "
        "matches every tree declaring a `type-check` script -- so the gap this record exists to keep "
        "visible bites it in a particular way: a NEW frontend arrives by adding a package.json, which is "
        "exactly the change that does not trigger this guard. It fires on the next run that does, so the "
        "answer is late rather than absent. Recorded rather than fixed by widening the filter, which "
        "would run the python suite for every package.json edit in the repository",
    ),
    "*package-lock.json": (
        {"repo_tests/npm_audit_covers_its_workspaces_test.py"},
        "root-relative `*package-lock.json` sweep (#16131): a lockfile is what makes a workspace "
        "auditable, and they live outside the python filter's trees",
    ),
    # `*requirements*.txt` and `.github/actions/**` DRAINED (#23643), with the four `.github/` entries of the
    # dedicated-workflow record below: python-paths.yml now covers every full-suite path of the stack run.
    # `autobot-frontend/src/*.{js,ts,vue}` and `autobot-frontend/src/i18n/locales/*.json`
    # DRAINED (#17885), the same way #17174 drained the SLM locales below: the
    # frontend file-size ratchet needs `autobot-frontend/src/**` in
    # .github/filters/python-paths.yml for its 184 literal reads, and that
    # pattern reaches these four too. So the VNC-password sweep (#16299) and the
    # locale HTML-entity sweep (#17152) now RUN on a frontend-only change
    # instead of being skipped -- debt repaid as a side effect, not a new
    # exemption.
    # `autobot-slm-frontend/src/locales/*.json` DRAINED (#17174): that PR widened
    # .github/filters/python-paths.yml to cover `autobot-slm-frontend/src/locales/**`
    # (for an unrelated secrets-baseline fix in the same tree), so the
    # locale_html_entity_leak_test.py sweep over this specific path is no longer
    # uncovered -- confirmed by reading the filter file directly, not assumed from
    # the guard's own failure message alone.
    "*docker-compose*.yml": (
        {"repo_tests/_compose_files.py"},
        "the one enumeration of every tracked compose file at any depth (#17500); the stacks under "
        "autobot-infrastructure/ are outside the python filter's trees",
    ),
    "libs/autobot-sdk-ts/src/resources/*.ts": (
        {"repo_tests/sdk_ts_request_contract_test.py"},
        "reads the TS SDK's own resource-method source to check it against the backend's routes (#15528, "
        "#16495); `libs/` is outside the python filter's trees",
    ),
    "scripts/lib/*.sh": (
        {"repo_tests/comment_line_number_citations_test.py"},
        "tree `scripts/` is outside the python filter; the per-tree trade #15900 declines to make wholesale",
    ),
}

_BUILT_GLOB_WORKFLOW = ".github/workflows/built-glob-guards.yml"
_BUILT_GLOB_REASON = (
    "the pattern is built in the guard or declared below; built-glob-guards runs the guard when such a file "
    "changes, so the python filter and the suite's cost stay as they are (owner decision, #19353)"
)

#: Glob declarations the python filter does not cover BECAUSE A DEDICATED,
#: PATH-GATED WORKFLOW runs the guard instead -- the second branch of the rule
#: above. Each entry is ``glob -> (guards, workflow, why not the filter)`` and
#: every part of it is checked against the workflow's parsed YAML, so this
#: records a route that exists rather than a decision that was made.
#:
#: This also only shrinks, by the same logic: an entry leaves when the python
#: filter covers the tree, when the guard stops declaring the glob, or when the
#: workflow is retired -- and the third case FAILS rather than lapsing.
GLOB_RUN_BY_A_DEDICATED_WORKFLOW: dict[str, tuple[set[str], str, str]] = {
    "docs/**/*.md": (
        {
            "repo_tests/doc_model_tags_15219_test.py",
            "repo_tests/docs_liquid_tags_are_defined_17930_test.py",
            "repo_tests/kb_populate_one_home_19339_test.py",
        },
        ".github/workflows/docs-liquid-tags.yml",
        "the Liquid-tag guard runs on its own docs-gated job in seconds; covering `docs/**/*.md` "
        "in the python filter would instead spend the twelve-shard suite on every documentation "
        "edit, which is the trade this record exists to keep visible (owner decision, #17930)",
    ),
    "*.cfg": (
        {
            "repo_tests/autobot_shared_one_route_23161_test.py",
            "repo_tests/one_static_data_copy_18556_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    "*.conf": (
        {
            "repo_tests/autobot_shared_one_route_23161_test.py",
            "repo_tests/one_static_data_copy_18556_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    "*.html": (
        {
            "repo_tests/one_static_data_copy_18556_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    "*.ini": (
        {
            "repo_tests/autobot_shared_one_route_23161_test.py",
            "repo_tests/one_static_data_copy_18556_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    "*.iss": (
        {
            "repo_tests/service_port_homes_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    "*.js": (
        {
            "repo_tests/one_static_data_copy_18556_test.py",
            "repo_tests/service_port_homes_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    "*.json": (
        {
            "repo_tests/one_static_data_copy_18556_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    "*.md": (
        {
            "repo_tests/one_static_data_copy_18556_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    "*.mjs": (
        {
            "repo_tests/one_static_data_copy_18556_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    "*.ps1": (
        {
            "repo_tests/service_port_homes_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    "*.service": (
        {
            "repo_tests/autobot_shared_one_route_23161_test.py",
            "repo_tests/frontend_url_served_by_19326_test.py",
            "repo_tests/one_static_data_copy_18556_test.py",
            "repo_tests/service_port_homes_test.py",
            "repo_tests/service_units_set_logs_dir_20894_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    "*.sh": (
        {
            "repo_tests/autobot_shared_one_route_23161_test.py",
            "repo_tests/dpkg_tests_installed_state_not_knowledge_17387_test.py",
            "repo_tests/frontend_url_served_by_19326_test.py",
            "repo_tests/one_static_data_copy_18556_test.py",
            "repo_tests/service_port_homes_test.py",
            "repo_tests/venv_builders_use_floor_interpreter_20932_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    "*.ts": (
        {
            "repo_tests/one_static_data_copy_18556_test.py",
            "repo_tests/service_port_homes_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    "*.txt": (
        {
            "repo_tests/one_static_data_copy_18556_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    "*.yaml": (
        {
            "repo_tests/autobot_shared_one_route_23161_test.py",
            "repo_tests/dpkg_tests_installed_state_not_knowledge_17387_test.py",
            "repo_tests/frontend_url_served_by_19326_test.py",
            "repo_tests/service_port_homes_test.py",
            "repo_tests/slm_agent_single_definition_19040_test.py",
            "repo_tests/venv_builders_use_floor_interpreter_20932_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    "*.yml": (
        {
            "repo_tests/autobot_shared_one_route_23161_test.py",
            "repo_tests/dpkg_tests_installed_state_not_knowledge_17387_test.py",
            "repo_tests/frontend_url_served_by_19326_test.py",
            "repo_tests/service_port_homes_test.py",
            "repo_tests/slm_agent_single_definition_19040_test.py",
            "repo_tests/venv_builders_use_floor_interpreter_20932_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    "autobot-frontend/**": (
        {
            "repo_tests/frontend_file_size_ratchet_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    "autobot-slm-frontend/**": (
        {
            "repo_tests/frontend_file_size_ratchet_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    "*error_messages.yaml": (
        {
            "repo_tests/one_static_data_copy_18556_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    "*llm_models.yaml": (
        {
            "repo_tests/one_static_data_copy_18556_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    "*permission_rules.yaml": (
        {
            "repo_tests/one_static_data_copy_18556_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    "*prometheus.yml": (
        {
            "repo_tests/one_static_data_copy_18556_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
    _RUNTIME_KNOWLEDGE: (
        {
            "repo_tests/one_static_data_copy_18556_test.py",
        },
        _BUILT_GLOB_WORKFLOW,
        _BUILT_GLOB_REASON,
    ),
}

#: Built patterns the resolver cannot read, each with the globs it stands for: ``(guard, expression) ->
#: globs``. An empty tuple says the string is no pathspec. An entry whose expression is gone fails.
EXPLICIT_GLOB_DECLARATIONS: dict[tuple[str, str], tuple[str, ...]] = {
    # ``glob`` is a parameter: another guard's declaration, matched against the tracked files. It is recorded
    # under the guard that declares it.
    ("repo_tests/_glob_prefix_reads.py", "f'**/{glob}'"): (),
    # The keys of ``_ALLOWED``, a dict.
    ("repo_tests/one_static_data_copy_18556_test.py", "f'*{name}'"): (
        "*error_messages.yaml",
        "*llm_models.yaml",
        "*permission_rules.yaml",
        "*prometheus.yml",
    ),
    # ``SYSTEM_KNOWLEDGE_RUNTIME_REL``, imported from ``autobot_shared``.
    ("repo_tests/one_static_data_copy_18556_test.py", "f'{_RUNTIME_ONLY_PREFIX}*'"): (_RUNTIME_KNOWLEDGE,),
    # ``root`` is a parameter: the keys of ``SCAN_ROOTS`` and the members of ``WATCHED_ROOTS``.
    ("repo_tests/background_task_retention_ratchet_test.py", "f'{root}*.py'"): ("*.py",),
    ("repo_tests/infra_libs_test_wiring_guard_15051_test.py", "f'{root}/*.py'"): (
        "autobot-infrastructure/shared/tests/*.py",
        "libs/*.py",
    ),
    # ``folder`` is computed from a ``Path``.
    ("repo_tests/tools_read_shared_addresses_23856_test.py", "f'{folder}/*.py'"): (
        "autobot-infrastructure/shared/scripts/*.py",
    ),
    ("repo_tests/tools_read_shared_addresses_23856_test.py", "f'{folder}/*.sh'"): (
        "autobot-infrastructure/shared/scripts/*.sh",
    ),
    # A dict key in generated text, and Markdown bold.
    ("repo_tests/_reach_roots.py", "f'**_S{n}'"): (),
    ("repo_tests/install_and_code_sync_modes_19503_test.py", "f'**{label}**'"): (),
}
