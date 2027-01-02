---
type: fix
scope: backend
issue: 23077
---
A similar-documents (or any basic vector) search whose GPU leg could not query or check its document store now falls back to the CPU search, and reports a failure if that fails too, instead of answering with no results.
A claim whose knowledge search failed is marked as such and no longer cached.
A GPU search no longer returns a hit whose document is gone from the document store.
