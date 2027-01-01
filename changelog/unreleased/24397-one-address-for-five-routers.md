---
type: fix
scope: api
issue: 24397
---
The knowledge maintenance, AI Stack, knowledge debug and terminal tool routes answer on one address each: `/api/knowledge-maintenance/...`, `/api/knowledge_base/...` and `/api/install-tool`, `/api/check-tool`, `/api/validate-command`, `/api/package-managers`. The second forms under `/api/knowledge_base/` (maintenance), `/api/knowledge_base/ai-stack/`, `/api/knowledge_base/debug/` and `/api/terminal/terminal/` are gone. Permissions are unchanged. The unused `register_sync_service_routes` is removed; the knowledge sync routes stay at `/api/knowledge/sync/...`.
