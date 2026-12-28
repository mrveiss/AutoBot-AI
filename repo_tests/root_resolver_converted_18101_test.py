# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every site #18101 converted to the canonical root still lands where its old depth climb did.

Split out of `root_resolver_single_source_18101_test.py` (file-size cap). The detectors it checks
the converted sites against live there.
"""

from __future__ import annotations

import pytest
from repo_tests._paths import repo_root
from repo_tests.root_resolver_single_source_18101_test import body_climbs, depth_resolvers

#: Converted sites: file -> the depth expression it used to evaluate, as a function of its own path.
#: Each must still land on the directory the canonical call names, from the file's real location.
_CONVERTED = {
    "autobot-backend/workers/audit_tasks.py": lambda f: f.resolve().parent.parent.parent,
    "autobot-backend/api/codebase_analytics/frontend_call_scanner_comments_test.py": lambda f: f.resolve().parents[3],
    "repo_tests/secret_access_check_is_wired_16982_test.py": lambda f: f.resolve().parents[1],
    "autobot-backend/api/codebase_analytics/endpoints/shared.py": lambda f: f.resolve().parents[4],
    "autobot-backend/api/_video_providers_loader.py": lambda f: f.resolve().parents[2],
    "autobot-backend/api/codebase_analytics/duplicate_detector.py": lambda f: f.resolve().parents[3],
    "autobot-backend/api/codebase_analytics/endpoints/environment.py": lambda f: f.resolve().parents[4],
    "autobot-backend/utils/error_catalog.py": lambda f: f.resolve().parents[2],
    "autobot-backend/testkit/tts_worker_template.py": lambda f: f.resolve().parents[2],
    "pipeline-scripts/check_env_var_registry.py": lambda f: f.resolve().parents[1],
    "scripts/scope_box_artefact_drift.py": lambda f: f.resolve().parent.parent,
    "tools/lint/check_decorator_order.py": lambda f: f.resolve().parents[2],
    "tools/lint/check_destructive_migration_marker.py": lambda f: f.resolve().parents[2],
    "tools/lint/check_git_toplevel_env_scrubbed.py": lambda f: f.resolve().parents[2],
    "tools/lint/check_git_write_env_scrubbed.py": lambda f: f.resolve().parents[2],
    "tools/lint/check_no_blocking_io_in_async.py": lambda f: f.resolve().parents[2],
    "tools/lint/check_no_root_clutter.py": lambda f: f.resolve().parents[2],
    "tools/lint/check_response_models.py": lambda f: f.resolve().parents[2],
    "autobot-backend/knowledge/bulk.py": lambda f: f.resolve().parents[2],
    "autobot-backend/operator_dashboard/gmail_service.py": lambda f: f.resolve().parents[2],
    "autobot-backend/app_factory.py": lambda f: f.resolve().parents[1],
    "scripts/backfill_session_org_context.py": lambda f: f.resolve().parents[1],
    "autobot-backend/prompt_manager.py": lambda f: f.resolve().parents[1],
    "autobot-backend/services/knowledge/synthesis_schema_loader.py": lambda f: f.resolve().parents[3],
    "autobot-backend/services/permission_matcher.py": lambda f: f.resolve().parents[2],
    "autobot-slm-backend/services/service_orchestrator.py": lambda f: f.resolve().parents[2],
    "autobot-slm-backend/tests/_bi_dashboard_loader.py": lambda f: f.resolve().parents[2],
    "autobot-slm-backend/tests/api/_real_auth_import.py": lambda f: f.resolve().parents[3],
    "autobot-infrastructure/shared/scripts/claude_md_reindex_cli.py": lambda f: f.resolve().parents[3],
    "autobot-infrastructure/shared/scripts/populate_knowledge_base.py": lambda f: f.resolve().parents[3],
    "autobot-infrastructure/shared/scripts/phase_validation_system.py": lambda f: f.resolve().parents[3],
    "autobot-infrastructure/shared/scripts/generate_service_keys.py": lambda f: f.resolve().parents[3],
    "autobot-infrastructure/shared/scripts/security/mtls-migrate.py": lambda f: f.resolve().parents[4],
    "autobot-infrastructure/shared/scripts/monitoring/monitoring_backends.py": lambda f: f.resolve().parents[4],
    "autobot-infrastructure/shared/scripts/utilities/validate_chat_knowledge.py": lambda f: f.resolve().parents[4],
    "autobot-infrastructure/shared/scripts/utilities/verify_ssh_manager.py": lambda f: f.resolve().parents[4],
    "debug/capture_output.py": lambda f: f.resolve().parent.parent,
}


@pytest.mark.parametrize("rel", sorted(_CONVERTED))
def test_a_converted_site_resolves_to_the_path_it_resolved_to_before(rel: str) -> None:
    from autobot_shared.paths import git_repo_root, project_root

    site = repo_root() / rel
    old = _CONVERTED[rel](site)
    expected = site.resolve().parents[len(rel.split("/")) - 1]  # this site's own root, counted from its own depth
    assert old == expected, f"the recorded old climb for {rel} does not land on the root from its depth"
    assert git_repo_root(old).resolve() == expected
    assert project_root().resolve() == expected
    text = (repo_root() / rel).read_text(encoding="utf-8")
    assert depth_resolvers(text) == []
    assert body_climbs(text, rel) == [], "a converted site climbs to the root again inside a function"
