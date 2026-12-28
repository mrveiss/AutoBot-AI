---
type: security
scope: knowledge
issue: 16654
---
The NPU semantic search, cross-modal search, the GPU semantic search, the knowledge-base tier of code search and the claim classifier return only the facts their caller may read; with no known user, non-private facts only. An administrator's read through the search routes is audited. A change of access is seen on the next search, not when a cached result expires, and a change to a fact's metadata reaches the vector rows recorded as that fact's. If a change to anything search filters on cannot be written to them, the update reports an error and can be sent again. Updating a fact through the maintenance route answers success when the update worked.
