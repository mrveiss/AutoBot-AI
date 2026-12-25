---
type: fix
scope: infrastructure
issue: 23855
---
Clearing the Redis cache with `clear-backend-cache.sh` no longer deletes the stored prompts and metrics; it empties only the cache and analytics databases. `clear-all-caches.sh` runs to its end again. The cache scripts no longer delete Docker volumes or stopped containers, which can hold data, or temporary files and folders modified within the last day.
