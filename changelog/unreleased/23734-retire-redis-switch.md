---
type: fix
scope: backend
issue: 23734
---
AUTOBOT_REDIS_ENABLED and memory.redis.enabled are retired: Redis is a required service. A .env that still carries the key starts and logs a warning to remove it. A host that had it set to false now keeps sessions and chat history in Redis like any other, and an index request with Redis unreachable is refused instead of claimed by one process.
