---
type: refactor
scope: backend
issue: 23717
---
The unused second writer of `settings.json` in the settings API is removed, so no new code can write the file without its lock.
