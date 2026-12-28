---
type: fix
scope: backend
issue: 23802
---
Reindexing with context now works on the knowledge collection in use, adds context to the chunks of documents, and leaves their stored text unchanged. A document chunk whose document or readers change is embedded again from its own text.
