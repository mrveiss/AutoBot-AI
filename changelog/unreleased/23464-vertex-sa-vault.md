---
type: fix
scope: backend
issue: 23464
---
The Vertex AI provider now reads its service-account JSON only from the System vault (the secrets page, name `VERTEX_AI_SERVICE_ACCOUNT_JSON`), on every use, so a rotation takes effect without a restart. It no longer reads `VERTEX_AI_SERVICE_ACCOUNT_JSON` from config or the environment; a value set only there can be moved into the vault with the provider-key migration action. A vaulted value that is a file path or not a service-account JSON object is treated as not configured (Application Default Credentials apply).

The Claude-on-Vertex client now uses the same vaulted credentials and is rebuilt on rotation. The unused `vertex_ai_service_account_json` config field is removed: a value set only in `.env` is no longer read, so import it through `/admin/provider-keys/env-keys` before upgrading (a value in the process environment is offered there; one only in the `.env` file must be pasted on the secrets page).
