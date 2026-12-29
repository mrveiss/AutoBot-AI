---
type: fix
scope: backend
issue: 24148
---
A document whose indexing was cut off, by a restart for example, is indexed after the next start. Before, it stayed in work for ever and later changes to it were not indexed either. The queue's counts show the documents in work.
