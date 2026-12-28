---
type: fix
scope: backend
issue: 18216
---
The configuration manager's active LLM provider is now the one the Settings panel shows, decided in one place. The old backend.llm.active_provider key had no effect before and has none now. The LLM status page data (/api/llm/status/comprehensive) now reports that same saved selection instead of built-in defaults, and shows only the host of each endpoint. The short status (/api/llm/status and /status/quick) reports it too, so a cloud choice shows as cloud, and says "configured" instead of "connected" because it does not contact the provider. The agent list reports the saved provider type as well, where it always said local.
