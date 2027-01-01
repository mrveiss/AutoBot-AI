---
type: fix
scope: voice
issue: 20096
---
When a speech model stops loading, requests waiting for it end instead of each keeping a thread, and speech models run on their own threads, so a hung one no longer stops unrelated work in the backend.
