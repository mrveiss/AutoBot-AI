# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The scheme literals left at call sites (#22153): exact counts, which only go down.

Read by ``service_url_one_home_22153_test.py``. ``BASELINE`` is what is left to move. ``EXEMPT`` is what
is not the address of one of our services, or cannot import the helper, by file and function.
"""

from __future__ import annotations

#: file -> literals that no exemption covers.
BASELINE: dict[str, int] = {
    "autobot-backend/ai_hardware_accelerator.py": 1,
    "autobot-backend/api/frontend_config.py": 1,
    "autobot-backend/api/npu_workers.py": 2,
    "autobot-backend/api/service_monitor.py": 6,
    "autobot-backend/code_analysis/scripts/analyze_env_vars.py": 1,
    "autobot-backend/config/service_config.py": 4,
    "autobot-backend/knowledge/connectors/web_crawler.py": 1,
    "autobot-backend/models/npu_models.py": 3,
    "autobot-backend/npu_semantic_search.py": 1,
    "autobot-backend/services/memory/milvus_provider.py": 1,
    "autobot-backend/services/npu_client.py": 2,
    "autobot-backend/services/slm_client.py": 1,
    "autobot-backend/services/tts_client.py": 1,
    "autobot-backend/utils/async_chromadb_client.py": 1,
    "autobot-backend/utils/background_llm_sync.py": 1,
    "autobot-backend/utils/hardware_metrics.py": 3,
    "autobot-backend/utils/performance_monitoring/collectors.py": 3,
    "autobot-frontend/src/constants/network.ts": 1,
    "autobot-infrastructure/shared/mcp/tools/mcp-autobot-tracker/src/constants/network.ts": 12,
    "autobot-infrastructure/shared/scripts/analysis/npu_performance_measurement.py": 2,
    "autobot-infrastructure/shared/scripts/generate-env-files.py": 2,
    "autobot-infrastructure/shared/scripts/utilities/system_monitor.py": 1,
    "autobot-infrastructure/shared/scripts/utilities/test_console_using_browser_vm.js": 1,
    "autobot-infrastructure/shared/scripts/validate-native-deployment.py": 3,
    "autobot-slm-backend/config.py": 7,
    "autobot-slm-backend/monitoring/performance_benchmark.py": 6,
    "autobot-slm-backend/monitoring/performance_monitor.py": 6,
    "autobot-slm-backend/services/database.py": 2,
    "autobot_shared/egress_allowlist.py": 1,
    "autobot_shared/network_constants.py": 12,
    "autobot_shared/npu/integration.py": 1,
    "autobot_shared/slm_credential_actions.py": 2,
    "autobot_shared/ssot_config.py": 13,
    "debug/debug_terminal.py": 1,
    "debug/debug_terminal_detailed.py": 1,
    "docs/examples/mcp_agent_workflows/base.py": 1,
}

_TYPED = "completes an address a person typed"
_EXTERNAL = "an external site, not one of our services"
_NPU = "the Windows NPU worker ships without autobot_shared"
_CLOUD = "a cloud provider's API"
_CONTEXT7 = "a third-party tool parsing its own request URL"
_IDP = "an identity provider's tenant URL"

#: (file, function) -> (literals there, why they are outside the class).
EXEMPT: dict[tuple[str, str], tuple[int, str]] = {
    ("autobot-backend/agents/librarian_assistant.py", "_source_for_url"): (1, _TYPED),
    ("autobot-backend/api/codebase_analytics/endpoints/sources.py", "_build_clone_url"): (
        1,
        "the clone URL of a GitHub repository",
    ),
    ("autobot-backend/api/integration_credential_ref.py", "host_is_bound"): (
        1,
        "compares the host a person bound a credential to",
    ),
    ("autobot-backend/integrations/cloud_integration.py", "AWSIntegration._call_ec2_action"): (1, _CLOUD),
    ("autobot-backend/integrations/cloud_integration.py", "AWSIntegration._call_s3_action"): (1, _CLOUD),
    ("autobot-backend/integrations/cloud_integration.py", "AWSIntegration._call_sts_action"): (1, _CLOUD),
    ("autobot-backend/security/domain_security.py", "DomainSecurityManager._check_reputation_services"): (1, _EXTERNAL),
    ("autobot-backend/security/enterprise/domain_reputation.py", "DomainReputationService.check_domain_reputation"): (
        1,
        _EXTERNAL,
    ),
    ("autobot-backend/security/enterprise/domain_reputation.py", "DomainReputationService._check_provider"): (
        1,
        _EXTERNAL,
    ),
    ("autobot-backend/services/url_validator.py", "URLValidator.sanitize_url"): (1, _TYPED),
    ("autobot-backend/skills/sync/mcp_transport.py", "create_transport"): (
        2,
        "rewrites the prefix of an external server's address as written",
    ),
    ("autobot-backend/system_integration.py", "SystemIntegration._normalize_url"): (1, _TYPED),
    ("autobot-backend/voice_processing/providers/cloud/google_provider.py", "_allow_send"): (
        1,
        "the egress check of a cloud provider's host",
    ),
    ("autobot-backend/web_fetch/site_mapper.py", "_domain_to_seed"): (1, _EXTERNAL),
    ("autobot-frontend/src/components/desktop/PopoutChromiumBrowser.vue", "navigateToUrlHandler"): (1, _TYPED),
    ("autobot-frontend/src/utils/urlUtils.ts", "normalizeUrl"): (2, _TYPED),
    ("autobot-infrastructure/shared/mcp/tools/context7/src/index.ts", "extractBearerToken"): (1, _CONTEXT7),
    ("autobot-infrastructure/shared/mcp/tools/context7/src/index.ts", "main"): (1, _CONTEXT7),
    ("autobot-infrastructure/shared/mcp/tools/knowledge-base-mcp/autobot_knowledge_mcp/server.py", "<module>"): (
        1,
        "installed on its own, without autobot_shared (#15709)",
    ),
    ("autobot-infrastructure/shared/scripts/validate-env-files.py", "validate_url_consistency"): (
        1,
        "the expected value of a URL written in the env file being checked",
    ),
    (
        "autobot-npu-worker/resources/windows-npu-worker/app/utils/backend_telemetry.py",
        "BackendTelemetryClient.__init__",
    ): (1, _NPU),
    ("autobot-npu-worker/resources/windows-npu-worker/app/utils/backend_telemetry.py", "get_telemetry_client"): (
        1,
        _NPU,
    ),
    ("autobot-npu-worker/resources/windows-npu-worker/app/utils/config_bootstrap.py", "fetch_bootstrap_config"): (
        2,
        _NPU,
    ),
    ("autobot-npu-worker/resources/windows-npu-worker/gui/utils/network_info.py", "format_connection_info_box"): (
        1,
        _NPU,
    ),
    ("autobot-npu-worker/resources/windows-npu-worker/gui/utils/network_info.py", "get_registration_config"): (1, _NPU),
    (
        "autobot-npu-worker/resources/windows-npu-worker/gui/widgets/connection_info.py",
        "ConnectionInfoWidget.update_connection_info",
    ): (1, _NPU),
    ("autobot-slm-backend/user_management/services/sso_service.py", "SSOService.get_provider_endpoint_template"): (
        4,
        _IDP,
    ),
    ("autobot-slm-frontend/src/views/settings/admin/SSOSettings.vue", "autofillEndpoints"): (3, _IDP),
    ("autobot_shared/browser/egress_launch.py", "is_guarded_browser"): (1, "a probe of a name that cannot resolve"),
    ("autobot_shared/ssot_ollama_host.py", "route_ollama_url"): (1, "completes an Ollama address a person wrote"),
    ("autobot_shared/tracing.py", "_create_exporter"): (1, "completes the collector address a person wrote"),
    ("libs/autobot-sdk-python/autobot_sdk/client.py", "default_base_url"): (
        1,
        "a published SDK without autobot_shared",
    ),
}
