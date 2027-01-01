---
type: fix
scope: backend
issue: 24247
---
A document indexing worker that lost its claim on an entry now stops, instead of writing beside the worker that took the entry over. It also stops on its own clock when it cannot reach the queue, and a write that was still under way then is followed by one more run over the document, unless the document failed for good meanwhile. Work on a document that is cancelled from within counts as a failed attempt.
