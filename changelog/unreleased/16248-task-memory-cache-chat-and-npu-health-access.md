---
type: fix
scope: security
issue: 16248
---
Task memory routes (`/api/task-memory`) are for signed-in users. Updating a task, task history, statistics, active tasks, the markdown scan and the cleanup of old records are for administrators; the cleanup is for a person, not the internal service key, and is written to the audit trail before anything is removed. Cache settings (`/api/cache/config`) are for administrators. Cache statistics (`/api/cache/stats`), the NPU health check (`/api/npu/health`), creating a chat (`POST /api/chat/sessions`) and resetting one (`POST /api/chat/reset`) are for signed-in users. A client of these routes, including an SDK client, needs to send a user's token.
