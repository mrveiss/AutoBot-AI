---
type: fix
scope: backend
issue: 23464
---
The Vertex AI provider now reads its service-account JSON only from the System vault (the secrets page, name `VERTEX_AI_SERVICE_ACCOUNT_JSON`), on every use. A rotation or removal takes effect at once in the backend worker that handled it; restart the backend so every worker picks it up (#22628). It no longer reads `VERTEX_AI_SERVICE_ACCOUNT_JSON` from config or the environment; a value set only there can be moved into the vault with the provider-key migration action. A vaulted value that is a file path or not a service-account JSON object is refused as not configured; Application Default Credentials apply only when the vault holds no value.

The Claude-on-Vertex client now uses the same vaulted credentials and is rebuilt on rotation. The unused `vertex_ai_service_account_json` config field is removed: a value set only in `.env` is no longer read. Upgrade first, then import it: `GET /api/admin/provider-keys/env-keys` lists the name, `POST /api/admin/provider-keys/migration-requests` proposes the move, and it runs after an admin approves. Until then Vertex uses Application Default Credentials.

Redis MCP bridge (#23347): every `redis_delete`, by any caller (admin or not), now needs a person's approval. A chat user's run token is accepted only on the bridge routes named in `run_jwt.py`, and an approved call with no verified user is refused with the reason. MCP tools called from chat now receive their arguments; before, a chat call with required arguments failed validation.
