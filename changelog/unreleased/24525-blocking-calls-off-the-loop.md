---
type: perf
scope: backend
issue: 24525
---
Redis commands, SSH sessions and several whole-file reads and writes no longer hold up the event loop, the task queue uses the async Redis client it awaits, and code sent over SSH arrives unchanged. Several places now use one round trip instead of one per item, and board creation, epsilon decay and trigger fire counts are atomic.
