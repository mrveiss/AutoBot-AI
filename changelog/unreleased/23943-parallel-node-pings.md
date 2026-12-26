---
type: fix
scope: slm
issue: 23943
---
The SLM's health check no longer slows down with every unreachable node. It pings up to 20 nodes at the same time (`AUTOBOT_NODE_PING_CONCURRENCY`) instead of one after the other.
