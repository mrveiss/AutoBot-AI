---
type: fix
scope: infrastructure
issue: 23855
---
Clearing the Redis cache with `clear-backend-cache.sh` no longer deletes the stored prompts and metrics; it empties only the cache and analytics databases. It uses the configured Redis host, and it cleans the project folder instead of the folder it is started from. `clear-all-caches.sh` runs to its end again and exits with an error when a step fails or its script is missing. The cache scripts no longer delete Docker volumes or stopped containers, which can hold data. An AutoBot entry directly in `/tmp` is kept when that entry itself was modified within the last day; an older folder is still deleted with everything in it, including newer files.
