---
type: fix
scope: backend
issue: 23464
---
The Vertex AI provider now reads its service-account JSON only from the System vault (the secrets page, name `VERTEX_AI_SERVICE_ACCOUNT_JSON`), on every use, so a rotation takes effect without a restart. It no longer reads `VERTEX_AI_SERVICE_ACCOUNT_JSON` from config or the environment; a value set only there can be moved into the vault with the provider-key migration action. A vaulted value that is a file path or not a service-account JSON object is treated as not configured (Application Default Credentials apply).
