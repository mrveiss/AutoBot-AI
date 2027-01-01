# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Credential-name sets the System vault resolves (#23408, split from ``provider_key_vault``).

Pure data -- no imports beyond ``__future__``, so any module (guards, registries, the
vault itself) can import it without a cycle. ``services.provider_key_vault``
re-exports every name here as its documented public API.
"""

from __future__ import annotations

#: LLM provider API-key env-var names eligible for System-vault capture +
#: resolution. Each name has a real runtime reader in
#: ``llm_shared.provider_registry._populate_default_providers`` -- the actual
#: LLM-call routing path (not the adapter-listing-only AdapterRegistry).
#: HF_TOKEN / HUGGINGFACE_API_TOKEN are the HuggingFace-hosted-model tokens
#: read by that same registry (#15268) -- distinct from the SLM setup
#: wizard's unrelated ``tts_hf_token`` (TTS-worker model download, migrated
#: by Task 6a), which this module has never covered.
LLM_PROVIDER_KEY_NAMES: frozenset[str] = frozenset(
    {
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GROQ_API_KEY",
        "MISTRAL_API_KEY",
        "OPENROUTER_API_KEY",
        "NOUS_API_KEY",
        "CUSTOM_OPENAI_API_KEY",
        "HF_TOKEN",
        "HUGGINGFACE_API_TOKEN",
    }
)

#: Web-search provider credential names, the same treatment one module over
#: (#15267): ``agent_loop.search.registry._populate_default_providers`` is
#: the real runtime reader.
SEARCH_PROVIDER_KEY_NAMES: frozenset[str] = frozenset(
    {
        "SEARXNG_INSTANCE_URL",
        "SEARXNG_BASIC_AUTH_USER",
        "SEARXNG_BASIC_AUTH_PASS",
        "SEARXNG_TOKEN",
        "BRAVE_SEARCH_API_KEY",
    }
)

#: Third-party/service credential names outside the LLM and web-search
#: domains (#15276, tail of the #15267/#15268 sweep): the messaging bot
#: tokens ``integrations.capability_registry`` gates its Slack/Discord
#: adapters on -- the third ``CredentialGatedRegistry`` sibling named in
#: ``autobot_shared/credential_gated_registry.py``'s own docstring, never
#: migrated to this seam at all -- the Google/VirusTotal/URLVoid health
#: and threat-intel probe keys ``services.provider_health.providers`` and
#: ``security.threat_intelligence`` read directly -- and
#: ``services.notification_service``'s SMTP password, resolved with a
#: line-neutral edit to its ``KNOWN_LARGE`` file (the local import folds into
#: the blank line the docstring used to leave before its first statement, and
#: two constructor-style assignments merge into one to absorb the blank line
#: black inserts after that import), so the ceiling in
#: ``scripts/python_file_size_known_large.py`` never had to move (#14236).
#: The same trade was made in ``services/execution/claude_code_backend.py``
#: for ``anthropic_api_key`` (two ``__init__`` assignments merged). SLACK_BOT_TOKEN
#: has a second, independent reader, ``agent_loop.slack_hook`` (the Slack
#: notification bot itself, distinct from the capability registry's messaging
#: adapter) -- both route through this same name.
SERVICE_CREDENTIAL_KEY_NAMES: frozenset[str] = frozenset(
    {
        "SLACK_BOT_TOKEN",
        "DISCORD_BOT_TOKEN",
        "GOOGLE_API_KEY",
        "VIRUSTOTAL_API_KEY",
        "URLVOID_API_KEY",
        "AUTOBOT_SMTP_PASSWORD",
        "TILDE_API_KEY",
    }
)

#: Image-generation credentials (#18094): the names the image-generation API
#: route and plugin read. ``OPENAI_API_KEY`` is the LLM set's member, referenced
#: rather than repeated, so the name has exactly one definition.
_IMAGE_ONLY_KEY_NAMES: frozenset[str] = frozenset({"FLUX_API_KEY", "STABILITY_API_KEY"})
IMAGE_PROVIDER_KEY_NAMES: frozenset[str] = _IMAGE_ONLY_KEY_NAMES | (LLM_PROVIDER_KEY_NAMES & {"OPENAI_API_KEY"})

#: Video-generation credentials (#18094): the plugin's providers and the backend video API.
VIDEO_PROVIDER_KEY_NAMES: frozenset[str] = frozenset({"RUNWAY_API_KEY", "SORA_API_KEY", "KLING_API_KEY"})

#: LLM sign-in OAuth client secrets (#19241). Optional: a provider registered as a
#: public PKCE client has none. Vault only -- there is no env fallback for these.
LLM_OAUTH_CLIENT_SECRET_NAMES: frozenset[str] = frozenset(
    {
        "AUTOBOT_LLM_OAUTH_OPENAI_CLIENT_SECRET",
        "AUTOBOT_LLM_OAUTH_ANTHROPIC_CLIENT_SECRET",
        "AUTOBOT_LLM_OAUTH_HUGGINGFACE_CLIENT_SECRET",
    }
)
#: Realtime voice seam provider credentials (#23169). Vault only -- there is no env fallback for these.
REALTIME_VOICE_KEY_NAMES: frozenset[str] = frozenset({"GEMINI_API_KEY", "ELEVENLABS_API_KEY", "ULTRAVOX_API_KEY"})
#: Cloud speech credentials (#23409, output #23066). ``GOOGLE_SPEECH_SERVICE_ACCOUNT_JSON`` is the service-account JSON
#: itself; it is deliberately not ``GOOGLE_APPLICATION_CREDENTIALS``, the SDK's key-file PATH variable that existing
#: deployments set, which the env-keys import would otherwise copy into the vault verbatim. Env is only a migration
#: source via that import.
SPEECH_PROVIDER_KEY_NAMES: frozenset[str] = frozenset(
    {
        "DEEPGRAM_API_KEY",
        "ASSEMBLYAI_API_KEY",
        "GOOGLE_SPEECH_SERVICE_ACCOUNT_JSON",
        "OPENAI_COMPATIBLE_STT_API_KEY",  # #23314, optional
        "OPENAI_COMPATIBLE_TTS_API_KEY",  # #23066, speech output; optional
    }
)
#: Vertex AI service-account JSON (#23464): the JSON text itself, resolved on use; env is only an import source.
VERTEX_SA_KEY_NAMES: frozenset[str] = frozenset({"VERTEX_AI_SERVICE_ACCOUNT_JSON"})  # pragma: allowlist secret
#: Observability credentials (#23412): the LangSmith tracing key, resolved on use; env is only an import source.
OBSERVABILITY_KEY_NAMES: frozenset[str] = frozenset({"LANGSMITH_API_KEY"})  # pragma: allowlist secret
#: The full set of names eligible for capture-time mirroring and startup
#: hydration -- provider-agnostic per #15267's suggestion, since this module
#: is no longer LLM-only once search joins it.
VAULT_RESOLVED_CREDENTIAL_NAMES: frozenset[str] = (
    LLM_PROVIDER_KEY_NAMES
    | SEARCH_PROVIDER_KEY_NAMES
    | SERVICE_CREDENTIAL_KEY_NAMES
    | IMAGE_PROVIDER_KEY_NAMES
    | VIDEO_PROVIDER_KEY_NAMES
    | LLM_OAUTH_CLIENT_SECRET_NAMES
    | REALTIME_VOICE_KEY_NAMES
    | SPEECH_PROVIDER_KEY_NAMES
    | VERTEX_SA_KEY_NAMES
    | OBSERVABILITY_KEY_NAMES
)

#: Which module resolves each name -- the ``secret_dependencies`` edge
#: (#10088 Task 8.2) recorded during hydration below.
#: The right-hand values are module paths, not credentials.
_CREDENTIAL_CONSUMERS: dict[str, str] = {
    **{name: "llm_shared.provider_registry" for name in LLM_PROVIDER_KEY_NAMES},
    **{name: "agent_loop.search.registry" for name in SEARCH_PROVIDER_KEY_NAMES},
    **{name: "api.image_generation" for name in _IMAGE_ONLY_KEY_NAMES},
    **{name: "api.video_generation" for name in VIDEO_PROVIDER_KEY_NAMES},
    **{name: "llm_shared.llm_oauth_registry" for name in LLM_OAUTH_CLIENT_SECRET_NAMES},
    **{name: "voice_processing.providers.lv.tilde_provider" for name in ("TILDE_API_KEY",)},
    **{name: "voice_processing.realtime.seam" for name in REALTIME_VOICE_KEY_NAMES},
    **{name: "voice_processing.providers.cloud.base" for name in SPEECH_PROVIDER_KEY_NAMES},
    **{name: "llm_shared.providers.vertexai" for name in VERTEX_SA_KEY_NAMES},
    **{name: "llm_shared.observability.tracing_config" for name in OBSERVABILITY_KEY_NAMES},
    "SLACK_BOT_TOKEN": "integrations.capability_registry",  # pragma: allowlist secret  # nosec B105
    "DISCORD_BOT_TOKEN": "integrations.capability_registry",  # pragma: allowlist secret  # nosec B105
    "GOOGLE_API_KEY": "services.provider_health.providers",  # pragma: allowlist secret  # nosec B105
    "VIRUSTOTAL_API_KEY": "security.threat_intelligence",  # pragma: allowlist secret  # nosec B105
    "URLVOID_API_KEY": "security.threat_intelligence",  # pragma: allowlist secret  # nosec B105
    "AUTOBOT_SMTP_PASSWORD": "services.notification_service",  # pragma: allowlist secret  # nosec B105
}
