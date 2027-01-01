---
type: fix
scope: knowledge
issue: 24215
---

The vectorization status is current as soon as a fact is vectorized. A retried job keeps its link to the first one, and a failed job leaves the failed list when its retry succeeds.
