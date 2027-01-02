---
type: fix
scope: api
issue: 24397
---
The knowledge maintenance, AI Stack, knowledge debug and terminal tool routes answer on one address each: `/api/knowledge-maintenance/...`, `/api/knowledge_base/...` and `/api/install-tool`, `/api/check-tool`, `/api/validate-command`, `/api/package-managers`. The second forms under `/api/knowledge_base/` (maintenance), `/api/knowledge_base/ai-stack/`, `/api/knowledge_base/debug/` and `/api/terminal/terminal/` are gone. `/api/knowledge_base/ai-stack/stats` is still served: it is the kept address of that route, and only the doubled `/api/knowledge_base/ai-stack/ai-stack/stats` went. Permissions are unchanged. The unused `register_sync_service_routes` is removed; the knowledge sync routes stay at `/api/knowledge/sync/...`.
