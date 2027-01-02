---
type: fix
scope: security
issue: 16248
breaking: true
---
Task memory routes (`/api/task-memory`) are for signed-in users. Updating a task, task history, statistics, active tasks, the markdown scan and the removal of old memory entries (`memory_entries`: the general memories of all users, with their stored embeddings) are for administrators; the removal is for a person, not the internal service key, and is written to the audit trail before anything is removed. Cache settings (`/api/cache/config`) are for administrators. The SLM console reads the cache settings and statistics through its proxy, which checks the SLM admin session and adds the internal service key; saving settings needs an administrator. Cache statistics (`/api/cache/stats`), the NPU health check (`/api/npu/health`), creating a chat (`POST /api/chat/sessions`) and resetting one (`POST /api/chat/reset`) are for signed-in users. A client of these routes, including an SDK client, needs to send a user's token.
