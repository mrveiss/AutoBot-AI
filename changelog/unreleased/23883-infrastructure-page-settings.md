---
type: fix
scope: slm
issue: 23883
---
The SLM's infrastructure page no longer lists settings that had no effect: a Redis limit of 4 GB, a database pool size, a certificate validity and key size, and two options of the update check. Redis uses `redis_memory_limit` from the inventory, or the role's 6 GB. The page's TLS entry now says what it does: it turns TLS on with certificates that are already on the nodes.
