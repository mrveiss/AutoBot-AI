# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every registry, and the connection point it is or the reason it is none (#23844).

A registry here is a class whose name ends in ``Registry``, or a module-level container (also inside ``if``,
``try`` and ``with``) that is named ``*REGISTRY`` or ``_registry``, or that a ``register*`` function of the same
module writes to or rebinds.

Not found, so not covered: a store filled by a function of another name (``subscribe``, ``add_...``); one written
from another module; one held in a class attribute or an instance whose class is not named ``*Registry``; a write
through any other method than append, appendleft, add, update, setdefault, insert or extend; and anything
outside autobot-backend and autobot_shared. An excluded store that a package can reach is not thereby reversed
when the package is unloaded.
"""

from __future__ import annotations

_BACKEND = "autobot-backend/"
_SHARED = "autobot_shared/"

#: ``<path>::<name>`` to the connection point it holds.
POINTS: dict[str, str] = {
    f"{_BACKEND}llm_shared/provider_registry.py::ProviderRegistry": "model.provider",
    f"{_SHARED}tool_sdk/registry.py::ToolSDKRegistry": "chat.tool",
    f"{_SHARED}plugin_sdk/hooks.py::HookRegistry": "event.hook",
    f"{_SHARED}plugin_sdk/hooks.py::HOOK_REGISTRY": "event.hook",
}

_STATE = "holds live state of this process or deployment, not implementations a package supplies"
_TABLE = "a fixed table of data, not implementations a package supplies"

_APPROVAL = (
    "what may be approved and what runs after a decision, not in the first set of points; a package's handlers are"
    " removed with the package, the limits on who may decide stay"
)
_EGRESS = (
    "addresses the base treats as internal: a security allowlist, not a point for packages to fill; what a package"
    " adds is removed with the package"
)

#: ``<path>::<name>`` to why it is no connection point today.
EXCLUDED: dict[str, str] = {
    f"{_SHARED}credential_gated_registry.py::CredentialGatedRegistry": "a base class for registries, holding nothing",
    f"{_SHARED}plugin_sdk/base.py::PluginRegistry": "the record of loaded packages itself",
    f"{_SHARED}plugin_sdk/registry.py::Registry": "the record of package manifests itself",
    f"{_SHARED}env_registry_core.py::REGISTRY": _TABLE,
    f"{_SHARED}pinned_model_registry.py::_REGISTRY": _TABLE,
    f"{_BACKEND}config/ssot_mappings.py::_VM_REGISTRY": _TABLE,
    f"{_BACKEND}config/ssot_mappings.py::_PORT_REGISTRY": _TABLE,
    f"{_BACKEND}config/ssot_mappings.py::_URL_REGISTRY": _TABLE,
    f"{_BACKEND}config/registry.py::ConfigRegistry": "serves configuration values, not implementations",
    f"{_BACKEND}mcp_server/agent_registry.py::AGENT_REGISTRY": _TABLE,
    f"{_BACKEND}agents/agent_client.py::AgentHealthRegistry": _STATE,
    f"{_BACKEND}protocols/agent_presence.py::AgentPresenceRegistry": _STATE,
    f"{_BACKEND}orchestration/agent_registry.py::AgentCapabilityRegistry": (
        "static profiles of the orchestrator's own agents; agents are not in the first set of points"
    ),
    f"{_BACKEND}chat_workflow/turn_registry.py::_Registry": _STATE,
    f"{_BACKEND}skills/pending_skills.py::PendingSkillsRegistry": _STATE,
    f"{_BACKEND}services/execution/container_pool.py::ContainerPoolRegistry": _STATE,
    f"{_BACKEND}services/mcp_isolated_runtime.py::IsolatedBridgeRegistry": _STATE,
    f"{_BACKEND}utils/service_registry.py::ServiceRegistry": "addresses of deployed services, not implementations",
    f"{_BACKEND}services/llm_default_route.py::_RouteRegistry": "a view of ProviderRegistry for one request, no store",
    f"{_BACKEND}tools/tool_registry.py::ToolRegistry": (
        "the orchestrators' own tool methods, with no way to register one; chat tools for packages are chat.tool"
    ),
    f"{_BACKEND}voice_processing/providers/__init__.py::SpeechProviderRegistry": (
        "the speech engine point of #23844, not described yet"
    ),
    f"{_BACKEND}knowledge/connectors/registry.py::ConnectorRegistry": (
        "the connector point of #23844 (one definition per outside provider, #13632), not described yet"
    ),
    f"{_BACKEND}agent_loop/search/registry.py::SearchProviderRegistry": "web search is not in the first set of points",
    f"{_BACKEND}agent_loop/extractors/__init__.py::EXTRACTOR_REGISTRY": (
        "extractors over the agent loop's own tool output, one per built-in tool"
    ),
    f"{_BACKEND}integrations/capability_registry.py::CapabilityRegistry": (
        "messaging and voice integrations by capability; part of the connector decision (#13632), not described yet"
    ),
    f"{_BACKEND}events/channel_commands.py::ChannelCommandRegistry": (
        "socket commands by channel prefix; not in the first set of points"
    ),
    f"{_BACKEND}services/security_tool_parsers.py::ToolParserRegistry": (
        "parsers of security tool output; not in the first set of points"
    ),
    f"{_BACKEND}services/approval_execution.py::_REGISTRY": _APPROVAL,
    f"{_BACKEND}services/orphan_storage.py::_REGISTRY": "finders of orphaned storage; not in the first set",
    f"{_BACKEND}services/scheduler_registry.py::REGISTRY": "the list of the base's scheduled jobs",
    f"{_BACKEND}knowledge/retrieval_gate.py::RETRIEVER_REGISTRY": "retrievers an evaluation command line accepts",
    f"{_BACKEND}llc/adapters/base.py::_registry": "Company OS's own agent adapters, inside that module",
    f"{_BACKEND}api/mcp_registry.py::_BRIDGE_MODULE_REGISTRY": "the list of the base's own MCP bridges",
    f"{_BACKEND}api/mcp_registry.py::_MANIFEST_REGISTRY": "manifests of those bridges, kept for reload",
    f"{_BACKEND}skills/registry.py::SkillRegistry": (
        "skills (classes and declarative ones), with their own manifest and switch; not in the first set"
    ),
    f"{_BACKEND}api/registry.py::APIRegistry": (
        "a read-only catalogue of the base's router configurations; nothing registers into it"
    ),
    f"{_BACKEND}llm_shared/adapters/registry.py::AdapterRegistry": (
        "a second store of language model backends, behind the adapter endpoints; model.provider is ProviderRegistry"
    ),
    f"{_BACKEND}llm_shared/observability/registry.py::_registry": (
        "observers of model calls, not in the first set of points; a package's one is removed with the package"
    ),
    f"{_BACKEND}knowledge/pipeline/registry.py::TaskRegistry": (
        "extractors, cognifiers and loaders of the knowledge pipeline, added by decorator; not in the first set"
    ),
    f"{_BACKEND}content_reach/registry.py::ContentSourceRegistry": (
        "chains of sources to fetch content from; not in the first set of points"
    ),
    f"{_BACKEND}api/codebase_analytics/scanner.py::indexing_tasks": _STATE,
    f"{_BACKEND}code_intelligence/python_files.py::_DISCOVERY_ROOTS": _STATE,
    f"{_BACKEND}api/system_health.py::_PROBES": "health checks of the base's subsystems; not in the first set",
    f"{_BACKEND}llm_shared/decisions.py::_BACKENDS": "backends for structured decisions; not in the first set",
    f"{_BACKEND}llm_shared/observability/registry.py::_owners": "which package added each observer",
    f"{_BACKEND}services/mcp_resource_channels.py::_file_watch_rules": (
        "the one read rule of the filesystem bridge for watching files, handed in by the API layer;"
        " an access check, not a point for packages to fill"
    ),
    f"{_BACKEND}services/approval_execution.py::_RESUME_HANDLERS": _APPROVAL,
    f"{_BACKEND}services/approval_execution.py::_DECLINED_HANDLERS": _APPROVAL,
    f"{_BACKEND}services/approval_execution.py::_PROPOSERS": _APPROVAL,
    f"{_BACKEND}services/approval_execution.py::_DECISION_REVIEWS": _APPROVAL,
    f"{_BACKEND}services/approval_execution.py::_FREE_TEXT_KEYS": _APPROVAL,
    f"{_BACKEND}services/approval_execution.py::_SERVER_ONLY": _APPROVAL,
    f"{_BACKEND}services/approval_execution.py::_ADMIN_ONLY": _APPROVAL,
    f"{_SHARED}browser/registry.py::_BACKENDS": "browser automation backends; not in the first set of points",
    f"{_SHARED}egress_allowlist.py::_providers": _EGRESS,
    f"{_SHARED}egress_allowlist.py::_sources": _EGRESS,
}
