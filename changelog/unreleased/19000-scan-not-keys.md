---
type: perf
scope: redis
issue: 19000
---
Listing and clearing Redis records by pattern now walks the keyspace with SCAN instead of KEYS, so these reads no longer stop the whole server.
