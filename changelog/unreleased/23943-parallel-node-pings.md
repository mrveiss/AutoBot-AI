---
type: fix
scope: slm
issue: 23943
---
The SLM's health check no longer waits for each unreachable node in turn. It pings up to 20 nodes at the same time (`AUTOBOT_NODE_PING_CONCURRENCY`) instead of one after the other.
