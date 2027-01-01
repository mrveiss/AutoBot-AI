---
type: fix
scope: knowledge
issue: 24215
---

The vectorization status is current as soon as a fact is vectorized or the embedding model is switched. A retried job keeps its link and a failed job leaves the failed list when its retry succeeds. When the vector store cannot be reached, the status is reported as unknown and nothing is embedded again.
