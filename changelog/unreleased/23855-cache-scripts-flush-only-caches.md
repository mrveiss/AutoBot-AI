---
type: fix
scope: infrastructure
issue: 23855
---
Clearing the Redis cache with `clear-backend-cache.sh` no longer deletes the stored prompts and metrics; it empties only the cache and analytics databases. `clear-all-caches.sh` runs to its end again. Neither it nor `clear-system-cache.sh` deletes unused Docker volumes any more, because a volume holds data.
