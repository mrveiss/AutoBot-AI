---
type: fix
scope: knowledge
issue: 23802
---
The context reindex (`POST /reindex_with_context`) no longer creates a missing collection or reports a finished run with no error. It opens the named collection without creating it, reads the knowledge base's own collection from the store configured by `memory.chromadb.path`, and records a failed open or id read in the task's `error`.
