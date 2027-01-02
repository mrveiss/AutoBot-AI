---
type: fix
scope: slm
issue: 24386
---
A stored Redis backup can now be restored on a node whose Redis keeps an append-only file, which is how the redis role sets it up. The restore first builds the append-only data from the backup with a second, temporary Redis while your Redis keeps running, then stops Redis only to swap the files. The node needs free memory and disk for a second copy of the data, and Redis 7 or newer; otherwise the restore is refused and nothing changes. If a later step fails, Redis starts again on the data it had. That data stays on the node, and the result says where, until you remove it. Your Redis configuration is not changed.
