---
type: fix
scope: knowledge
issue: 24357
---
The context reindex now embeds enriched chunks with the target collection's own embedding model (passed to `upsert` with `embeddings=`), rejects collections with no determinable embedding function, and records failed documents and batches in the task's `error` state instead of reporting success.
