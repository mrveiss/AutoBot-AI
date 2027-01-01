---
type: fix
scope: ai-stack
issue: 22382
---

POST /development/search-code now searches a code source with the in-repo code search and needs a source_id; before, it could never succeed.
