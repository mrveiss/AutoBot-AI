---
type: fix
scope: backend
issue: 24434
---
Found problems now get their vectors the same way functions and classes do, before they are written, instead of leaving the computation to the vector store's client library at a fraction of the speed. A failed computation is not written as zero vectors.
