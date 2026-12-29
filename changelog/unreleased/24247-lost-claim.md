---
type: fix
scope: backend
issue: 24247
---
A document indexing worker that lost its claim on an entry now stops, instead of writing beside the worker that took the entry over.
